"""Unit tests for the FX decision function in strategy/bot.py (no network)."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from strategy import bot, risk, signals

UP = [1.0 * (1.0005 ** i) for i in range(300)]
DOWN = [1.0 * (0.99987 ** i) for i in range(300)]
FLAT = [1.0] * 300


class TestDecide(unittest.TestCase):
    def test_longs_uptrend_and_shorts_downtrend(self):
        closes = {"EUR-USD.KRAKEN": UP, "USD-CAD.KRAKEN": DOWN, "EUR-GBP.MASSIVE_FX": FLAT}
        intents = bot.decide({}, closes, 100_000.0, {})
        by_sym = {i["symbol"]: i for i in intents}
        self.assertEqual(by_sym["EUR-USD.KRAKEN"]["action"], "buy")
        self.assertEqual(by_sym["USD-CAD.KRAKEN"]["action"], "sell")
        self.assertNotIn("EUR-GBP.MASSIVE_FX", by_sym)
        self.assertEqual(by_sym["EUR-USD.KRAKEN"]["position_effect"], "open")

    def test_respects_max_names(self):
        closes = {f"P{i}-USD.KRAKEN": UP for i in range(10)}
        intents = bot.decide({}, closes, 100_000.0, {})
        self.assertEqual(len(intents), risk.MAX_NAMES)

    def test_total_notional_within_gross_cap(self):
        closes = {f"P{i}-USD.KRAKEN": UP for i in range(10)}
        intents = bot.decide({}, closes, 100_000.0, {})
        self.assertLessEqual(sum(i["notional"] for i in intents), 100_000.0 * risk.MAX_GROSS_EXPOSURE + 1e-6)

    def test_exit_long_on_stop_loss(self):
        positions = {"EUR-USD.KRAKEN": {"symbol": "EUR-USD.KRAKEN", "qty": "1000", "mark_price": "0.99"}}
        falling = [1.0] * 299 + [0.99]
        intents = bot.decide(positions, {"EUR-USD.KRAKEN": falling}, 100_000.0, {"EUR-USD.KRAKEN": 1.0},
                             {"EUR-USD.KRAKEN": 1})
        sells = [i for i in intents if i["symbol"] == "EUR-USD.KRAKEN" and i.get("close")]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["why"], "stop_loss")
        self.assertEqual(sells[0]["action"], "sell")
        self.assertEqual(sells[0]["position_effect"], "close")

    def test_exit_short_buys_to_close(self):
        positions = {"EUR-USD.KRAKEN": {"symbol": "EUR-USD.KRAKEN", "qty": "-1000", "mark_price": "1.01"}}
        rising = [1.0] * 299 + [1.01]
        intents = bot.decide(positions, {"EUR-USD.KRAKEN": rising}, 100_000.0, {"EUR-USD.KRAKEN": 1.0},
                             {"EUR-USD.KRAKEN": -1})
        closes = [i for i in intents if i["symbol"] == "EUR-USD.KRAKEN" and i.get("close")]
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0]["action"], "buy")
        self.assertEqual(closes[0]["qty"], 1000.0)

    def test_exit_on_signal_flip(self):
        positions = {"EUR-USD.KRAKEN": {"symbol": "EUR-USD.KRAKEN", "qty": "1000", "mark_price": str(DOWN[-1])}}
        intents = bot.decide(positions, {"EUR-USD.KRAKEN": DOWN}, 100_000.0, {"EUR-USD.KRAKEN": DOWN[-1]},
                             {"EUR-USD.KRAKEN": 1})
        closes = [i for i in intents if i["symbol"] == "EUR-USD.KRAKEN" and i.get("close")]
        self.assertEqual(len(closes), 1)
        self.assertEqual(closes[0]["why"], "signal_flip")

    def test_neutral_score_does_not_exit(self):
        # A very mild uptrend whose score sits inside the neutral band (direction 0)
        # must NOT close a long: that is hysteresis, not a reversal.
        neutral_up = [1.0 * (1.00001 ** i) * (1.001 if i % 2 == 0 else 0.999) for i in range(300)]
        self.assertEqual(signals.trend_direction(signals.momentum_score(neutral_up, 120, 120), risk.TREND_THRESHOLD), 0)
        positions = {"EUR-USD.KRAKEN": {"symbol": "EUR-USD.KRAKEN", "qty": "1000", "mark_price": str(neutral_up[-1])}}
        intents = bot.decide(positions, {"EUR-USD.KRAKEN": neutral_up}, 100_000.0, {"EUR-USD.KRAKEN": neutral_up[-1]},
                             {"EUR-USD.KRAKEN": 1})
        closes = [i for i in intents if i["symbol"] == "EUR-USD.KRAKEN" and i.get("close")]
        self.assertEqual(closes, [])

    def test_no_duplicate_entry_for_held_symbol(self):
        positions = {"EUR-USD.KRAKEN": {"symbol": "EUR-USD.KRAKEN", "qty": "1000", "mark_price": "1.0"}}
        intents = bot.decide(positions, {"EUR-USD.KRAKEN": UP}, 100_000.0, {"EUR-USD.KRAKEN": 1.0},
                             {"EUR-USD.KRAKEN": 1})
        self.assertFalse([i for i in intents if i["symbol"] == "EUR-USD.KRAKEN" and not i.get("close")])

    def test_pending_symbol_is_skipped(self):
        closes = {"EUR-USD.KRAKEN": UP, "GBP-USD.KRAKEN": UP}
        intents = bot.decide({}, closes, 100_000.0, {}, pending_symbols={"EUR-USD.KRAKEN"})
        self.assertEqual([i["symbol"] for i in intents], ["GBP-USD.KRAKEN"])

    def test_second_tranche_after_interval(self):
        positions = {"EUR-USD.KRAKEN": {"symbol": "EUR-USD.KRAKEN", "qty": "1000", "mark_price": str(UP[-1])}}
        ent = {"EUR-USD.KRAKEN": UP[-1], "EUR-USD.KRAKEN:at": 1_000_000.0}
        dirs = {"EUR-USD.KRAKEN": 1}
        early = bot.decide(positions, {"EUR-USD.KRAKEN": UP}, 100_000.0, ent, dirs, None, {"EUR-USD.KRAKEN": 1},
                            now_ts=1_000_000.0 + 10)
        self.assertEqual(early, [])
        late = bot.decide(positions, {"EUR-USD.KRAKEN": UP}, 100_000.0, ent, dirs, None, {"EUR-USD.KRAKEN": 1},
                           now_ts=1_000_000.0 + risk.TRANCHE_INTERVAL_SEC + 1)
        self.assertEqual(len(late), 1)
        self.assertIn("tranche2", late[0]["why"])


if __name__ == "__main__":
    unittest.main()
