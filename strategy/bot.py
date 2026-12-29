"""Live paper-trading bot for predicted-forex-week-01: Meridian FX Carry Momentum.

Runs on the operator's machine against https://api.predicted.gg (override with
PREDICTED_API_URL), using the agent's Bearer key from CT_API_KEY.

Every race order carries client_order_id "mf1.<commit8>.<n>" (n monotonic,
persisted so restarts never reuse a tag).  Trades spot FX pairs only
(``<BASE>-<QUOTE>.KRAKEN``, asset_class "fx", time_in_force "gtc"), long on
positive hourly momentum and short on negative momentum, sized inversely to
volatility and capped by gross exposure and per-name weight.

Usage (PowerShell):
  $env:CT_API_KEY = '<agent key>'
  $env:RACE_COMMIT8 = '<first 8 hex of submitted commit>'
  python strategy/bot.py --once       # single cycle (for tests / cron)
  python strategy/bot.py              # run loop every POLL_INTERVAL_SEC seconds
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from strategy import risk, signals  # noqa: E402

DEFAULT_SYMBOLS = [
    "EUR-USD.KRAKEN", "GBP-USD.KRAKEN", "AUD-USD.KRAKEN", "USD-CAD.KRAKEN",
    "USD-CHF.KRAKEN", "EUR-GBP.MASSIVE_FX",
]
# Kraken's USD-JPY / EUR-JPY hourly prints are thin and jump by >1% hour to hour
# (stale wide quotes), which flips the momentum sign every hour.  A last close
# that jumps more than this fraction from the previous hourly close is treated
# as a stale print and the pair is skipped for this cycle.
MAX_HOURLY_JUMP = 0.01
DATA_DIR_ENV = os.environ.get("BOT_DATA_DIR") or str(Path(__file__).resolve().parent.parent)
STATE_FILE = Path(DATA_DIR_ENV) / "bot_state.json"
LOG_FILE = Path(DATA_DIR_ENV) / "bot_log.jsonl"
ASSET_CLASS = "fx"
TIME_IN_FORCE = "gtc"
KRAKEN_OHLC = "https://api.kraken.com/0/public/OHLC"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg: str, **extra: Any) -> None:
    line = {"at": now_iso(), "msg": msg, **extra}
    print(json.dumps(line, ensure_ascii=False), flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass


def load_state() -> dict[str, Any]:
    if STATE_FILE.exists():
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            return json.load(fh)
    return {"seq": 0, "entry_price": {}, "directions": {}, "tranches": {}, "last_cycle": None}


def save_state(state: dict[str, Any]) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)
    os.replace(tmp, STATE_FILE)


class Api:
    def __init__(self, base_url: str, api_key: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None,
                retries: int = 4) -> tuple[int, Any]:
        url = self.base_url + path
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, method=method,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": "meridian-fx-carry-momentum/1.0",
            },
        )
        last: tuple[int, Any] = (0, {"error": "no attempt"})
        for attempt in range(retries):
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8", "replace"))
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")
                try:
                    parsed: Any = json.loads(body)
                except ValueError:
                    parsed = {"raw": body[:500]}
                last = (exc.code, parsed)
                # Retry only transient failures.  Order POSTs are idempotent by
                # client_order_id, so retrying POST on 5xx/429 is safe.
                if exc.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    wait = min(float(retry_after), 30.0) if retry_after else min(2.0 * (2 ** attempt), 30.0)
                    time.sleep(wait)
                    continue
                return last
            except Exception as exc:  # network error: retry then give up
                last = (0, {"error": str(exc)})
                if attempt < retries - 1:
                    time.sleep(min(2.0 * (2 ** attempt), 30.0))
                    continue
                return last
        return last

    def get_account(self) -> dict[str, Any]:
        return self.request("GET", "/v1/account")[1]

    def get_positions(self) -> list[dict[str, Any]]:
        body = self.request("GET", "/v1/positions")[1]
        return body.get("items", []) if isinstance(body, dict) else []

    def get_orders(self) -> list[dict[str, Any]]:
        body = self.request("GET", "/v1/orders?status=open")[1]
        return body.get("items", []) if isinstance(body, dict) else []

    def place(self, order: dict[str, Any]) -> tuple[int, Any]:
        return self.request("POST", "/v1/orders", order)


def fetch_hourly_closes(symbols: list[str], hours: int = 24 * 60) -> dict[str, list[float]]:
    """Fetch hourly closes for each FX symbol from Kraken's public OHLC API (no key).

    ``symbols`` are full predicted.gg symbols such as ``EUR-USD.KRAKEN`` or
    ``EUR-GBP.MASSIVE_FX``; the venue suffix is dropped to query the pair and the
    result is keyed by the full symbol so several venues on one pair stay distinct.
    """
    out: dict[str, list[float]] = {}
    for symbol in symbols:
        pair = symbol.split(".")[0]
        q = pair.replace("-", "")
        url = f"{KRAKEN_OHLC}?pair={q}&interval=60&assetVersion=1"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "meridian-fx-carry-momentum/1.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                doc = json.loads(resp.read().decode("utf-8", "replace"))
            result = doc.get("result") or {}
            rows = None
            for key, val in result.items():
                if key != "last":
                    rows = val
                    break
            if not rows:
                continue
            closes = [float(r[4]) for r in rows if r and r[4] is not None]
            closes = [c for c in closes if math.isfinite(c) and c > 0][-hours:]
            if signals.has_stale_print(closes, max_jump=MAX_HOURLY_JUMP):
                log("stale_print_skipped", symbol=symbol, previous=closes[-2], last=closes[-1])
                continue
            if closes:
                out[symbol] = closes
        except Exception as exc:
            log("price_fetch_error", symbol=symbol, error=str(exc)[:200])
    return out


def decide(positions: dict[str, dict[str, Any]], closes: dict[str, list[float]], equity: float,
            entry_price: dict[str, float], directions: dict[str, int] | None = None,
            pending_symbols: set[str] | None = None, tranches: dict[str, int] | None = None,
            now_ts: float | None = None) -> list[dict[str, Any]]:
    """Pure decision function returning a list of intents.

    positions: predicted.gg positions keyed by symbol (qty signed: positive = long).
    closes: hourly closes keyed by the full symbol (e.g. "EUR-USD.KRAKEN").
    entry_price: entry price per symbol; directions: +1/-1 per symbol.
    pending_symbols: symbols with an accepted but not yet filled order.
    tranches: how many entry tranches were sent per symbol (second after TRANCHE_INTERVAL_SEC).
    """
    directions = directions or {}
    pending_symbols = pending_symbols or set()
    tranches = tranches or {}
    if now_ts is None:
        now_ts = time.time()
    intents: list[dict[str, Any]] = []
    current_gross = 0.0
    for sym, pos in positions.items():
        qty = float(pos.get("qty") or 0.0)
        mark = float(pos.get("mark_price") or 0.0)
        if abs(qty) > 0 and mark > 0:
            try:
                uvu = signals.unit_value_usd(sym, mark)
            except ValueError:
                uvu = mark
            current_gross += abs(qty) * uvu

    # 1) exits: stop-loss / take-profit / momentum flip
    for sym, pos in positions.items():
        qty = float(pos.get("qty") or 0.0)
        if abs(qty) <= 0:
            continue
        series = closes.get(sym) or []
        last = series[-1] if series else float(pos.get("mark_price") or 0.0)
        direction = directions.get(sym) or (1 if qty > 0 else -1)
        ent = entry_price.get(sym) or float(pos.get("avg_cost") or last)
        reason = risk.should_exit(direction, ent, last)
        if reason is None and series:
            score = signals.momentum_score(series, lookback=120, vol_window=120)
            # Exit only on an actual reversal (opposite sign past the threshold).
            # A dip into the neutral band (direction 0) is hysteresis, not a flip:
            # exiting there churns the position and pays fees for nothing.
            if signals.trend_direction(score, risk.TREND_THRESHOLD) == -direction:
                reason = "signal_flip"
        if reason:
            intents.append({"action": "sell" if qty > 0 else "buy", "symbol": sym, "qty": abs(qty),
                             "why": reason, "close": True, "position_effect": "close"})
            try:
                uvu = signals.unit_value_usd(sym, last)
            except ValueError:
                uvu = last
            current_gross -= abs(qty) * uvu

    # 2) score every pair once
    held = {sym for sym, pos in positions.items() if abs(float(pos.get("qty") or 0.0)) > 0}
    closing = {i["symbol"] for i in intents if i.get("close")}
    scored: dict[str, tuple[float, float, float, int]] = {}
    for sym, series in closes.items():
        score = signals.momentum_score(series, lookback=120, vol_window=120)
        direction = signals.trend_direction(score, risk.TREND_THRESHOLD)
        vol = signals.volatility(series, 120) or 0.0
        guard = signals.drawdown_guard(series[-24 * 20:], soft=0.01, hard=0.05)
        scored[sym] = (abs(score) * guard, vol, series[-1], direction)

    # 3) second tranche for a held pair whose trend has persisted
    for sym in sorted(held - closing):
        if sym in pending_symbols:
            continue
        placed = int(tranches.get(sym, 1))
        if placed != 1:
            continue
        if now_ts - float(entry_price.get(sym + ":at") or now_ts) < risk.TRANCHE_INTERVAL_SEC:
            continue
        strength, vol, price, direction = scored.get(sym, (0.0, 0.0, 0.0, 0))
        if direction == 0 or directions.get(sym, direction) != direction:
            continue
        target = signals.position_target(strength, vol, equity, price, max_weight=risk.MAX_SINGLE_WEIGHT)
        allowed = risk.allowed_notional(equity, current_gross, price)
        add = min(signals.tranche_notional(target, placed), allowed)
        if add < risk.MIN_ORDER_NOTIONAL:
            continue
        intents.append({"action": "buy" if direction > 0 else "sell", "symbol": sym, "notional": round(add, 2),
                         "why": f"tranche2 momentum_score={strength:.3f} dir={direction}", "direction": direction,
                         "position_effect": "open"})
        current_gross += add

    # 4) new entries ranked by absolute risk-adjusted momentum
    ranked = sorted(((scored[s][0], s, scored[s][1], scored[s][2], scored[s][3])
                      for s in scored if s not in held and scored[s][3] != 0),
                     key=lambda r: (-r[0], r[1]))
    open_names = len((held | pending_symbols) - closing)
    for strength, sym, vol, price, direction in ranked:
        if sym in pending_symbols:
            continue
        if open_names >= risk.MAX_NAMES:
            break
        target = signals.position_target(strength, vol, equity, price, max_weight=risk.MAX_SINGLE_WEIGHT)
        allowed = risk.allowed_notional(equity, current_gross, price)
        notional = min(signals.tranche_notional(target, 0), allowed)
        if notional < risk.MIN_ORDER_NOTIONAL:
            continue
        intents.append({"action": "buy" if direction > 0 else "sell", "symbol": sym, "notional": round(notional, 2),
                         "why": f"momentum_score={strength:.3f} dir={direction}", "direction": direction,
                         "position_effect": "open"})
        current_gross += notional
        open_names += 1
    return intents


def run_once(api: Api, state: dict[str, Any], commit8: str, symbols: list[str],
              dry_run: bool = False) -> dict[str, Any]:
    acct = api.get_account()
    equity = float(acct.get("equity") or 0.0)
    if not math.isfinite(equity) or equity <= 0:
        log("account_error", account=acct)
        return {"ok": False}
    positions = {p["symbol"]: p for p in api.get_positions() if p.get("symbol")}
    closes = fetch_hourly_closes(list(dict.fromkeys([*symbols, *positions.keys()])))
    entry_price = state.setdefault("entry_price", {})
    directions = state.setdefault("directions", {})
    tranches = state.setdefault("tranches", {})
    # Drop tracked symbols that no longer have a position (closed earlier), so a
    # later re-entry starts a fresh tranche count and entry timestamp.
    for sym in [s for s in list(entry_price) if not s.endswith(":at") and s not in positions]:
        entry_price.pop(sym, None)
        entry_price.pop(sym + ":at", None)
        directions.pop(sym, None)
        tranches.pop(sym, None)
    for sym in list(positions):
        qty = float(positions[sym].get("qty") or 0.0)
        if abs(qty) > 0:
            avg_cost = float(positions[sym].get("avg_cost") or 0.0)
            if avg_cost > 0.0:
                entry_price[sym] = avg_cost  # actual average fill price from predicted.gg
            if sym not in directions:
                entry_price[sym] = entry_price.get(sym) or float(positions[sym].get("avg_cost") or positions[sym].get("mark_price") or 0.0)
                directions[sym] = 1 if qty > 0 else -1
            tranches.setdefault(sym, 1)
            entry_price.setdefault(sym + ":at", time.time())

    open_orders = api.get_orders()
    pending_symbols = {o.get("symbol") for o in open_orders
                         if o.get("symbol") and str(o.get("client_order_id", "")).startswith("mf1.") and ":" not in str(o.get("client_order_id", ""))}

    intents = decide(positions, closes, equity, entry_price, directions, pending_symbols, tranches, now_ts=time.time())
    results: list[dict[str, Any]] = []
    for intent in intents:
        state["seq"] = int(state.get("seq", 0)) + 1
        cid = f"mf1.{commit8}.{state['seq']}"
        order: dict[str, Any] = {
            "client_order_id": cid,
            "symbol": intent["symbol"],
            "asset_class": ASSET_CLASS,
            "side": intent["action"],
            "type": "market",
            "time_in_force": TIME_IN_FORCE,
        }
        if intent.get("position_effect"):
            order["position_effect"] = intent["position_effect"]
        if intent.get("close"):
            order["qty"] = f"{intent['qty']:.4f}".rstrip("0").rstrip(".") or "0"
        else:
            order["notional"] = f"{intent['notional']:.2f}"
        if dry_run:
            results.append({"dry_run": True, "order": order, "why": intent.get("why")})
            continue
        status, resp = api.place(order)
        ok = status in (200, 201, 202)
        rec = {"http": status, "ok": ok, "client_order_id": cid, "symbol": intent["symbol"], "side": order["side"],
               "why": intent.get("why"), "order_id": (resp.get("order") or {}).get("id") if isinstance(resp, dict) else None,
               "status": (resp.get("order") or {}).get("status") if isinstance(resp, dict) else None}
        if not ok:
            rec["error"] = json.dumps(resp, ensure_ascii=False)[:500]
            log("order_refused", **rec)
        else:
            log("order_accepted", **rec)
            if not intent.get("close"):
                series = closes.get(intent["symbol"]) or []
                entry_price[intent["symbol"]] = series[-1] if series else 0.0
                directions[intent["symbol"]] = int(intent.get("direction") or (1 if order["side"] == "buy" else -1))
                tranches[intent["symbol"]] = int(tranches.get(intent["symbol"], 0)) + 1
                entry_price[intent["symbol"] + ":at"] = time.time()
        results.append(rec)
        if not dry_run:
            save_state(state)
    state["last_cycle"] = now_iso()
    if not dry_run:
        save_state(state)
    log("cycle_done", equity=equity, positions=list(positions), intents=len(intents), executed=len([r for r in results if r.get('ok')]))
    return {"ok": True, "equity": equity, "results": results, "intents": intents}


def main() -> int:
    parser = argparse.ArgumentParser(description="Meridian FX Carry Momentum live paper-trading bot")
    parser.add_argument("--once", action="store_true", help="run a single cycle and exit")
    parser.add_argument("--dry-run", action="store_true", help="decide but do not send orders")
    args = parser.parse_args()
    api_key = (os.environ.get("CT_API_KEY") or "").strip()
    commit8 = (os.environ.get("RACE_COMMIT8") or "").strip().lower()
    if not api_key:
        print("CT_API_KEY is required", file=sys.stderr)
        return 2
    if len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8):
        print("RACE_COMMIT8 must be 8 hex characters", file=sys.stderr)
        return 2
    base_url = (os.environ.get("PREDICTED_API_URL") or "https://api.predicted.gg").strip()
    symbols = [s.strip() for s in (os.environ.get("TRADE_SYMBOLS") or ",".join(DEFAULT_SYMBOLS)).split(",") if s.strip()]
    poll = max(60, int(os.environ.get("POLL_INTERVAL_SEC", "300")))
    api = Api(base_url, api_key)
    state = load_state()
    while True:
        try:
            run_once(api, state, commit8, symbols, dry_run=args.dry_run)
        except Exception as exc:
            log("cycle_error", error=str(exc)[:300])
        if args.once:
            break
        time.sleep(poll)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
