# SPDX-FileCopyrightText: 2026 Jonas Niesner
# SPDX-License-Identifier: MIT
# Based on E-paper LUT research by Jonas Niesner (https://github.com/jonasniesner/epaper-lut-research), MIT code.
"""Recipe builder: apply our documented edits to YOUR OWN read-back of your panel's stock waveform set.

We do not publish stock waveform images or tables derived from them. Read the set your panel uses at its current
temperature band yourself (docs/reproduce.md, section 3), save it as an 800 B file, and run a recipe on it.
Outputs are not byte-identical to our lab tables (our builders differed in row packing and balance details);
frame counts and drive structure follow the same edits. Always lint the output (python -m epdlut.lint) and
compare with the expected numbers in recipes/*.json.

    python -m epdlut.recipe replica  SET.bin OUT.bin --pwr-prefix "3F 00"
    python -m epdlut.recipe fast73   SET.bin OUT.bin --row0-drop 5          (F1d; 4 = F1e)
    python -m epdlut.recipe flash73  SET.bin OUT.bin [--shake 2] [--keep-w-gap]   (S3 = defaults, L1b = --shake 2 --keep-w-gap)
    python -m epdlut.recipe track73  SET.bin OUT.bin --colour B --scale 0.5     (N1/N2 track library entry)
    python -m epdlut.recipe track73  SET.bin OUT.bin --colour G --scale 0.75 --green GQ_0750
    python -m epdlut.recipe fast709  SET4.bin OUT.bin --variant G13             (or F3c)
    python -m epdlut.recipe mix709   SET4.bin SET5.bin OUT.bin                  (G7_N8_mixB)
Add --live-set PATH to compare with a fresh 800-byte read-back. The offline tool cannot check temperature.
Add --vsh V --vsl V for your measured strong rail pair. Otherwise we check against our lab reference.
The charge limit is 1 S-frame at nominal +-15 V. At measured rails it is the worst slot of your stock set, if that is higher.
A failed gate leaves any previous output untouched. Always check the exit code.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import math
import os
from pathlib import Path
import sys
import tempfile

from . import charge, lint, s6
from .s6 import Phase, Row, pack, pad_rows, rows_frames

# ------------------------------------------------------------------ helpers


def read_set(path: str, index: int | None = None) -> bytes:
    """800 B set image. index: for a multi-set store laid out as consecutive 800 B images that overlap by one
    byte (what we saw on the 7.09in 0x93 read), take bytes [799*index : 799*index + 800]."""
    d = Path(path).read_bytes()
    if index is not None:
        if index < 0:
            raise ValueError("negative set index")
        d = d[799 * index:799 * index + 800]
    if len(d) != 800:
        raise SystemExit(f"{path}: need 800 bytes, got {len(d)}")
    if d[0] != 0xFF or bytes(8) in d:
        raise ValueError(f"{path}: invalid S6 header or zero-byte run")
    frames = s6.decode_table(d).block_frames()
    if max(frames.values()) > lint.MAX_FRAMES or any(not frames[k] for k in (0, 1, 2, 3, 5, 6)):
        raise ValueError(f"{path}: invalid stock block lengths")
    return d


def pwr_from_header(e: bytes, prefix: str) -> str:
    """custom mode takes the weak rails from PWR; a replica needs PWR data bytes 2..5 = the set's header codes."""
    codes = s6.decode_table(e).header_rail_codes()
    return prefix.strip() + " " + " ".join(f"{c:02X}" for c in codes)


def volts(pwr: str) -> dict:
    return charge.level_volts(charge.weak_codes_from(b"", pwr, "custom"))


def q_rows(rows: list, V: dict) -> float:
    return sum(V[s6.norm_level(lv)] * n for r in rows for lv, n in r.segments()) / V["S"]


def lead_in(q: float, V: dict, style: str = "strong") -> list:
    """rows that cancel charge q (S-frames): strong = S or K frames, weak = W or WK frames."""
    if abs(q) <= 0.5:
        return []
    if style == "strong":
        lv, w = ("K", 1.0) if q > 0 else ("S", 1.0)
    else:
        lv = "WK" if q > 0 else "W"
        w = abs(V[lv] / V["S"])
    return pack([(lv, int(abs(q) / w))])          # truncated, as in our lab builds (residual |q| < 1)


