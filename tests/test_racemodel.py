import unittest

from pitwall.common import racemodel as rm

MODEL = {"deg": dict(rm.PRIOR_DEG), "offset": dict(rm.PRIOR_OFFSET), "life": {"SOFT": 22, "MEDIUM": 32, "HARD": 45}}
STATE = {"current_lap": 15, "total_laps": 57, "compound": "MEDIUM", "tyre_age": 15, "compounds_used": ["MEDIUM"],
         "pit_loss": 22.0, "wet": False}


class Verifier(unittest.TestCase):
    def test_two_compound_rule(self):
        ev = rm.evaluate_plan({"stops": [{"pit_lap": 35, "compound": "MEDIUM"}]}, STATE, MODEL)
        self.assertTrue(any("two-compound" in i for i in ev["issues"]))

    def test_wet_race_exempt(self):
        ev = rm.evaluate_plan({"stops": [{"pit_lap": 35, "compound": "MEDIUM"}]}, {**STATE, "wet": True}, MODEL)
        self.assertFalse(any("two-compound" in i for i in ev["issues"]))

    def test_past_and_tyre_life(self):
        ev = rm.evaluate_plan({"stops": [{"pit_lap": 10, "compound": "HARD"}]}, STATE, MODEL)
        self.assertTrue(any("not after the current lap" in i for i in ev["issues"]))
        ev = rm.evaluate_plan({"stops": []}, STATE, MODEL)
        self.assertTrue(any("usable life" in i for i in ev["issues"]))

    def test_best_plans_are_valid_and_sorted(self):
        best = rm.best_plans(STATE, MODEL)
        self.assertTrue(best)
        times = [b["race_time_s"] for b in best]
        self.assertEqual(times, sorted(times))
        for b in best:
            self.assertEqual(rm.evaluate_plan(b, STATE, MODEL)["issues"], [])

    def test_higher_degradation_pits_earlier(self):
        lo = rm.best_plans(STATE, MODEL, deg_mult=0.7)[0]["stops"][0]["pit_lap"]
        hi = rm.best_plans(STATE, MODEL, deg_mult=1.5)[0]["stops"][0]["pit_lap"]
        self.assertLessEqual(hi, lo)


class Fit(unittest.TestCase):
    def test_recovers_slope_and_clamps(self):
        laps, stints = [], []
        for d, comp, slope in [(1, "MEDIUM", 0.06), (2, "MEDIUM", 0.06), (3, "HARD", 0.04), (4, "HARD", 0.04)]:
            stints.append({"driver_number": d, "compound": comp, "lap_start": 1, "lap_end": 20, "tyre_age_at_start": 0})
            for lap in range(1, 21):
                laps.append({"driver_number": d, "lap_number": lap, "is_pit_out_lap": lap == 1,
                             "lap_duration": 90 + slope * (lap - 1) - rm.FUEL_EFFECT * lap})
        m = rm.fit_degradation(laps, stints, 20)
        self.assertEqual(m["source"]["MEDIUM"], "fitted")
        self.assertAlmostEqual(m["deg"]["MEDIUM"], 0.057, delta=0.01)   # shrunk slightly toward the 0.055 prior
        self.assertGreaterEqual(min(m["deg"].values()), rm.MIN_DEG)


if __name__ == "__main__":
    unittest.main()
