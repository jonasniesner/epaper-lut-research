# SPDX-FileCopyrightText: 2026 Jonas Niesner
# SPDX-License-Identifier: MIT
"""lutlint: static checks for register LUTs before upload. Exit code 0 = pass, 1 = fail.

S6 (800 B) rules:
  L0 length      every block <= 20000 frames (corrupt images decode to huge lengths)
  L1 longest     refresh = longest block (used or not); WARN if the longest block is an unused slot;
                 FAIL if --busy-timeout is shorter than the predicted refresh
  L3 DC          |q_sf| <= 1 per used and border slot at nominal rails. With --vsh/--vsl also at measured rails, there
                 the limit is the worst slot of the stock set (--stock), at least 1
  L4 end level   INFO/WARN: a used slot that drives to the last frame holds that level until POF
  L5 PWR         custom mode needs explicit PWR bytes (custom mode takes the weak rails from PWR, not the header)
  L6 border      the slot selected by CDI bits 7-5 must have frames
  L7 hang        no 8 x 00 run anywhere, no all-zero 8 B header (hangs the 7.09in class with the LUT select bit)
  L8 byte gate   optional (--forbid 00,01,11): bytes some upload paths refuse
  VCOM           LUTC VCOM swing bits: FAIL unless --allow-vcom-swing
JD-BWRY (535 B) rules:
  B0 round trip, B1 all blocks equal length, B2 every block ends (an M = 0 row, or all 8 rows used),
  B3 LUTC (block 0) carries no VCOM drive, B4 DC per code |net| <= 15 V x frames under model A and model B
  (--pair: |code0 + code1| <= 15 for differential partials), B5 header inside --envelope (JSON) if given,
  in register order (stock sets list bytes 2 and 3 the other way round, docs/format-bwry.md 3).
Sequence rule (--seq FILE, one step per line: RST | INIT | TSC | UPLOAD | REFRESH | POF 02 00):
  S1 an UPLOAD must be followed by its REFRESH with no RST/INIT/TSC in between (a TSC read reloads 0x20 on the
     7.09in class; RST reloads the OTP table on every panel); S2 every REFRESH is followed by POF.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from . import bwry, charge, s6, timing

MAX_FRAMES = 20000


def _byte(n):
    return type(n) is int and 0 <= n <= 255


def _finite(n):
    return type(n) in (int, float) and math.isfinite(n)


def lint_s6(e: bytes, panel: str = "7.3", pwr=None, pll: int = 0x02, cdi=None, codes=None, busy_timeout=None,
            measured=None, forbid=(), allow_vcom_swing=False, *, stock=None) -> dict:
    F, W, I = [], [], []
    prof = timing.PROFILES.get(panel)
    if prof is None or prof.family != "s6":
        F.append("S6 panel required")
    if not _byte(pll) or pll > 15 or (cdi is not None and not _byte(cdi)):
        F.append("invalid PLL or CDI")
    if codes is not None:
        codes = list(codes)
        if not codes or any(not _byte(k) or k > 7 for k in codes):
            F.append("expected one or more pixel codes in 0..7")
    forbid = tuple(forbid)
    if not all(_byte(x) for x in forbid):
        F.append("invalid forbidden byte")
    if busy_timeout is not None and (not _finite(busy_timeout) or busy_timeout <= 0):
        F.append("invalid BUSY timeout")
    if measured is None:
        W.append("nominal rails only, no measured pair supplied")
    elif (len(measured) != 2 or not all(_finite(v) for v in measured)
          or not measured[0] > 0 > measured[1]):
        F.append("expected finite positive VSH and negative VSL")
    if stock is not None and (measured is None or len(stock) != 800):
        F.append("the stock set needs 800 bytes and a measured rail pair")
    if F:
        return {"pass": False, "fail": F, "warn": W, "info": I}
    t = s6.decode_table(e)
    bf = t.block_frames()
    if not 1 <= max(bf.values()) <= MAX_FRAMES:
        F.append(f"L0 block length {max(bf.values())} outside 1..{MAX_FRAMES}: corrupt or mis-decoded table")
        return {"pass": False, "fail": F, "warn": W, "info": I}
    cdi = prof.cdi_default if cdi is None else cdi
    if codes is None:
        codes = [k for k in range(8) if k not in prof.hold_codes]
    longest = max(bf.values())
    who = [k for k, v in bf.items() if v == longest]
    vbd = (cdi >> 5) & 7
    border = None if vbd == 7 else vbd
    if not any(k == "LUTC" or k in codes or k == border for k in who):
        W.append(f"L1 the longest block {who} ({longest} fr) is unused: the refresh lasts it anyway")
    rs = timing.refresh_s(e, panel, pll)
    I.append(f"L1 refresh {longest} frames = {rs} s at PLL {pll:02X}")
    if rs is None:
        F.append("L1 no measured timing for this PLL")
    elif busy_timeout is not None and busy_timeout < rs:
        F.append(f"L1 BUSY timeout {busy_timeout} s < predicted refresh {rs} s")
    if pwr is None:
        F.append("L5 no PWR given: custom mode runs on the PWR rails; pass the bytes the firmware writes")
    else:
        g = charge.gate(e, pwr, "custom", codes, cdi, prof.hold_codes, 1.0, measured,
                        allow_end_driven=True, allow_vcom_swing=allow_vcom_swing, panel=panel, pll=pll, stock=stock)
        F += ["L3 " + x if "swing" not in x else "VCOM " + x for x in g["fail"]]
        for x in g["warn"]:
            (I if "end hold" in x else W).append(("L4 " if "end hold" in x else "L3 ") + x)
        I.append(f"L3 q_sf {g['q_sf']}")
        if measured:
            I.append(f"L3 q_sf at measured rails {g['q_sf_measured']}, limit {g['limit_measured']}"
                     + (" (stock set)" if g["limit_measured"] > 1 else ""))
        if pll & 8:
            I.append(f"Dynamic source V·s {g['voltage_seconds']}")
            W.append(g["diagnostic"])
    if border is not None and bf[border] == 0:
        F.append(f"L6 border slot {border} (CDI {cdi:02X}) is empty")
    if e[:8] == b"\x00" * 8:
        F.append("L7 all-zero header")
    if b"\x00" * 8 in e:
        F.append(f"L7 8 x 00 run at byte {e.find(bytes(8))}")
    bad = [i for i, b in enumerate(e) if b in forbid]
    if bad:
        F.append(f"L8 {len(bad)} forbidden byte(s), first at {bad[0]}")
    return {"pass": not F, "fail": F, "warn": W, "info": I}


def _header_checks(header, envelope, require, failures, warnings):
    if envelope is None:
        (failures if require else warnings).append("B5 stock header envelope absent")
        return
    if not isinstance(envelope, dict) or not envelope:
        failures.append("B5 expected a nonempty object of stock header constraints")
        return
    for field, rule in envelope.items():
        if field not in bwry.HEADER_FIELDS:
            failures.append(f"B5 unknown header field {field}")
            continue
        value = header[bwry.HEADER_FIELDS.index(field)]
        if (isinstance(rule, (list, tuple)) and len(rule) == 2 and
                all(_byte(x) for x in rule) and rule[0] <= rule[1]):
            valid = rule[0] <= value <= rule[1]
        elif (isinstance(rule, dict) and set(rule) == {"allowed"} and
              isinstance(rule["allowed"], list) and rule["allowed"] and
              all(_byte(x) for x in rule["allowed"])):
            valid = value in rule["allowed"]
        else:
            failures.append(f"B5 invalid constraint for {field}")
            continue
        if not valid:
            failures.append(f"B5 header {field} = 0x{value:02X} outside the envelope {rule}")
    missing = sorted(set(bwry.HEADER_FIELDS) - set(envelope))
    if missing:
        (failures if require else warnings).append(f"B5 unchecked header fields {missing}")


def lint_bwry(e: bytes, pair: bool = False, envelope: dict | None = None, tol: float = 15.0,
              *, require_envelope: bool = False) -> dict:
    F, W, I = [], [], []
    t = bwry.decode(e)
    if bwry.encode(t) != e:
        F.append("B0 codec round trip not byte-exact")
    fr = t.frames()
    if not _finite(tol) or not 0 <= tol <= 15:
        F.append("B4 tolerance must be in 0..15")
    if type(pair) is not bool:
        F.append("B4 pair must be boolean")
    if min(fr) < 1 or max(fr) > bwry.MAX_FRAMES:
        F.append(f"B1 block length outside 1..{bwry.MAX_FRAMES} frames")
    if len(set(fr)) != 1:
        F.append(f"B1 blocks differ in length {fr}")
    for k, b in enumerate(t.blocks):
        if not b.terminated():
            F.append(f"B2 block {k}: spare rows but no M = 0 terminator row (BUSY may never release)")
    if F:
        return {"pass": False, "fail": F, "warn": W, "info": I}
    _header_checks(t.header, envelope, require_envelope, F, W)
    # register order: byte 2 = black, byte 3 = white. Stock sets list the two the other way round (format-bwry.md 3).
    mode1 = bwry.mode1_levels(t)
    if "W" in mode1 and not 0x22 <= t.header[3] <= 0x32:
        W.append("B5 byte 3 (Mode-1 white) is outside the 2.9in stock range 0x22-0x32 in format-bwry.md")
    if "K" in mode1 and t.header[2] != 0x78:
        W.append("B5 byte 2 (Mode-1 black) differs from the 2.9in stock value 0x78 in format-bwry.md")
    if t.header[6] not in (2, 8):
        W.append("B5 PLL differs from the 2.9in stock example in format-bwry.md")
    if pair:
        W.append("B4 pair only: require alternating codes per pixel and same table until stock resync")
    if any(lv != "0" for lv, _ in t.blocks[0].segments()):
        F.append("B3 LUTC drives VCOM (not covered by our gate)")
    a, b = bwry.dc(e, "A", rounded=False), bwry.dc(e, "B", rounded=False)
    I.append(f"B4 DC model A {[round(x, 1) for x in a]}, model B {[round(x, 1) for x in b]} (V x frames per code 0..3)")
    for name, d in (("A", a), ("B", b)):
        if pair:
            if abs(d[0] + d[1]) > tol + 1e-9:
                F.append(f"B4 pair balance |c0 + c1| = {abs(d[0] + d[1]):.4f} > {tol} (model {name})")
            for k in (2, 3):
                if abs(d[k]) > tol + 1e-9:
                    F.append(f"B4 code {k} |DC| {abs(d[k]):.4f} > {tol} (model {name})")
        else:
            for k, v in enumerate(d):
                if abs(v) > tol + 1e-9:
                    F.append(f"B4 code {k} |DC| {abs(v):.4f} > {tol} (model {name})")
    I.append(f"refresh {t.duration_frames()} frames")
    return {"pass": not F, "fail": F, "warn": W, "info": I}


def lint_sequence(lines) -> dict:
    F, W = [], []
    pending = refreshed = None
    seen = False
    for n, ln in enumerate(lines, 1):
        k = " ".join(ln.split("#")[0].upper().split())
        if not k:
            continue
        if k in ("POF 02 00", "02 00"):
            k = "POF"
        elif k == "POF" and not W:
            W.append("symbolic POF does not verify the required 02 00 bytes")
        if refreshed and k != "POF":
            F.append(f"S2 refresh at line {refreshed} must be followed immediately by POF")
        if pending and k != "REFRESH":
            F.append(f"S1 line {n} {k} between upload at line {pending} and refresh")
        if k == "UPLOAD":
            pending = n
        elif k == "REFRESH":
            seen = True
            pending, refreshed = None, n
        elif k == "POF":
            if not refreshed:
                F.append(f"S2 line {n} unexpected POF")
            refreshed = None
        elif k not in ("RST", "INIT", "TSC"):
            F.append(f"line {n} unknown step {k}")
    if not seen:
        F.append("no refresh in sequence")
    if pending:
        F.append(f"S1 upload at line {pending} missing refresh")
    if refreshed:
        F.append(f"S2 refresh at line {refreshed} is not followed by POF")
    return {"pass": not F, "fail": F, "warn": W, "info": []}


def main(argv=None):
    ap = argparse.ArgumentParser(description="lint a register LUT (800 B S6 or 535 B JD-BWRY)")
    ap.add_argument("table", nargs="?")
    ap.add_argument("--seq")
    ap.add_argument("--panel", choices=sorted(timing.PROFILES))
    ap.add_argument("--pwr")
    ap.add_argument("--pll")
    ap.add_argument("--cdi")
    ap.add_argument("--codes")
    ap.add_argument("--busy-timeout", type=float)
    ap.add_argument("--vsh", type=float)
    ap.add_argument("--vsl", type=float)
    ap.add_argument("--stock", help="800 B stock set the table was built from, the limit at measured rails")
    ap.add_argument("--forbid")
    ap.add_argument("--allow-vcom-swing", action="store_true")
    ap.add_argument("--pair", action="store_true", help="BWRY differential partial: pair balance of codes 0+1")
    ap.add_argument("--envelope", help='BWRY stock JSON per field, [min,max] or {"allowed":[2,8]}')
    ap.add_argument("--require-envelope", action="store_true", help="require checks for all seven BWRY fields")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    s6_opts = any(x is not None for x in (a.pwr, a.pll, a.cdi, a.codes, a.busy_timeout,
                                          a.vsh, a.vsl, a.stock, a.forbid)) or a.allow_vcom_swing
    bwry_opts = a.pair or a.envelope is not None or a.require_envelope
    try:
        if a.seq is not None:
            if a.table or s6_opts or bwry_opts or a.panel:
                ap.error("--seq cannot be combined with table checks")
            r = lint_sequence(Path(a.seq).read_text().splitlines())
        elif a.table:
            e = Path(a.table).read_bytes()
            if len(e) == 800:
                if bwry_opts:
                    ap.error("BWRY checks cannot be used with S6")
                if (a.vsh is None) != (a.vsl is None):
                    ap.error("provide both --vsh and --vsl")
                if a.stock and a.vsh is None:
                    ap.error("--stock needs --vsh and --vsl")
                codes = [int(x) for x in a.codes.split(",")] if a.codes is not None else None
                meas = (a.vsh, a.vsl) if a.vsh is not None else None
                forbid = tuple(int(x, 16) for x in a.forbid.split(",")) if a.forbid is not None else ()
                pll = int(a.pll, 16) if a.pll is not None else 2
                cdi = int(a.cdi, 16) if a.cdi is not None else None
                r = lint_s6(e, a.panel or "7.3", a.pwr, pll, cdi, codes, a.busy_timeout, meas,
                            forbid, a.allow_vcom_swing, stock=Path(a.stock).read_bytes() if a.stock else None)
            elif len(e) == 535:
                if s6_opts or (a.panel and timing.PROFILES[a.panel].family != "bwry"):
                    ap.error("S6 checks cannot be used with BWRY")
                env = None
                if a.envelope is not None:
                    env = json.loads(Path(a.envelope).read_text())
                    if not isinstance(env, dict):
                        ap.error("expected a JSON object for --envelope")
                r = lint_bwry(e, a.pair, env, require_envelope=a.require_envelope)
            else:
                ap.error(f"unknown table size {len(e)}")
        else:
            ap.error("TABLE or --seq")
    except (OSError, ValueError) as exc:
        ap.error(str(exc))
    if a.json:
        print(json.dumps(r, indent=1))
    else:
        print("PASS" if r["pass"] else "FAIL")
        for tag in ("fail", "warn", "info"):
            for x in r[tag]:
                print(f"  {tag:4s} {x}")
    return 0 if r["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