def is_level0(r: Row) -> bool:
    return all(s6.norm_level(p.level) in ("",) for p in r.phases if p.tp)


def strip_leading_level0(rows: list) -> list:
    rows = list(rows)
    while rows and is_level0(rows[0]):
        rows = rows[1:]
    return rows


def strip_trailing_level0(rows: list) -> list:
    rows = list(rows)
    while rows and is_level0(rows[-1]):
        rows = rows[:-1]
    return rows


def stretch(rows: list, f: float) -> list:
    """scale every phase time (repeat structure kept)."""
    out = copy.deepcopy(rows)
    for r in out:
        for p in r.phases:
            if p.tp:
                p.tp = max(1, round(p.tp * f))
    return out


def shake_prefix(n: int, a: int = 10) -> list:
    return pack([("S", a), ("K", a)] * n) if n else []


HOME = [("K", 16), ("", 6), ("S", 16)]          # our 'home' track (P1), balanced, used for the border slot


def assemble(base: bytes, tracks: dict, lutc=None, right_align: bool = True) -> bytes:
    """tracks {slot: rows}; other slots empty. right_align: pad level 0 BEFORE every track so all end on the last
    frame. lutc None = one level-0 timeline of the table length (fixed PLL); else a [(frames, rate)] schedule."""
    t = s6.decode_table(base)
    L = max(rows_frames(r) for r in tracks.values())
    for k in range(8):
        s6.set_block(t, k, [])
    for k, rows in tracks.items():
        n = rows_frames(rows)
        s6.set_block(t, k, (pad_rows(L - n) if right_align else []) + rows)
    if lutc is None:
        s6.set_block(t, "LUTC", pad_rows(L))
    else:
        s6.set_block(t, "LUTC", s6.lutc_schedule_rows(lutc))
    return s6.finalize(t, last_byte=base[799])


def report(name: str, e: bytes, pwr: str, panel: str, pll: int, codes=None, measured=None, stock=None):
    r = lint.lint_s6(e, panel, pwr, pll, codes=codes, measured=measured, stock=stock)
    t = s6.decode_table(e)
    print(f"{name}: {t.refresh_frames()} frames; PWR {pwr}; PLL {pll:02X}; lint {'PASS' if r['pass'] else 'FAIL'}")
    for x in r["fail"] + r["warn"] + r["info"]:
        print("   ", x)
    return r


# ------------------------------------------------------------------ recipes


def check_73_structure(t: s6.Table, row0_drop: int):
    """the 7.3in sets we read: row 0 = pre-pulse (group A) + balanced S/K pairs repeated R_B times (group B);
    row 1 = a short S/K pair repeated R_A times. Refuse other structures."""
    if not 0 <= row0_drop <= 255:
        raise ValueError("invalid row-0 drop")
    for k in [0, 1, 2, 3, 5, 6]:
        r0, r1 = t.slots[k].rows[0], t.slots[k].rows[1]
        b_lv = {s6.norm_level(p.level) for p in r0.phases[3:] if p.tp}
        a1_lv = {s6.norm_level(p.level) for p in r1.phases[:3] if p.tp}
        if not (r0.M and r1.M and b_lv == {"S", "K"} and r0.RB >= row0_drop
                and a1_lv == {"S", "K"} and r1.RA > 1):
            raise SystemExit(f"slot {k}: row structure differs from the sets we edited (see docs/format-s6.md 5); "
                             f"refusing to guess")


def fast73(e: bytes, row0_drop: int = 5) -> bytes:
    """F1d (row0_drop 5) / F1e (4): remove the row-1 shake and `row0_drop` of the row-0 S/K pairs, in every block
    (LUTC included, so the LUTC still covers every slot)."""
    t = s6.decode_table(e)
    check_73_structure(t, row0_drop)
    for k in ["LUTC"] + list(range(8)):
        rows = copy.deepcopy(t.block(k).rows)
        if rows[1].M and rows[1].frames():
            rows[1].RA = 0
        rows[0].RB = max(0, rows[0].RB - row0_drop)
        s6.set_block(t, k, rows)
    out = s6.finalize(t, last_byte=e[799])
    d = s6.decode_table(out)
    if d.lutc.frames() < max(d.slots[k].frames() for k in range(8)):
        raise SystemExit("LUTC shorter than a slot after the trim: unexpected structure")
    return out


