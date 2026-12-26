# SPDX-FileCopyrightText: 2026 Jonas Niesner
# SPDX-License-Identifier: MIT
# Based on E-paper LUT research by Jonas Niesner (https://github.com/jonasniesner/epaper-lut-research), CC BY-SA 4.0 tables / MIT code
"""Recompute aggregates from the November OpenDisplay experiment archive, read-only."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import mean, median

from . import planner


def lines(path):
    with path.open() as f:
        return [json.loads(line) for line in f if line.strip()]


def score(priors):
    return "".join(sorted(p for p, r in priors.items() if not r.get("hold")
                          and max(r["h0_med"], r["h120_med"]) <= 1.5
                          and max(r["h0_worst"], r["h120_worst"]) <= 3))


def analyse(root, source=None):
    night = root / "followups/s73/night"
    tracks = {}
    mismatched = []
    for study in ("n1", "g3", "g4", "g5"):
        for target, group in json.loads((night / (study + "_summary.json")).read_text()).items():
            if not isinstance(group, dict):
                continue
            for name, row in group.get("steps", {}).items():
                passed = score(row["by_prior"]).replace(target[0], "")
                if row.get("band_mismatch"):
                    mismatched.append(name)
                    continue
                if name in tracks:
                    passed = "".join(sorted(set(passed).intersection(tracks[name])))
                tracks[name] = passed
    for group in planner.TRACKS.values():
        for name, _, priors in group:
            if set(priors) != set(tracks[name]):
                raise ValueError("review changed prior coverage for " + name)
    n2 = lines(night / "n2/log.jsonl")
    summary = json.loads((night / "n2_summary.json").read_text())
    arms = {}
    for arm in ("DP", "DH", "EP", "EH"):
        rows = [r for r in n2 if r.get("arm") == arm and r["kind"] == "custom"]
        arms[arm] = dict(n=len(rows), builds=len({r["sha1"] for r in rows}),
                         busy_mean_ms=round(mean(r["busy_ms"] for r in rows), 2),
                         wall_mean_s=summary[arm]["wall_mean_s"], changed_med=summary[arm]["changed_med"],
                         missing_custom_tsc=sum(r["tsc_C"] is None for r in rows))
    runs = {}
    for seq, plan in [("demo", root/"demo_video/s73/plan.json"), ("D", night/"n2_plan.json"),
                      ("E", night/"n2_plan.json")]:
        rows = json.loads(plan.read_text())["updates"]
        trace = dict(panel="7.3", unit="A", build="review-v1", band=6,
                     stock_sha256=hashlib.sha256(source[:799]).hexdigest() if source else "simulation-only",
                     updates=[{"transitions": {} if r.get("skip") else r["transitions"]}
                              for r in rows if r.get("seq", "demo") == seq])
        runs[seq] = {p: planner.replay(trace, p, source=source)[0]["summary"] for p in planner.POLICIES}
    s709 = root / "followups/s709"
    g7 = [r for r in lines(s709/"run_night/log.jsonl") if r.get("arm") == "G7x" and r.get("table")]
    results = dict(n=len(g7), median_drf_ms=median(r["r"]["drf_ms"] for r in g7),
                   post_above_30=sum(r["tsc_post"]["m"] > 30 for r in g7))
    for method in ("rel", "anch"):
        raw = json.loads((s709 / ("overnight/g4e_" + method + ".json")).read_text())
        rows = [r for r in raw["G7x"]["per_refresh"] if not r["stock"]]
        if {r["id"] for r in rows} != {r["id"] for r in g7} or len(rows) != len(g7):
            raise ValueError("missing or duplicate scores")
        results[method] = dict(median=median(r["median"] for r in rows), worst=max(r["worst"] for r in rows),
                               passing=sum(r["median"] <= 1.5 and r["worst"] <= 3 for r in rows))
    odf = root / "followups/bwry29/odf"
    windows = lines(odf/"log_arms.jsonl")
    captures = json.loads((odf/"analysis_arms.json").read_text())
    bw = {}
    for arm in ("END100_P1", "END100_B4_N0"):
        rows = [r for r in windows if r.get("arm") == arm and r["step"] == "window"]
        bw[arm] = dict(n=len(rows), median_ms=median(r["drf_ms"] for r in rows),
                       link_and_connect_s=median(r["link_s"] + r["connect_s"] for r in rows),
                       vs_stock=captures[arm]["vs_stock"], outside_20=captures[arm]["outside"]["20"]["K_dL"])
    return dict(n1_excluded=mismatched, n1_passing_priors=tracks, measured_n2=arms,
                simulated=runs, g7x=results, bwry=bw)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="oneway_20261124 directory")
    parser.add_argument("--source", type=Path, help="archived 7.3 set 6 for in-memory checks")
    args = parser.parse_args()
    print(json.dumps(analyse(args.archive, args.source.read_bytes() if args.source else None), indent=2))
