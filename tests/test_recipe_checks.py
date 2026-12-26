# SPDX-FileCopyrightText: 2026 Jonas Niesner
# SPDX-License-Identifier: MIT
# Based on E-paper LUT research by Jonas Niesner (https://github.com/jonasniesner/epaper-lut-research), MIT code.
"""Offline regressions for stock-input checks and recipe publication."""
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import synthetic
from epdlut import lint, recipe, s6


class RecipeChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src, self.out, self.live = [Path(tmp.name, name) for name in ("stock", "output", "live")]
        self.src.write_bytes(synthetic.fake_set_73())

    def cli(self, *args):
        self.log = io.StringIO()
        with redirect_stdout(self.log), redirect_stderr(self.log):
            return recipe.main(list(map(str, args)))

    def test_green_dwell(self):
        for n in (14, 15, 17):
            t = s6.decode_table(self.src.read_bytes())
            rows = t.slots[6].rows
            rows[2].phases[1].tp = n
            rows[4].phases[0].tp -= n - 10
            for scale in (0.5, 1):
                built, _ = recipe.track73(s6.finalize(t), "G", scale)
                self.assertEqual(s6.segments(built, 7)[-2], ("", n))

    def test_matched_green(self):
        for name, scale, expected in (("GQ_0750", 0.75, 30), ("GD_1000", 1, 60)):
            t = s6.decode_table(self.src.read_bytes())
            rows = t.slots[6].rows
            rows[2:5] = s6.pack([("WK", 50)]) + [s6.Row(1, 1, 0, [s6.Phase("", 60)] * 2 + [s6.Phase("", 0)] * 4)] + s6.pack([("WK", 40)])
            built, _ = recipe.track73(s6.finalize(t), "G", scale, green=name)
            self.assertEqual(s6.segments(built, 7)[-2], ("", expected))
        with self.assertRaises(ValueError):
            recipe.track73(self.src.read_bytes(), "G", 0.75, green="GQ_0750")
        with self.assertRaises(ValueError):
            recipe.track73(self.src.read_bytes(), "G", 1, green="GQ_0750")

    def test_failed_gate_preserves_previous_output(self):
        t = s6.decode_table(self.src.read_bytes())
        t.slots[0].rows[0].phases[0].level = ""  # the balancing pulse is missing, same length
        self.src.write_bytes(s6.finalize(t))
        self.out.write_bytes(b"previous")
        for command in ("replica", "fast73"):
            self.assertEqual(self.cli(command, self.src, self.out), 1)
            self.assertIn("nominal rails", self.log.getvalue())
            self.assertEqual(self.out.read_bytes(), b"previous")

    def test_stock_set_is_the_limit_at_measured_rails(self):
        stock = synthetic.fake_set_709()
        self.src.write_bytes(stock)
        for variant in ("F3c", "G13"):
            self.assertEqual(self.cli("fast709", self.src, self.out, "--variant", variant), 0, self.log.getvalue())
            self.assertIn("q_sf at measured rails", self.log.getvalue())
        opt = dict(panel="7.09", pwr=recipe.pwr_from_header(stock, "0F 00"), pll=4, codes=[0, 1, 2, 3, 5, 6],
                   measured=recipe.MEAS_709)
        # the stock set passes 1 S-frame there itself, so a table is compared with it
        alone = lint.lint_s6(stock, **opt)
        self.assertFalse(alone["pass"])
        self.assertTrue(any("--stock" in x for x in alone["warn"]))
        self.assertTrue(lint.lint_s6(stock, stock=stock, **opt)["pass"])
        t = s6.decode_table(stock)
        for k in opt["codes"]:
            t.slots[k].rows[3].RA = 40  # more S/K pairs, balanced at nominal rails only
        worse = lint.lint_s6(s6.finalize(t), stock=stock, **opt)
        self.assertFalse(worse["pass"])
        self.assertTrue(all("measured rails" in x for x in worse["fail"]), worse["fail"])
        self.assertFalse(lint.lint_s6(stock, stock=stock, **{**opt, "measured": None})["pass"])

    def test_live_match_and_ignored_trailer(self):
        t = s6.decode_table(self.src.read_bytes())
        for k in (4, 7):
            s6.set_block(t, k, s6.pad_rows(t.refresh_frames()))
        self.src.write_bytes(s6.finalize(t))
        self.live.write_bytes(self.src.read_bytes()[:-1] + b"\x00")
        self.assertEqual(self.cli("replica", self.src, self.out, "--live-set", self.live), 0)
        self.assertEqual(self.src.read_bytes(), self.out.read_bytes())

    def test_invalid_args_and_inputs(self):
        self.live.write_bytes(synthetic.fake_set_709())
        for args in [
            ("replica", self.src, self.out, "--live-set", self.live),
            ("replica", self.src, self.out, "--panel", "7.09", "--pwr-prefix", "3F 00"),
            ("replica", self.src, self.src),
            ("flash73", self.src, self.out, "--vsh", "15"),
            ("flash73", self.src, self.out, "--vsh", "nan", "--vsl", "-15"),
            ("track73", self.src, self.out, "--colour", "B", "--scale", "0"),
            ("fast709", self.src, self.out),
            ("mix709", self.live, self.live, self.out),
            ("replica", self.src, self.out, "--index", "-1"),
        ]:
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.cli(*args)
        self.src.write_bytes(self.src.read_bytes() + b"extra")
        with self.assertRaises(SystemExit):
            self.cli("replica", self.src, self.out)
        self.assertFalse(self.out.exists())

    def test_dual_replica_defaults(self):
        self.src.write_bytes(synthetic.fake_set_709())
        self.assertEqual(self.cli("replica", self.src, self.out, "--panel", "7.09"), 0)
        self.assertIn("PWR 0F 00", self.log.getvalue())
        self.assertIn("PLL 04", self.log.getvalue())