def tail(t: s6.Table, k: int, n: int, V: dict, style: str = "strong") -> list:
    """last n forming rows of slot k (rows after row 0, trailing level-0 rows dropped) + a balancing lead-in."""
    forming = strip_trailing_level0(s6.live_rows(t.slots[k].rows[1:]))
    rows = forming[-n:]
    return lead_in(q_rows(rows, V), V, style) + rows


def flash73(e: bytes, shake: int = 0, keep_w_gap: bool = False, w_gap_min: int = 100) -> tuple[bytes, dict]:
    """S3_N0_wgap0 (defaults) / L1b (shake 2, keep_w_gap). From the F1e trim of YOUR set:
    K/Y/R tails = last 3 forming rows, B tail = last 2, each balanced with a strong lead-in; W = the whole F1e W
    slot (slot 1) with its long level-0 dwell row removed (S3) or kept (L1b); optional S10/K10 x shake prefix on
    every changed track; tracks right-aligned. Slot map: K 0, Y 2, R 3, B 5, W 6; border slot 1 = HOME track;
    code 4 empty = hold for unchanged pixels."""
    f1e = fast73(e, 4)
    t = s6.decode_table(f1e)
    pwr = pwr_from_header(e, "3F 00")
    V = volts(pwr)
    tracks = {0: tail(t, 0, 3, V), 2: tail(t, 2, 3, V), 3: tail(t, 3, 3, V), 5: tail(t, 5, 2, V)}
    w = s6.live_rows(t.slots[1].rows)
    if not keep_w_gap:
        w = [r for r in w if not (is_level0(r) and r.frames() >= w_gap_min)]
    tracks[6] = w
    for k in list(tracks):
        tracks[k] = shake_prefix(shake) + tracks[k]
    tracks[1] = pack(HOME)
    return assemble(e, tracks), {"pwr": pwr, "codes": [0, 1, 2, 3, 4, 5, 6]}


def gapless_scaled(rows: list, f: float, V: dict, preserve_dwell: bool = False, matched: bool = False) -> list:
    """N1/N2 scaling. Preserve green dwell, remove long single idle phases elsewhere.
    The matched green variants scale drive repeat counts only. Other variants also scale long
    individual drives. Correct residual imbalance by adjusting one single drive phase."""
    if not 0 < f <= 1:
        raise ValueError("track scale must be in (0, 1]")
    out = copy.deepcopy(rows)
    for r in out:
        if r.M != 1 or not r.frames():
            continue
        for ph, rk in ((r.phases[:3], "RA"), (r.phases[3:], "RB")):
            rep = getattr(r, rk)
            if rep == 1:
                for p in ph:
                    if not preserve_dwell and s6.norm_level(p.level) == "" and p.tp >= 15:
                        p.tp = 0
                    elif not matched and f < 1 and s6.norm_level(p.level) != "" and p.tp >= 20:
                        p.tp = max(1, round(p.tp * f))
            elif f < 1 and rep >= 3:
                if matched and not any(s6.norm_level(p.level) for p in ph):
                    continue
                if preserve_dwell and not matched and any(p.tp and not s6.norm_level(p.level) for p in ph):
                    continue
                setattr(r, rk, max(1, round(rep * f)))
    if (f < 1 or matched) and abs(q_rows(out, V)) > 0.5:
        best = (abs(q_rows(out, V)), None, None)
        for r in out:
            if r.M != 1:
                continue
            for ph, rk in ((r.phases[:3], "RA"), (r.phases[3:], "RB")):
                if getattr(r, rk) != 1:
                    continue
                for i, p in enumerate(ph):
                    if not s6.norm_level(p.level) or not p.tp:
                        continue
                    base, top = p.tp, (127 if matched or i == 2 else 255)
                    for d in range(-min(base - 1, 80), 81):
                        if base + d > top:
                            continue
                        p.tp = base + d
                        q2 = abs(q_rows(out, V))
                        if q2 < best[0] - 1e-9:
                            best = (q2, p, base + d)
                    p.tp = base
        if best[1] is not None:
            best[1].tp = best[2]
    return [r for r in out if r.frames()]


