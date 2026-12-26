# SPDX-FileCopyrightText: 2026 Jonas Niesner
# SPDX-License-Identifier: MIT
# Based on E-paper LUT research by Jonas Niesner (https://github.com/jonasniesner/epaper-lut-research), CC BY-SA 4.0 tables / MIT code
"""Offline 7.3-inch workload simulator. Never communicates with a device."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import statistics
import tempfile
import zlib
from collections import Counter, OrderedDict
from pathlib import Path

from . import lint, recipe, s6, timing

# R-0239 and R-0241, [1 ex] [cam]. Each row is a separately scored track.
# Track, measured BUSY ms, passing priors. Use replicated green variants.
TRACKS = {
    "K": [("N1K_1000", 10778, "WYRBG")],
    "W": [("N1W_0750", 8954, "BG"), ("N1W_1000", 11537, "KYBG")],
    "Y": [("N1Y_0375", 3477, "BG"), ("N1Y_0500", 5159, "KBG"), ("N1Y_0750", 6903, "KWRBG")],
    "R": [("N1R_0750", 10839, "KWB"), ("N1R_1000", 14614, "KWYBG")],
    "B": [("N1B_0250", 2493, "W"), ("N1B_0375", 3949, "KWYG"), ("N1B_0750", 7353, "WYRG")],
    "G": [("GQ_0750", 12030, "WYRB"), ("GD_1000", 15290, "KWYRB")],
}
# N1B_0125 took 996 ms but its logged prior and reference straddled a band edge.
SLOTS = dict(K=0, W=6, Y=2, R=3, B=5, G=7)
POLICIES = ("stock", "fast", "s3", "adaptive")
VERSION = "s73-set6-v1"


def transitions(before, after):
    return Counter(a + b for a, b in zip(before, after) if a != b)


def choose(changes, policy="adaptive"):
    """Return mode, predicted milliseconds, track names and reason."""
    if policy not in POLICIES:
        raise ValueError("unknown policy")
    priors = {}
    for pair, n in changes.items():
        if (len(pair) != 2 or any(c not in TRACKS for c in pair) or pair[0] == pair[1]
                or type(n) is not int or n <= 0):
            raise ValueError("expected directed colour changes with positive counts")
        priors.setdefault(pair[1], set()).add(pair[0])
    if not priors:
        return "skip", 0, (), ""
    if policy == "stock":
        return "stock", 22300, (), "baseline"
    if policy == "fast":
        return "F1e", 16700, (), ""
    if "RW" in changes:
        return "stock", 22300, (), "R to W missed"
    if policy == "s3":
        if "G" in priors:
            return "stock", 22300, (), "S3 has no green target"
        return "S3", 15170, (), ""
    tracks = []
    longest = 0
    for target, sources in sorted(priors.items()):
        for name, ms, passed in TRACKS[target]:
            if sources.issubset(passed):
                tracks.append(name)
                longest = max(longest, ms)
                break
        else:
            return "stock", 22300, (), f"no common {target} track from {''.join(sorted(sources))}"
    return "N2", longest, tuple(tracks), ""


def compile_table(source, mode, tracks, measured):
    """Build only in memory. An assembled combination still requires optical testing."""
    pwr = recipe.pwr_from_header(source, "3F 00")
    if mode == "S3":
        data, _ = recipe.flash73(source)
    elif mode == "F1e":
        data = recipe.fast73(source, 4)
    elif mode == "N2" and tracks:
        slots = {1: s6.pack(recipe.HOME)}
        for name in tracks:
            target = name[2] if name.startswith("N1") else "G"
            if name not in {t[0] for t in TRACKS[target]} or SLOTS[target] in slots:
                raise ValueError("unknown or duplicate track")
            options = {"green": name} if target == "G" else {}
            data, _ = recipe.track73(source, target, int(name[-4:]) / 1000, **options)
            slots[SLOTS[target]] = s6.live_rows(s6.decode_table(data).slots[SLOTS[target]])
        data = recipe.assemble(source, slots)
        table = s6.decode_table(data)
        if table.slots[4].frames() or any(table.slots[k].frames() != table.refresh_frames() for k in slots):
            raise ValueError("invalid alignment or hold")
    else:
        raise ValueError("unexpected build request")
    result = lint.lint_s6(data, "7.3", pwr, 2, measured=measured)
    if not result["pass"]:
        raise ValueError("gate failed " + ", ".join(result["fail"]))
    return data


class Cache:
    """Bounded compressed in-memory LRU. No stock-derived files are saved."""

    def __init__(self, capacity):
        if type(capacity) is not int or capacity < 0:
            raise ValueError("invalid cache size")
        self.capacity = capacity
        self.entries = OrderedDict()

    def get(self, key, build):
        if key in self.entries:
            self.entries.move_to_end(key)
            packed = self.entries[key]
            return zlib.decompress(packed) if packed else None, True, 0
        data = build() if build else None
        packed = zlib.compress(data, 9) if data else None
        if self.capacity:
            self.entries[key] = packed
            if len(self.entries) > self.capacity:
                self.entries.popitem(last=False)
        return data, False, len(packed) if packed else None


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def save_state(path, state):
    """Atomic replacement. A checksum catches damaged snapshots, not stale glass."""
    out = tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False)
    try:
        with out:
            json.dump({"state": state, "checksum": digest(state)}, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(out.name, path)
    finally:
        Path(out.name).unlink(missing_ok=True)


def load_state(path):
    try:
        record = json.loads(path.read_text())
        state = record["state"]
        if (record["checksum"] == digest(state) and type(state["count"]) is int
                and 0 <= state["count"] <= 10 and isinstance(state["frame"], str)
                and state["frame"] and set(state["frame"]) <= TRACKS.keys()
                and isinstance(state["key"], str) and isinstance(state["etag"], str)):
            return state
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def replay(trace, policy="adaptive", *, source=None, state=None, capacity=8, overhead_ms=0,
           miss_ms=0, measured=(14.98, -14.98)):
    """Replay full frames, or independent transition counts for trace-only estimates."""
    if any(not math.isfinite(x) or x < 0 for x in (overhead_ms, miss_ms)):
        raise ValueError("latency costs must be finite and non-negative")
    cache = Cache(capacity)
    events = []
    budget = trace.get("budget", 10)
    if type(budget) is not int or not 1 <= budget <= 10:
        raise ValueError("budget must be 1..10")
    histogram = "updates" in trace
    if histogram == ("frames" in trace):
        raise ValueError("supply either frames or updates")
    if not histogram and state and trace["frames"] and "prior_etag" not in trace["frames"][0]:
        state = None  # a resumed trace needs evidence of continuity
    if histogram and state:
        raise ValueError("aggregate traces cannot restore pixel state")
    source_hash = hashlib.sha256(source[:799]).hexdigest() if source else None
    if source is not None and len(source) != 800:
        raise ValueError("expected an 800-byte set")
    if source and (source[0] != 255 or bytes(8) in source or
                   set(s6.decode_table(source).block_frames().values()) != {949}):
        raise ValueError("expected uniform 949-frame 7.3 stock blocks")
    if source and recipe.pwr_from_header(source, "3F 00") != "3F 00 1E 18 23 3E":
        raise ValueError("stock rails differ from the measured 7.3 set-6 profile")
    count = 0
    last_key = None
    for row in trace["updates" if histogram else "frames"]:
        if not isinstance(row, dict):
            raise ValueError("each event must be an object")
        profile = {k: row.get(k, trace.get(k)) for k in ("panel", "unit", "band", "stock_sha256", "build")}
        fingerprint = profile["stock_sha256"]
        if source is None:
            match = fingerprint == "simulation-only" or bool(re.fullmatch("[0-9a-f]{64}", str(fingerprint)))
        else:
            match = fingerprint == source_hash
        valid = (match and profile["panel"] == "7.3" and profile["band"] == 6
                 and all(isinstance(profile[k], str) and profile[k] for k in ("unit", "build")))
        temp = row.get("temp_c", trace.get("temp_c"))
        if temp is not None:
            valid = valid and type(temp) in (float, int) and 20.5 <= temp < 24.5
        key = digest([VERSION, profile, policy, budget, measured, source_hash])
        reason = ""
        if histogram:
            changes = row["transitions"]
            if last_key is not None and last_key != key:
                reason = "profile changed"
        else:
            frame = row["pixels"]
            if not isinstance(frame, str) or not frame or not set(frame) <= TRACKS.keys():
                raise ValueError("pixels must be a nonempty string of KWYRBG")
            if not state or state["key"] != key or len(state["frame"]) != len(frame):
                reason = "unknown state or changed profile"
            elif row.get("prior_etag", state["etag"]) != state["etag"]:
                reason = "stale prior"
            count = state["count"] if state else 0
            changes = transitions(state["frame"], frame) if not reason else {}
        if last_key != key or not valid or row.get("lost"):
            cache.entries.clear()
        if not valid or row.get("lost") or row.get("stock"):
            reason = "unverified profile, lost state or forced stock"
        if count >= budget and changes:
            reason = "budget"
        mode, ms, tracks, why = choose(changes, policy)
        if reason:
            mode, ms, tracks, why = "stock", 22300, (), reason
        hit, size = None, 0
        if mode not in ("stock", "skip"):
            build = (lambda: compile_table(source, mode, tracks, measured)) if source else None
            try:
                data, hit, size = cache.get((key, mode, tracks), build)
                if data:
                    ms = round(1000 * timing.refresh_s(data, "7.3", 2))
            except (ValueError, SystemExit) as exc:
                mode, ms, tracks, why = "stock", 22300, (), str(exc)
        if mode == "stock":
            count = 0
        elif mode != "skip":
            count += 1
        if not histogram:
            etag = row.get("etag", digest(frame))
            if not isinstance(etag, str) or not etag:
                raise ValueError("invalid etag")
            state = dict(frame=frame, key=key if valid else "", count=count, etag=etag)
        last_key = key
        latency = ms + (overhead_ms if ms else 0) + (miss_ms if hit is False else 0)
        events.append(dict(mode=mode, tracks=tracks, busy_ms=ms, latency_ms=latency,
                           reason=why, remaining=budget-count, cache_hit=hit, compressed_bytes=size))
    if not events:
        raise ValueError("empty trace")
    times = sorted(e["latency_ms"] for e in events)
    summary = dict(events=len(events), modes=dict(Counter(e["mode"] for e in events)),
                   stock_fraction=sum(e["mode"] == "stock" for e in events)/len(events),
                   reasons=dict(Counter(e["reason"] for e in events if e["reason"])),
                   total_ms=sum(times), median_ms=statistics.median(times),
                   p95_ms=times[math.ceil(.95*len(times))-1],
                   cache_hits=sum(e["cache_hit"] is True for e in events),
                   cache_misses=sum(e["cache_hit"] is False for e in events),
                   compressed_lut_bytes=sum(e["compressed_bytes"] for e in events) if source else None)
    return {"summary": summary, "events": events}, state


def indicator_cost(changes, limit):
    """Compare a separate two-state widget, starting in a known HOME/MARK state.
    Stop before a stock resync. A full refresh cannot directly restore these colours.
    """
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("specify an indicator budget of 1..10")
    active = sum(bool(change) for change in changes)
    return dict(updates=min(active, limit), busy_ms=930 * min(active, limit),
                requires_reinitialization=active >= limit, unpriced_updates=max(0, active-limit))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--policy", choices=POLICIES + ("all",), default="all")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--source", type=Path, help="private 7.3 set 6 for in-memory checks")
    parser.add_argument("--capacity", type=int, default=8)
    parser.add_argument("--overhead-ms", type=float, default=0)
    parser.add_argument("--miss-ms", type=float, default=0)
    parser.add_argument("--indicator-limit", type=int, help="separate two-state widget scenario for aggregate traces")
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    trace = json.loads(args.trace.read_text())
    if args.state and (args.policy == "all" or "frames" not in trace or
                       args.state.resolve() in {args.trace.resolve(), args.source and args.source.resolve()}):
        parser.error("state needs a distinct path, one policy and full frames")
    if args.state and args.state.exists() and load_state(args.state) is None:
        parser.error("invalid snapshot, use a fresh path for a stock restart")
    source = args.source.read_bytes() if args.source else None
    results = {}
    for policy in POLICIES if args.policy == "all" else [args.policy]:
        try:
            result, snapshot = replay(trace, policy, source=source, state=load_state(args.state) if args.state else None,
                                      capacity=args.capacity, overhead_ms=args.overhead_ms, miss_ms=args.miss_ms)
        except (ValueError, KeyError, TypeError) as exc:
            parser.error(str(exc))
        results[policy] = result if args.details else result["summary"]
    if args.indicator_limit is not None:
        if "updates" not in trace:
            parser.error("indicator comparison requires an aggregate trace")
        results["two_state_widget_only"] = indicator_cost(
            [r["transitions"] for r in trace["updates"]], args.indicator_limit)
    if args.state:
        save_state(args.state, snapshot)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
