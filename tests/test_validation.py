# SPDX-FileCopyrightText: 2026 Jonas Niesner
# SPDX-License-Identifier: MIT
# Based on E-paper LUT research by Jonas Niesner (https://github.com/jonasniesner/epaper-lut-research), CC BY-SA 4.0 tables / MIT code
"""Offline gate regression tests. No panel I/O."""
import io
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from epdlut import bwry, lint

S6 = ROOT / "luts/s6/s73_homemark_H16M10.bin"
NULL = ROOT / "luts/bwry/bwry_test_null.bin"


class TestValidation(unittest.TestCase):
    def test_bad_duration_stops_before_expansion(self):
        with patch.object(bwry.BRow, "segments", side_effect=AssertionError):
            for value in (0xff, 0x00):
                self.assertFalse(lint.lint_bwry(bytes([value]) * 535)["pass"])
        with self.assertRaises(ValueError):
            bwry.dc(bytes(535))

    def test_termination(self):
        t = bwry.decode(NULL.read_bytes())
        for b in t.blocks:
            for r in b.rows:
                r.M = 1
        self.assertFalse(lint.lint_bwry(bwry.encode(t))["pass"])
        for b in t.blocks:
            b.rows = [bwry.zero_row(1, 1) for _ in range(8)]
        self.assertTrue(lint.lint_bwry(bwry.encode(t))["pass"])

    def test_invalid_builder_segments(self):
        for tracks in ({6: []}, {1: [("K", -1)]}, {1: [("0", 20001)]}):
            with self.assertRaises(ValueError):
                bwry.build(bytes(7), tracks)

    def test_envelope(self):
        e = NULL.read_bytes()
        fields = {k: [v, v] for k, v in zip(bwry.HEADER_FIELDS, e)}
        fields["PLL"] = {"allowed": [2, 8]}
        self.assertTrue(lint.lint_bwry(e, envelope=fields, require_envelope=True)["pass"])
        self.assertTrue(lint.lint_bwry(e, envelope={"PLL": [2, 8]})["warn"])
        self.assertFalse(lint.lint_bwry(e, require_envelope=True)["pass"])
        self.assertFalse(lint.lint_bwry(e, envelope={"PLL": [2, 8]}, require_envelope=True)["pass"])
        for bad in ({}, {"x": [0, 1]}, {"PLL": [8, 2]}, {"PLL": {"allowed": [1, 8]}},
                    {"PLL": [True, 8]}, {"PLL": {"allowed": []}}, {"RAIL_3": [120, 120]}):
            self.assertFalse(lint.lint_bwry(e, envelope=bad)["pass"], bad)

    def test_mode1_rails_in_register_order(self):
        def warnings(byte2, byte3, level):
            header = bytes([0, 0x22, byte2, byte3, 0x22, 0x20, 2])
            table = bwry.build(header, {1: [(level, 10)], 5: [("K", 10)]})
            return [w for w in lint.lint_bwry(table)["warn"] if "Mode-1" in w]
        self.assertFalse(warnings(0x2D, 0x2D, "W"))   # white inside the stock range, black not driven
        self.assertTrue(warnings(0x2D, 0x78, "W"))    # stock order copied without swapping
        self.assertFalse(warnings(0x78, 0x2B, "K"))
        self.assertTrue(warnings(0x2D, 0x2B, "K"))
        for path in sorted((ROOT / "luts/bwry").glob("*.bin")):
            self.assertFalse([w for w in lint.lint_bwry(path.read_bytes())["warn"] if "Mode-1" in w], path.name)

    def test_unrounded_gate(self):
        with patch.object(bwry, "dc", return_value=[15.001, 0, 0, 0]):
            self.assertFalse(lint.lint_bwry(NULL.read_bytes())["pass"])
        for tol in (float("nan"), 16):
            self.assertFalse(lint.lint_bwry(NULL.read_bytes(), tol=tol)["pass"])

    def test_sequence_integrity(self):
        for bad in ([], ["UPLOAD"], ["UPLOAD", "UPLOAD", "REFRESH", "POF"],
                    ["REFRESH", "02"], ["REFRESH", "POF 02 01"], ["REFRESH", "RST", "POF"],
                    ["UPLOAD", "typo", "REFRESH", "POF"], ["POF", "REFRESH", "POF"]):
            self.assertFalse(lint.lint_sequence(bad)["pass"], bad)
        steps = ["REFRESH", "02 00", "tsc", "UPLOAD", "# comment", "REFRESH", "POF 02 00"]
        self.assertTrue(lint.lint_sequence(steps)["pass"])
        self.assertFalse(lint.lint_sequence(steps)["warn"])
        self.assertTrue(lint.lint_sequence(["REFRESH", "POF"])["warn"])

    def test_invalid_s6_inputs(self):
        for kw in (dict(codes=[8]), dict(codes=[]), dict(measured=(float("nan"), -15)),
                   dict(measured=(15, 15)), dict(panel="2.9bwry"), dict(busy_timeout=float("inf")),
                   dict(cdi=256), dict(pll=256), dict(panel="7.09", pll=0)):
            self.assertFalse(lint.lint_s6(S6.read_bytes(), pwr="3F 00 1E 18 23 3E", **kw)["pass"], kw)

    def test_ignored_flags_rejected(self):
        for args in ([str(S6), "--vsh", "15"], [str(S6), "--pair"], [str(NULL), "--codes", "0"],
                     [str(NULL), "--seq", "trace"], [str(S6), "--forbid", "xx"], [str(S6), "--stock", str(S6)],
                     [str(NULL), "--stock", str(S6)]):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                lint.main(args)
            self.assertEqual(exc.exception.code, 2)
