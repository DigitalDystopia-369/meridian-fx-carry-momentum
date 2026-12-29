"""Signal library for the Meridian FX Carry Momentum desk (predicted-forex-week-01).

Pure functions only: plain numbers and lists in, plain numbers out, so the
whole module is unit-tested offline without network access.

Design
------
The venue scores annualised MPPM(gamma = 10) over five forex trading-day
splits (260 days a year, each day ending at 17:00 New York time).  The
gamma=10 penalty is steep on daily volatility and a liquidation scores -100,
so the desk trades a small number of liquid FX pairs, sized inversely to their
realised volatility, taking a long position when risk-adjusted momentum is
clearly positive and a short position when it is clearly negative.  Every
value is computed causally from hourly closes.
"""

from __future__ import annotations

import math

HOURS_PER_YEAR = 24 * 260


def log_returns(closes: list[float]) -> list[float]:
    """Consecutive log returns; empty when fewer than two closes are given."""
    out: list[float] = []
    for i in range(1, len(closes)):
        if closes[i - 1] > 0.0 and closes[i] > 0.0:
            out.append(math.log(closes[i] / closes[i - 1]))
    return out


def volatility(closes: list[float], window: int = 120) -> float | None:
    """Annualised volatility of the last ``window`` hourly log returns."""
    rets = log_returns(closes[-(window + 1):])
    if len(rets) < max(10, window // 2):
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(HOURS_PER_YEAR)


def ema(values: list[float], span: int) -> float | None:
    """Exponential moving average with smoothing ``2/(span+1)``."""
    if not values or span <= 0:
        return None
    alpha = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out = alpha * v + (1.0 - alpha) * out
    return out


def momentum_score(closes: list[float], lookback: int = 120, vol_window: int = 120) -> float:
    """Risk-adjusted momentum over ``lookback`` hours: total log return divided
    by annualised volatility (floored at 0.02 so a quiet pair cannot get an
    unbounded score).  Positive = uptrend, negative = downtrend, 0 = no data."""
    if len(closes) < lookback + 1:
        return 0.0
    start = closes[-(lookback + 1)]
    end = closes[-1]
    if start <= 0.0 or end <= 0.0:
        return 0.0
    total = math.log(end / start)
    vol = volatility(closes, vol_window)
    if vol is None:
        return 0.0
    return total / max(vol, 0.02)


def trend_direction(score: float, threshold: float = 0.02) -> int:
    """+1 for a long signal, -1 for a short signal, 0 for no signal."""
    if score >= threshold:
        return 1
    if score <= -threshold:
        return -1
    return 0


def max_drawdown(closes: list[float]) -> float:
    """Maximum peak-to-trough decline as a positive fraction (0.05 = 5%)."""
    peak = 0.0
    worst = 0.0
    for p in closes:
        if p > peak:
            peak = p
        if peak > 0.0:
            worst = max(worst, (peak - p) / peak)
    return worst


def drawdown_guard(closes: list[float], soft: float = 0.01, hard: float = 0.05) -> float:
    """Multiplier in [0, 1] that fades exposure as drawdown deepens."""
    dd = max_drawdown(closes)
    if dd <= soft:
        return 1.0
    if dd >= hard:
        return 0.0
    return (hard - dd) / (hard - soft)


def position_target(score: float, vol: float | None, equity: float, price: float,
                      max_weight: float = 0.15, target_vol: float = 0.06,
                      min_score: float = 0.02) -> float:
    """Notional target (USD) for one symbol.

    * 0 when the score is below ``min_score`` or the price/volatility is invalid.
    * Inverse-volatility weight ``target_vol / vol`` capped at ``max_weight``.
    * Confidence scaling in [0.5, 1.0] from the score strength.
    """
    if price <= 0.0 or equity <= 0.0 or vol is None or vol <= 0.0:
        return 0.0
    if abs(score) < min_score:
        return 0.0
    raw_weight = min(max_weight, target_vol / max(vol, 1e-6))
    confidence = min(1.0, 0.5 + 0.5 * min(1.0, (abs(score) - min_score) / 0.5))
    return equity * raw_weight * confidence


def tranche_notional(target: float, placed: int, first_share: float = 0.5) -> float:
    """Notional of the next entry tranche: first_share at entry, the rest 30+ min later."""
    if placed <= 0:
        return target * first_share
    if placed == 1:
        return target * (1.0 - first_share)
    return 0.0


def unit_value_usd(symbol: str, price: float) -> float:
    """What one unit of a pair is worth in US dollars: its price when quoted
    in USD (EUR-USD), or 1.0 when USD is the base currency (USD-CAD)."""
    base, _, quote = symbol.split(".")[0].partition("-")
    if quote == "USD":
        return price
    if base == "USD":
        return 1.0
    raise ValueError(f"{symbol} has no US dollar side")


def has_stale_print(closes: list[float], max_jump: float = 0.01) -> bool:
    """True when the last hourly close jumps more than ``max_jump`` from the
    previous one (a thin/stale venue print, not a real one-hour FX move)."""
    if len(closes) < 2:
        return False
    prev, last = closes[-2], closes[-1]
    if prev <= 0.0 or last <= 0.0:
        return True
    return abs(last / prev - 1.0) > max_jump