GREEN_VARIANTS = {"GQ_0750": (0.75, 15), "GD_1000": (1.0, 30)}


def matched_green(rows: list, f: float, V: dict, green: str) -> list:
    """R-0241. Scale drive repetitions only, then shorten the two idle phases together."""
    if green not in GREEN_VARIANTS or f != GREEN_VARIANTS[green][0]:
        raise ValueError("GQ_0750 requires scale 0.75, GD_1000 requires scale 1")
    out = gapless_scaled(rows, f, V, preserve_dwell=True, matched=True)
    dwell = [r for r in out[1:-1] if is_level0(r) and r.M == r.RA == 1
             and [p.tp for p in r.phases[:2]] == [60, 60]]
    if len(dwell) != 1:
        raise ValueError("expected one internal set-6 green dwell")
    for p in dwell[0].phases[:2]:
        p.tp = GREEN_VARIANTS[green][1]
    return out


def track73(e: bytes, colour: str, f: float, rail: float = 14.98, *, green: str | None = None) -> tuple[bytes, dict]:
    """Scale one S3 colour or F1e green. Keep green dwell unless a named variant shortens it.
    Right-align in the N2 slot (K0 Y2 R3 B5 W6 G7), border slot 1 = HOME, code 4 hold.
    Balance uses our 7.3in strong rail measurement by default."""
    pwr = pwr_from_header(e, "3F 00")
    V = charge.level_volts(charge.weak_codes_from(b"", pwr, "custom"), rail, -rail)
    slot = {"K": 0, "Y": 2, "R": 3, "B": 5, "W": 6, "G": 7}
    if colour not in slot:
        raise ValueError("unknown track colour")
    tb, k = (fast73(e, 4), 6) if colour == "G" else (flash73(e)[0], slot[colour])
    rows = strip_leading_level0(s6.live_rows(s6.decode_table(tb).slots[k].rows))
    if green is not None:
        if colour != "G":
            raise ValueError("matched green variants require colour G")
        rows = matched_green(rows, f, V, green)
    else:
        if colour == "G":
            rows = strip_trailing_level0(rows)
        rows = gapless_scaled(rows, f, V, preserve_dwell=colour == "G")
    return assemble(e, {slot[colour]: rows, 1: pack(HOME)}), {"pwr": pwr, "codes": [slot[colour], 1, 4]}


def fold_balance(row0: Row, rest: list, V: dict) -> list:
    """keep the opening row and fold the balance pulse into its first phase (lengthen a same-level lead, shorten
    an opposite one) or add a lead-in row."""
    r = copy.deepcopy(row0)
    q = q_rows([r], V) + q_rows(rest, V)
    if abs(q) <= 0.5:
        return [r]
    lv, n = ("K", round(q)) if q > 0 else ("S", round(-q))
    p0 = r.phases[0]
    if r.M == 1 and r.RA == 1:
        l0 = s6.norm_level(p0.level)
        if l0 == lv and p0.tp + n <= 255:
            p0.tp += n
            return [r]
        if l0 in ("S", "K") and l0 != lv and p0.tp > n:
            p0.tp -= n
            return [r]
    return pack([(lv, n)]) + [r]


def check_709_structure(t: s6.Table):
    """The dual-chip edits require two shake rows and live forming rows."""
    for k in (0, 1, 2, 3, 5, 6):
        rows = t.slots[k].rows
        if not rows[0].frames() or not any(r.frames() and not is_level0(r) for r in rows[5:]):
            raise ValueError(f"slot {k}: missing 7.09 opening or forming track")
        for r in rows[1:3]:
            active = {s6.norm_level(lv) for lv, n in r.segments() if n} - {""}
            if active != {"S", "K"}:
                raise ValueError(f"slot {k}: unexpected 7.09 shake rows")


