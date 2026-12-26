# SPDX-FileCopyrightText: 2026 Jonas Niesner
# SPDX-License-Identifier: MIT
# Based on E-paper LUT research by Jonas Niesner (https://github.com/jonasniesner/epaper-lut-research), MIT code.
"""Frame-time model: refresh length from table bytes and the PLL (0x30) value.

S6 PLL bit 3 clear: fixed rate code = PLL & 7. Bit 3 set ("dynamic", stock value 08): the rate code of each frame
comes from the LUTC row that covers it (3 rate bits); frames past the LUTC end run at code 0.
For dynamic BWRY supply per-row LUTC rates or opt into the provisional S6 rate-bit mapping.
Frame durations are our measurements (BUSY timing and scope), ms per frame. See docs/format-s6.md section 6.

    python -m epdlut.timing TABLE.bin --panel 7.3 --pll 02
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field

from . import bwry, s6


@dataclass
class Profile:
    name: str
    family: str                                    # "s6" | "bwry"
    fixed_ms: dict = field(default_factory=dict)   # rate code (PLL & 7) -> ms, PLL bit 3 clear
    dyn_ms: dict = field(default_factory=dict)     # LUTC rate code -> ms, PLL bit 3 set
    overhead_ms: float = 0.0                       # constant per refresh
    hold_codes: tuple = ()                         # pixel codes the chip never drives
    cdi_default: int = 0x3F
    note: str = ""


PROFILES = {
    "7.3": Profile("7.3in S6 (SPD1657A class)", "s6",
                   fixed_ms={0: 36.82, 1: 31.45, 2: 23.46, 3: 20.18, 4: 15.55, 5: 13.45, 6: 11.88, 7: 10.12},
                   dyn_ms={0: 40.38, 1: 31.44, 2: 23.49, 3: 20.21, 4: 15.55, 5: 13.44, 6: 11.89, 7: 10.12},
                   overhead_ms=39.0, cdi_default=0x3F,
                   note="all 9 blocks count for the refresh length, used or not"),
    "7.09": Profile("7.09in dual-chip S6", "s6",
                    fixed_ms={1: 40.8, 2: 20.4, 3: 15.95, 4: 13.6, 5: 11.98, 6: 10.17, 7: 8.49},
                    dyn_ms={0: 81.1, 1: 40.55, 2: 20.35, 3: 15.68, 4: 13.58, 5: 12.0, 6: 10.2, 7: 8.53},
                    overhead_ms=0.0, hold_codes=(4, 7), cdi_default=0x37,
                    note="frame = DRF/40 at PLL 08, no fixed overhead; codes 4 and 7 are hardwired holds"),
    "2.9bwry": Profile("2.9in JD-BWRY", "bwry", fixed_ms={2: 19.97, 7: 8.38},
                       dyn_ms=dict(enumerate(bwry.DYN_MS)), overhead_ms=0.0,
                       note="PLL 08 stock = 20 ms (rate code 2 in the LUTC); windowed tables < 50 frames run +1 frame"),
    "4.2x4": Profile("4.2in JD-BWRY x4 variant", "bwry", fixed_ms={2: 19.80, 3: 15.22}),
}


def s6_frame_list(e: bytes, pll: int, prof: Profile) -> list:
    """ms of each frame up to the refresh end."""
    t = s6.decode_table(e)
    n = t.refresh_frames()
    if prof.family != "s6" or not 0 <= pll <= 15:
        raise ValueError("expected an S6 profile and PLL 00..0F")
    if n > 20000:
        raise ValueError("S6 frame limit exceeded")
    if not pll & 0x08:
        ms = prof.fixed_ms.get(pll & 7)
        return [ms] * n
    rates = []
    for _, rate, cnt in s6.lutc_timeline(e):
        rates += [rate] * cnt
    rates += [0] * max(0, n - len(rates))
    return [prof.dyn_ms.get(r) for r in rates[:n]]


def _bwry_ms(e, prof, pll, window, rates, assume_s6_rates):
    t = bwry.decode(e)
    n = t.duration_frames()
    if not 0 < n <= bwry.MAX_FRAMES or len(set(t.frames())) != 1:
        raise ValueError("expected equal positive BWRY block lengths within frame bounds")
    if any(not block.terminated() for block in t.blocks):
        raise ValueError("invalid BWRY block termination")
    if window and prof is not PROFILES["2.9bwry"]:
        return None
    extra = int(window and n < 50)
    if not pll & 8:
        ms = prof.fixed_ms.get(pll)
        return None if ms is None else (n + extra) * ms

    # BWRY uses an M=0 terminator. Do not count later bytes in the schedule.
    counts = []
    for row in t.blocks[0].rows:
        if not row.M:
            break
        counts.append(row.frames())
    if assume_s6_rates:
        rates = [row["rate"] for row in s6.lutc_rows_raw(e)[:len(counts)]]
    if rates is None:
        return None
    if len(rates) != len(counts) or any(type(r) is not int or not 0 <= r <= 7 for r in rates):
        raise ValueError(f"expected {len(counts)} LUTC rate codes, each 0..7")
    if not prof.dyn_ms or (extra and len(set(rates)) > 1):
        return None  # duration of a short window's extra frame is ambiguous
    return sum(count * prof.dyn_ms[r] for count, r in zip(counts, rates)) + extra * prof.dyn_ms[rates[-1]]


def refresh_s(e: bytes, panel: str, pll: int, *, window=False, rates=None, assume_s6_rates=False) -> float | None:
    """Estimated seconds or None if the panel, clock or extra window frame is uncharacterized."""
    prof = PROFILES[panel]
    if not 0 <= pll <= 15:
        raise ValueError("expected PLL 00..0F")
    if rates is not None and assume_s6_rates:
        raise ValueError("select only one dynamic rate source")
    if (rates is not None or assume_s6_rates) and (prof.family != "bwry" or not pll & 8):
        raise ValueError("row rates apply only to dynamic BWRY timing")
    if prof.family == "s6":
        if window:
            raise ValueError("window correction applies only to BWRY")
        fl = s6_frame_list(e, pll, prof)
        ms = None if not fl or None in fl else sum(fl)
    else:
        ms = _bwry_ms(e, prof, pll, window, rates, assume_s6_rates)
    return None if ms is None else round((ms + prof.overhead_ms) / 1000.0, 3)


def main(argv=None):
    ap = argparse.ArgumentParser(description="predict refresh time from table bytes")
    ap.add_argument("table")
    ap.add_argument("--panel", default="7.3", choices=sorted(PROFILES))
    ap.add_argument("--pll", default="02")
    ap.add_argument("--window", action="store_true", help="2.9in window under 50 frames adds one frame")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--rates", help="dynamic BWRY rate codes in LUTC row order, e.g. 2,3")
    group.add_argument("--assume-s6-rates", action="store_true", help="use provisional S6 rate bits for BWRY")
    a = ap.parse_args(argv)
    try:
        with open(a.table, "rb") as f:
            e = f.read()
        pll = int(a.pll, 16)
        rates = None if a.rates is None else [int(x) for x in a.rates.split(",")]
        s = refresh_s(e, a.panel, pll, window=a.window, rates=rates, assume_s6_rates=a.assume_s6_rates)
    except (OSError, ValueError) as err:
        ap.error(str(err))
    if s is None:
        print(f"{a.table}: timing unknown for {a.panel} PLL {pll:02X} and selected window/rate settings")
        if PROFILES[a.panel].family == "bwry" and pll & 8 and rates is None and not a.assume_s6_rates:
            print("Supply --rates or --assume-s6-rates for dynamic BWRY")
        return 1
    note = " [prov] assumed S6 rate bits" if a.assume_s6_rates else ""
    print(f"{a.table}: {s} s at PLL {pll:02X} ({PROFILES[a.panel].name}){note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
