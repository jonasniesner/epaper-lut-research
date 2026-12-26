# SPDX-FileCopyrightText: 2026 Jonas Niesner
# SPDX-License-Identifier: MIT
# Based on E-paper LUT research by Jonas Niesner (https://github.com/jonasniesner/epaper-lut-research), CC BY-SA 4.0 tables / MIT code
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import synthetic
from epdlut import pairs, planner, recheck, s6


def trace(*frames, **kw):
    return dict(panel="7.3", unit="test", build="test", band=6, stock_sha256="simulation-only",
                frames=[dict(pixels=f) if isinstance(f, str) else f for f in frames], **kw)


class Planner(unittest.TestCase):
    def test_dashboard(self):
        plan = json.loads(Path(__file__).with_name("dashboard.json").read_text())
        result, snapshot = planner.replay(plan)
        self.assertIsNone(snapshot)
        self.assertEqual(result["summary"]["total_ms"], 75686)
        self.assertEqual(result["summary"]["cache_hits"], 0)
        self.assertEqual(planner.replay(plan, "s3")[0]["summary"]["modes"]["stock"], 3)

    def test_joint_coverage(self):
        self.assertEqual(planner.choose({"WB": 2})[1], 2493)
        self.assertEqual(planner.choose({"YB": 1, "WB": 2})[1], 3949)
        self.assertEqual(planner.choose({"KB": 1, "RB": 2})[0], "stock")
        self.assertEqual(planner.choose({"RW": 1})[0], "stock")
        self.assertEqual(planner.choose({"KG": 1, "WG": 2})[1], 15290)
        with self.assertRaises(ValueError):
            planner.choose({"KB": -1})

    def test_aligned_build(self):
        e = planner.compile_table(synthetic.fake_set_73(), "N2", ("N1K_1000", "N1B_0375"), (14.98, -14.98))
        t = s6.decode_table(e)
        for k in (0, 1, 5):
            self.assertEqual(t.slots[k].frames(), t.refresh_frames())
        self.assertEqual(t.slots[4].frames(), 0)
        self.assertEqual(s6.segments(t, 5)[0][0], "")

    def test_state_and_cache(self):
        result, state = planner.replay(trace("W", "B", "B", "W", "B"), overhead_ms=10, miss_ms=50)
        self.assertEqual([x["mode"] for x in result["events"]], ["stock", "N2", "skip", "N2", "N2"])
        self.assertEqual(result["events"][-1]["latency_ms"], 2503)
        self.assertEqual(result["summary"]["cache_hits"], 1)
        self.assertEqual(state["count"], 3)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"snapshot"
            planner.save_state(path, state)
            self.assertEqual(planner.load_state(path), state)
            path.write_text(path.read_text().replace('"count": 3', '"count": 1'))
            self.assertIsNone(planner.load_state(path))
        for kw in (dict(prior_etag="stale"), dict(lost=True), dict(temp_c=24.5),
                   dict(build="changed"), dict(band=7), dict(unit="other"), dict(stock_sha256=None)):
            result, _ = planner.replay(trace(dict(pixels="W", **{"prior_etag": state["etag"], **kw})), state=state)
            self.assertEqual(result["events"][0]["mode"], "stock")

    def test_resume(self):
        _, snapshot = planner.replay(trace(dict(pixels="W", etag="draw1")))
        result, _ = planner.replay(trace(dict(pixels="B", prior_etag="draw1")), state=snapshot)
        self.assertEqual(result["events"][0]["mode"], "N2")
        result, _ = planner.replay(trace("B"), state=snapshot)
        self.assertEqual(result["events"][0]["mode"], "stock")

    def test_widget(self):
        result = planner.indicator_cost([True, False, True, True], 2)
        self.assertEqual(result["busy_ms"], 1860)
        self.assertEqual(result["unpriced_updates"], 1)

    def test_reject_other_stock_profile(self):
        t = s6.blank_table()
        for k in ["LUTC"] + list(range(8)):
            s6.set_block(t, k, s6.pad_rows(949))
        with self.assertRaisesRegex(ValueError, "stock rails"):
            planner.replay(trace("W"), source=s6.finalize(t))

    def test_budget(self):
        result, _ = planner.replay(trace("W", "B", "B", "W", budget=1))
        self.assertEqual(result["events"][-1]["reason"], "budget")
        self.assertEqual(result["events"][-2]["mode"], "skip")
        with self.assertRaises(ValueError):
            planner.replay(trace("W", budget=11))

    def test_cache_eviction(self):
        cache = planner.Cache(1)
        for key, hit in (("x", False), ("x", True), ("y", False), ("x", False)):
            data, actual, size = cache.get(key, lambda: bytes(800))
            self.assertEqual(actual, hit)
            self.assertEqual(data, bytes(800))
            self.assertLess(size, 800)

    def test_score(self):
        row = dict(h0_med=1, h120_med=1.5, h0_worst=3, h120_worst=3)
        self.assertEqual(recheck.score(dict(W=row, R=dict(row, h120_med=1.6),
                                            B=dict(row, h0_worst=3.1), K=dict(row, hold=True))), "W")


class Pairs(unittest.TestCase):
    def test_history(self):
        stock = dict(mode="stock", pixels="WW")
        a = dict(mode="bwry29_K10W10", pixels="KW")
        b = dict(mode="bwry29_BW2_kick3_w10", pixels="WW")
        self.assertEqual(pairs.audit([stock, a])["open_pairs"], 1)
        self.assertFalse(pairs.audit([stock, a, dict(a, pixels="WW")])["issues"])
        for rows in ([a], [stock, a, b], [stock, dict(a, driven=[0, 1])],
                     [dict(stock, pixels="RW"), a], [stock, a, dict(a, lost=True)]):
            self.assertTrue(pairs.audit(rows)["issues"])
        self.assertTrue(pairs.audit([stock] + [dict(b, pixels="KW"), b]*6)["issues"])
        self.assertTrue(pairs.audit([stock] + [a, dict(a, pixels="WW")]*11)["issues"])
