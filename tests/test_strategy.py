"""Offline unit tests for the Meridian FX Carry Momentum signal library.

Run: python -m unittest discover -s tests -v   (from the repository root)
"""

from __future__ import annotations

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from strategy import signals, risk

UP = [1.0 * (1.0005 ** i) for i in range(300)]
DOWN = [1.0 * (0.9995 ** i) for i in range(300)]
FLAT = [1.0] * 300


class TestSignals(unittest.TestCase):
    def test_log_returns(self):
        r = signals.log_returns([10.0, 11.0, 12.1])
        self.assertEqual(len(r), 2)
        self.assertAlmostEqual(r[0], math.log(1.1), places=9)

    def test_volatility_zero_on_flat(self):
        self.assertAlmostEqual(signals.volatility([1.1] * 200, 120), 0.0, places=12)

    def test_volatility_positive_on_noisy_series(self):
        prices = [1.1, 1.105, 1.1, 1.108, 1.102, 1.11, 1.104, 1.112, 1.106, 1.115] * 20
        v = signals.volatility(prices, 120)
        self.assertIsNotNone(v)
        self.assertGreater(v, 0.0)

    def test_momentum_sign(self):
        self.assertGreater(signals.momentum_score(UP, 120, 120), 0.0)
        self.assertLess(signals.momentum_score(DOWN, 120, 120), 0.0)
        self.assertEqual(signals.momentum_score(FLAT, 120, 120), 0.0)
        self.assertEqual(signals.momentum_score([1.0, 1.1], 120, 120), 0.0)

    def test_trend_direction(self):
        self.assertEqual(signals.trend_direction(0.10), 1)
        self.assertEqual(signals.trend_direction(-0.10), -1)
        self.assertEqual(signals.trend_direction(0.001), 0)

    def test_ema(self):
        self.assertAlmostEqual(signals.ema([5.0] * 10, 5), 5.0)
        self.assertGreater(signals.ema([1, 2, 3, 4, 5, 6, 7, 8], 3), 6.0)

    def test_drawdown_and_guard(self):
        self.assertAlmostEqual(signals.max_drawdown([100, 120, 90, 130]), 0.25)
        self.assertEqual(signals.drawdown_guard([100, 100.2, 100.3], 0.01, 0.05), 1.0)
        self.assertEqual(signals.drawdown_guard([100, 90], 0.01, 0.05), 0.0)

    def test_position_target_sign_agnostic(self):
        a = signals.position_target(0.30, 0.08, 100000.0, 1.1)
        b = signals.position_target(-0.30, 0.08, 100000.0, 1.1)
        self.assertAlmostEqual(a, b)
        self.assertGreater(a, 0.0)

    def test_position_target_zero_below_threshold(self):
        self.assertEqual(signals.position_target(0.001, 0.08, 100000.0, 1.1), 0.0)

    def test_position_target_inverse_vol(self):
        hi = signals.position_target(0.5, 0.10, 100000.0, 1.1, max_weight=1.0, target_vol=0.05)
        lo = signals.position_target(0.5, 0.05, 100000.0, 1.1, max_weight=1.0, target_vol=0.05)
        self.assertLess(hi, lo)
        self.assertGreater(hi, 0.0)

    def test_tranche_notional(self):
        first = signals.tranche_notional(10000.0, 0)
        second = signals.tranche_notional(10000.0, 1)
        third = signals.tranche_notional(10000.0, 2)
        self.assertAlmostEqual(first + second, 10000.0)
        self.assertEqual(third, 0.0)

    def test_unit_value_usd(self):
        self.assertAlmostEqual(signals.unit_value_usd("EUR-USD.KRAKEN", 1.09), 1.09)
        self.assertEqual(signals.unit_value_usd("USD-CAD.KRAKEN", 1.36), 1.0)
        with self.assertRaises(ValueError):
            signals.unit_value_usd("EUR-GBP.KRAKEN", 0.85)

    def test_has_stale_print(self):
        self.assertFalse(signals.has_stale_print([1.0, 1.001, 1.002]))
        self.assertTrue(signals.has_stale_print([163.4, 161.0]))
        self.assertTrue(signals.has_stale_print([161.0, 163.4]))
        self.assertFalse(signals.has_stale_print([1.0]))
        self.assertTrue(signals.has_stale_print([1.0, 0.0]))


class TestRisk(unittest.TestCase):
    def test_allowed_notional_respects_gross_cap(self):
        a = risk.allowed_notional(100000.0, 0.0, 1.1)
        self.assertAlmostEqual(a, 100000.0 * risk.MAX_SINGLE_WEIGHT)
        b = risk.allowed_notional(100000.0, 58000.0, 1.1)
        self.assertAlmostEqual(b, 2000.0)
        c = risk.allowed_notional(100000.0, 60000.0, 1.1)
        self.assertEqual(c, 0.0)

    def test_should_exit_long(self):
        self.assertEqual(risk.should_exit(1, 1.0, 0.990), "stop_loss")
        self.assertEqual(risk.should_exit(1, 1.0, 1.02), "take_profit")
        self.assertIsNone(risk.should_exit(1, 1.0, 1.005))

    def test_should_exit_short(self):
        self.assertEqual(risk.should_exit(-1, 1.0, 1.005), "stop_loss")
        self.assertEqual(risk.should_exit(-1, 1.0, 0.985), "take_profit")
        self.assertIsNone(risk.should_exit(-1, 1.0, 0.997))

    def test_clamp_weight(self):
        self.assertEqual(risk.clamp_weight(0.9), risk.MAX_SINGLE_WEIGHT)
        self.assertEqual(risk.clamp_weight(-0.1), 0.0)


if __name__ == "__main__":
    unittest.main()