def fast709(e: bytes, variant: str = "G13") -> tuple[bytes, dict]:
    """7.09in fast full from YOUR set-4 image. F3c: drop stock rows 1-2 (shake); G13: drop rows 1-3.
    Opening (row 0) rebalanced in place, openings padded to one length, LUTC rate schedule at PLL 08:
    F3c: opening at rate code 7, rest code 2. G13: opening code 7, first 50 % of the colour rows code 3, rest 2."""
    if variant not in ("F3c", "G13"):
        raise ValueError("unknown 7.09 variant")
    pwr = pwr_from_header(e, "0F 00")
    V = volts(pwr)
    t = s6.decode_table(e)
    check_709_structure(t)
    colour_from = 3 if variant == "F3c" else 4
    slots = {}
    for k in [0, 1, 2, 3, 5, 6]:
        rows = copy.deepcopy(t.slots[k].rows)
        rest = s6.live_rows(rows[colour_from:])
        slots[k] = (fold_balance(rows[0], rest, V), rest)
    olen = max(rows_frames(o) for o, _ in slots.values())
    tracks = {k: pad_rows(olen - rows_frames(o)) + o + rest for k, (o, rest) in slots.items()}
    L = max(rows_frames(r) for r in tracks.values())
    if variant == "F3c":
        sched = [(olen, 7), (L - olen, 2)]
    else:
        a = round((L - olen) * 0.5)
        sched = [(olen, 7), (a, 3), (L - olen - a, 2)]
    return assemble(e, tracks, lutc=sched, right_align=True), {"pwr": pwr, "pll": 0x08, "codes": [0, 1, 2, 3, 5, 6]}


def two_level_prefix(qn: float, qm: float, Vn: dict, Vm: dict, max_frames: int = 400) -> list:
    """(level, frames) pairs that cancel the charge at nominal (qn) AND measured (qm) rails together (our 7.09in
    'both-rail' gate). Searches level pairs, solves the 2 x 2 system, then nudges the integer counts."""
    import itertools
    best = None
    lv_all = ("S", "K", "SK", "W", "WK", "SW")
    wn = {lv: Vn[lv] / Vn["S"] for lv in lv_all}
    wm = {lv: Vm[lv] / Vm["S"] for lv in lv_all}
    for l1, l2 in itertools.combinations(lv_all, 2):
        det = wn[l1] * wm[l2] - wn[l2] * wm[l1]
        if abs(det) < 1e-4:
            continue
        a0 = (-qn * wm[l2] + qm * wn[l2]) / det
        b0 = (-qm * wn[l1] + qn * wm[l1]) / det
        if a0 < -3 or b0 < -3 or a0 + b0 > max_frames:
            continue
        for da in range(-3, 4):
            for db in range(-3, 4):
                x, y = int(round(a0)) + da, int(round(b0)) + db
                if x < 0 or y < 0:
                    continue
                rn, rm = qn + wn[l1] * x + wn[l2] * y, qm + wm[l1] * x + wm[l2] * y
                res = max(abs(rn), abs(rm))
                sc = (0, x + y, res) if res <= 0.9 else (1, res, x + y)     # inside the gate: shortest wins
                if best is None or sc < best[0]:
                    best = (sc, [(lv, n) for lv, n in ((l1, x), (l2, y)) if n])
    for lv in ("W", "SW", "WK", "SK"):                 # strong + weak pair, scanned (shorter solutions)
        for y in range(1, 241):
            for sl in ("S", "K"):
                x0 = -(qn + wn[lv] * y) / wn[sl]
                for x in (int(x0) - 1, int(x0), int(x0) + 1, int(x0) + 2):
                    if x < 0:
                        continue
                    rn, rm = qn + wn[sl] * x + wn[lv] * y, qm + wm[sl] * x + wm[lv] * y
                    res = max(abs(rn), abs(rm))
                    sc = (0, x + y, res) if res <= 0.9 else (1, res, x + y)
                    if best is None or sc < best[0]:
                        best = (sc, [(a_, n) for a_, n in ((sl, x), (lv, y)) if n])
    return best[1] if best else []


