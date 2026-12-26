# SPDX-FileCopyrightText: 2026 Jonas Niesner
# SPDX-License-Identifier: MIT
# Based on E-paper LUT research by Jonas Niesner (https://github.com/jonasniesner/epaper-lut-research), CC BY-SA 4.0 tables / MIT code
"""Offline BWRY differential history audit."""
import argparse
import json
from pathlib import Path

from . import bwry, lint


def audit(rows, root=Path(__file__).resolve().parents[2] / "luts"):
    manifest = json.loads((root / "manifest.json").read_text())["tables"]
    tables = {m["name"]: root / m["file"] for m in manifest if m.get("charge_mode") == "pair"}
    levels = {}
    pixels = None
    issues = []
    history = {}
    count = 0
    worst = 0
    for step, row in enumerate(rows, 1):
        frame = row["pixels"]
        if not isinstance(frame, str) or not frame or not set(frame) <= set("KWRY"):
            raise ValueError("invalid KWRY pixel frame")
        name = row["mode"]
        if name == "stock":
            pixels, history, count = frame, {}, 0
            continue
        if name not in tables or pixels is None or len(frame) != len(pixels) or row.get("lost"):
            issues.append([step, "unknown table or state, stock required"])
            pixels = None
            continue
        if name not in levels:
            data = tables[name].read_bytes()
            if not lint.lint_bwry(data, pair=True)["pass"]:
                raise ValueError("pair gate failed")
            levels[name] = [bwry.dc(data, model, rounded=False) for model in ("A", "B")]
        palette = "KY" if name.endswith("ky_p1") else "KW"
        changed = {i for i, (a, b) in enumerate(zip(pixels, frame)) if a != b}
        driven = row.get("driven", sorted(changed))
        if (not isinstance(driven, list) or any(type(i) is not int for i in driven)
                or set(driven) != changed or len(driven) != len(changed)):
            issues.append([step, "changed mask differs from driven pixels"])
            pixels = None
            continue
        if not changed:
            continue
        count += 1
        if count > 20:
            issues.append([step, "window budget exhausted"])
            pixels = None
            continue
        for i in changed:
            if pixels[i] not in palette or frame[i] not in palette:
                issues.append([step, f"pixel {i} outside pair palette"])
                break
            prev, n, totals = history.get(i, (name, 0, (0, 0)))
            if prev != name:
                issues.append([step, f"pixel {i} switched table before stock resync"])
                break
            totals = tuple(x + d[palette.index(frame[i])] for x, d in zip(totals, levels[name]))
            history[i] = (name, n+1, totals)
            if n % 2:
                worst = max(worst, *map(abs, totals))
                if worst > 15 + 1e-9:
                    issues.append([step, f"pixel {i} cumulative paired residual exceeds 15"])
                    break
        else:
            pixels = frame
            continue
        pixels = None
    if pixels is None and not issues:
        issues.append([0, "missing stock initial state"])
    return dict(issues=issues, open_pairs=sum(n % 2 for _, n, _ in history.values()),
                worst_closed_pair_residual=round(worst, 4))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    result = audit(json.loads(parser.parse_args().trace.read_text()))
    print(json.dumps(result, indent=2))
    raise SystemExit(int(bool(result["issues"])))
