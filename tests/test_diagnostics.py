# SPDX-FileCopyrightText: 2026 Jonas Niesner
# SPDX-License-Identifier: MIT
# Based on E-paper LUT research by Jonas Niesner (https://github.com/jonasniesner/epaper-lut-research), MIT code.
"""Offline models on synthetic inputs only."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from epdlut import bwry, charge, s6, timing


class Diagnostics(unittest.TestCase):
    def test_voltage_seconds(self):
        t = s6.blank_table()
        s6.set_block(t, 1, s6.pack([("K", 2), ("S", 2)]))
        s6.set_block(t, "LUTC", s6.lutc_schedule_rows([(2, 2), (2, 7)]))
        e = s6.finalize(t)
        opt = dict(pwr=bytes(6), panel="7.09", codes=[1])
        fixed = charge.gate(e, pll=4, **opt)
        dynamic = charge.gate(e, pll=8, measured=(14.82, -14.69), **opt)
        self.assertTrue(dynamic["pass"])
        self.assertEqual(dynamic["q_sf"][1], 0)
        self.assertEqual(fixed["voltage_seconds"]["nominal"][1], 0)
        self.assertAlmostEqual(dynamic["voltage_seconds"]["nominal"][1], 0.3546)
        self.assertAlmostEqual(dynamic["voltage_seconds"]["measured"][1],
                               (14.82 * 20.35 - 14.69 * 8.53) * 2 / 1000, places=6)
        self.assertIsNone(charge.gate(e, pll=0, **opt)["voltage_seconds"]["nominal"][1])
        for pair in ((float("nan"), -15), (15, 15), (0, -15)):
            with self.assertRaises(ValueError):
                charge.gate(e, pll=8, measured=pair, **opt)

    def test_window(self):
        for frames in (11, 49, 50):
            e = bwry.build(bytes(7), {0: [("0", frames-1)]})
            self.assertEqual(timing.refresh_s(e, "2.9bwry", 2), round(frames * 19.97 / 1000, 3))
            self.assertEqual(timing.refresh_s(e, "2.9bwry", 2, window=True),
                             round((frames + (frames < 50)) * 19.97 / 1000, 3))
            self.assertIsNone(timing.refresh_s(e, "4.2x4", 2, window=True))

    def test_dynamic_bwry(self):
        t = bwry.decode(bwry.build(bytes(7), {0: [("0", 10)]}))
        t.blocks[0].rows[:2] = [bwry.zero_row(6, 1), bwry.zero_row(5, 1)]
        t.blocks[0].rows[0].f4 = ("W", "0")  # S6 bit mapping gives 2
        t.blocks[0].rows[1].f4 = ("L", "K")  # 7
        e = bwry.encode(t)
        self.assertIsNone(timing.refresh_s(e, "2.9bwry", 8))
        for opts in (dict(rates=[2, 7]), dict(assume_s6_rates=True)):
            self.assertEqual(timing.refresh_s(e, "2.9bwry", 8, **opts), 0.163)
            self.assertIsNone(timing.refresh_s(e, "2.9bwry", 8, window=True, **opts))
            self.assertIsNone(timing.refresh_s(e, "4.2x4", 8, **opts))
        for rates in ([2], [2, 8], [2, -1]):
            with self.assertRaises(ValueError):
                timing.refresh_s(e, "2.9bwry", 8, rates=rates)
