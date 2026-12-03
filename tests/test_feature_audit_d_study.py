"""Feature audit step D: the variant formulas change exactly the intended weights and nothing else."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts", "backtesting"))
import feature_audit_d_study as fa  # noqa: E402
import rules_replay_study as rr  # noqa: E402


def _load(src, name):
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, f"{name}.py")
        with open(p, "w", encoding="utf-8") as f:
            f.write(src)
        return rr.load_version(p, name)


class TestVariants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(fa.SCORING, encoding="utf-8") as f:
            cls.src = f.read()
        cls.v = {k: _load(s, f"scoring_fa_test_{k}") for k, s in fa.variant_sources(cls.src).items()}

    def test_line_counts(self):
        self.assertEqual(fa.neutral_trend(self.src)[1], fa.TREND_LINES)
        self.assertEqual(fa.neutral_pattern(self.src)[1], fa.PATTERN_LINES)

    def test_trend_neutral_removes_only_the_trend_weights(self):
        weak = {"lt_trend": "Weak", "industry_strength": "Weak"}
        strong = {"lt_trend": "Strong", "industry_strength": "Strong", "market_regime": "Neutral"}
        self.assertEqual(self.v["trend_neutral"].long_score(weak), 0.0)
        self.assertEqual(self.v["trend_neutral"].short_score(strong), self.v["now"].short_score({"market_regime": "Neutral"}))
        self.assertGreater(self.v["now"].long_score(weak), 0.0)              # today: Weak is rewarded
        mf = {"money_flow": "Strong"}                                          # money flow is not a trend weight
        self.assertEqual(self.v["trend_neutral"].short_score(mf), self.v["now"].short_score(mf))

    def test_pattern_neutral_removes_only_the_pattern_coefficients(self):
        pat = {"candlestick_score": 2.0, "chart_score": 2.0, "momentum_score": 2.0}
        self.assertEqual(self.v["pattern_neutral"].short_score(pat), self.v["now"].short_score({}))
        self.assertLess(self.v["now"].short_score(pat), self.v["now"].short_score({}))   # today: contrarian
        self.assertEqual(self.v["pattern_neutral"].long_score({"lt_trend": "Weak"}), self.v["now"].long_score({"lt_trend": "Weak"}))

    def test_both(self):
        f = {"candlestick_score": 2.0, "lt_trend": "Weak", "industry_strength": "Weak"}
        self.assertEqual(self.v["both"].long_score(f), 0.0)

    def test_guard_against_a_changed_scoring_file(self):
        with self.assertRaises(SystemExit):
            fa.variant_sources(self.src.replace("* -0.30", "* -0.31", 1))


if __name__ == "__main__":
    unittest.main()