def prefix_row(pre: list, padn: int) -> list:
    """one row: group A = the (up to 2) balancing phases, group B = level-0 padding (B1/B2 up to 255, B3 127)."""
    if not pre and not padn:
        return []
    if any(n > 255 for _, n in pre) or padn > 637:
        return pack(pre + [("", padn)])
    a = [Phase(lv, n) for lv, n in pre] + [Phase("", 0)] * (3 - len(pre))
    b, left = [], padn
    for cap in (255, 255, 127):
        x = min(cap, left)
        b.append(Phase("", x))
        left -= x
    return [Row(1, 1 if pre else 0, 1 if padn else 0, a + b)]


MEAS_709 = (14.82, -14.69)            # strong rails we measured on the 7.09in


def mix709(e4: bytes, e5: bytes, shake: int = 8, a: int = 16, b_stretch: float = 20.08 / 13.45) -> tuple[bytes, dict]:
    """G7_N8_mixB from YOUR set-4 and set-5 images: per changed code, `shake` x (S16 K16) toggles, then the stock
    forming rows 5-7 of that code: W from set 4, K and Y from set 5, B from set 5 with every phase time-stretched
    x1.493 (PLL 08 pulse widths at PLL 04). Each track gets a two-level balancing prefix at the very start (both-rail
    gate), then level-0 padding, then the track, so all tracks end on the last frame.
    Set-5 rails, PLL 04. Codes 4/7 are the hardwired holds on this chip; R and G are not covered."""
    pwr = pwr_from_header(e5, "0F 00")
    wc = charge.weak_codes_from(b"", pwr, "custom")
    Vn, Vm = charge.level_volts(wc), charge.level_volts(wc, *MEAS_709)
    t4, t5 = s6.decode_table(e4), s6.decode_table(e5)

    check_709_structure(t4)
    check_709_structure(t5)

    def form(t, k):
        return [r for i, r in enumerate(copy.deepcopy(t.slots[k].rows)) if i in (5, 6, 7) and r.M and r.frames()]
    src = {0: form(t5, 0), 1: form(t4, 1), 2: form(t5, 2), 5: stretch(form(t5, 5), b_stretch)}
    body = {k: shake_prefix(shake, a) + rows for k, rows in src.items()}
    pre = {k: two_level_prefix(q_rows(b, Vn), q_rows(b, Vm), Vn, Vm) for k, b in body.items()}
    L = max(sum(n for _, n in pre[k]) + rows_frames(b) for k, b in body.items())
    tracks = {}
    for k, b in body.items():
        padn = L - rows_frames(b) - sum(n for _, n in pre[k])
        tracks[k] = prefix_row(pre[k], padn) + b
    return assemble(e5, tracks, right_align=False), {"pwr": pwr, "pll": 0x04, "codes": [0, 1, 2, 5],
                                                     "measured": MEAS_709}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("replica"); p.add_argument("set"); p.add_argument("out"); p.add_argument("--pwr-prefix")
    p.add_argument("--panel", choices=("7.3", "7.09"), default="7.3")
    p = sub.add_parser("fast73"); p.add_argument("set"); p.add_argument("out"); p.add_argument("--row0-drop", type=int, default=5)
    p = sub.add_parser("flash73"); p.add_argument("set"); p.add_argument("out"); p.add_argument("--shake", type=int, default=0)
    p.add_argument("--keep-w-gap", action="store_true")
    p = sub.add_parser("track73"); p.add_argument("set"); p.add_argument("out"); p.add_argument("--colour", required=True, type=str.upper, choices=list("KWYRBG"))
    p.add_argument("--scale", type=float, default=1.0)
    p.add_argument("--green", choices=sorted(GREEN_VARIANTS))
    p = sub.add_parser("fast709"); p.add_argument("set"); p.add_argument("out"); p.add_argument("--variant", default="G13", choices=("G13", "F3c"))
    p = sub.add_parser("mix709"); p.add_argument("set4"); p.add_argument("set5"); p.add_argument("out")
    for s in sub.choices.values():
        s.add_argument("--index", type=int, help="set index inside a multi-set read (799 B stride)")
        s.add_argument("--live-set", help="compare against a fresh 800-byte read-back (ignores byte 799)")
        s.add_argument("--vsh", type=float, help="measured positive strong rail in V")
        s.add_argument("--vsl", type=float, help="measured negative strong rail in V")
    a = ap.parse_args(argv)
    try:
        return build_checked(a)
    except (OSError, ValueError, OverflowError) as exc:
        ap.error(str(exc))


def build_checked(a):
    panel = a.panel if a.cmd == "replica" else ("7.09" if a.cmd.endswith("709") else "7.3")
    paths = [a.set4, a.set5] if a.cmd == "mix709" else [a.set]
    if Path(a.out).resolve() in {Path(p).resolve() for p in paths + [a.live_set] if p}:
        raise ValueError("output must differ from the stock input")
    sources = [read_set(path, a.index) for path in paths]
    if a.live_set:
        live = read_set(a.live_set)
        if not any(live[:799] == src[:799] for src in sources):
            raise ValueError("stock source does not match the live band")
        for src in sources:
            frames = s6.decode_table(src).block_frames()
            if panel == "7.09":
                for k in (4, 7):
                    if frames[k] == 0:
                        frames.pop(k)
            if len(set(frames.values())) != 1:
                raise ValueError("unequal stock block lengths, check read-back")
    else:
        print("Offline only. Live band unverified.", file=sys.stderr)
    for src in sources:
        print("Stock SHA256 (799 bytes)", hashlib.sha256(src[:799]).hexdigest())
    if a.vsh is not None or a.vsl is not None:
        if (a.vsh is None or a.vsl is None or not math.isfinite(a.vsh)
                or not math.isfinite(a.vsl) or not a.vsl < 0 < a.vsh):
            raise ValueError("supply both --vsh and --vsl with finite, correctly signed measurements")
    if a.cmd == "mix709":
        if sources[0][:799] == sources[1][:799]:
            raise ValueError("mix709 needs distinct cool and warm sets")
        print("Experimental mixed sets. Band compatibility unverified.", file=sys.stderr)
        e, meta = mix709(*sources)
    else:
        src = sources[0]
        if a.cmd == "replica":
            prefix = "3F 00" if panel == "7.3" else "0F 00"
            if a.pwr_prefix is not None and charge.parse_hex(a.pwr_prefix) != bytes.fromhex(prefix):
                raise ValueError("PWR prefix differs from selected panel profile")
            e, meta = src, {"pwr": pwr_from_header(src, prefix)}
        elif a.cmd == "fast73":
            e, meta = fast73(src, a.row0_drop), {"pwr": pwr_from_header(src, "3F 00")}
        elif a.cmd == "flash73":
            if not 0 <= a.shake <= 24:
                raise ValueError("shake count outside the eight-row capacity")
            e, meta = flash73(src, a.shake, a.keep_w_gap)
        elif a.cmd == "track73":
            e, meta = track73(src, a.colour, a.scale, green=a.green)
        else:
            e, meta = fast709(src, a.variant)
    pll = meta.get("pll", 0x02 if panel == "7.3" else 0x04)
    if a.vsh is None:
        measured = meta.get("measured", MEAS_709 if panel == "7.09" else (14.98, -14.98))
        print("Using lab reference rails (V)", measured)
    else:
        measured = (a.vsh, a.vsl)
        print("Using supplied measured rails (V)", measured)
    stock = min(sources, key=lambda s: charge.stock_worst(s, measured))   # mix709 has two, take the stricter one
    r = report(a.out, e, meta["pwr"], panel, pll, meta.get("codes"), measured, stock)
    if not r["pass"]:
        print("No output written. Any existing file is unchanged.", file=sys.stderr)
        return 1
    tmp = tempfile.NamedTemporaryFile(dir=Path(a.out).parent, delete=False)
    try:
        with tmp:
            tmp.write(e)
        os.replace(tmp.name, a.out)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
