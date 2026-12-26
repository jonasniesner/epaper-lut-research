# Offline refresh planning and bench priorities

16 December 2026, updated on 26 December. This follow-up uses our private November OpenDisplay experiment archive alongside the published files. Only aggregate observations and transition counts are included here. No hardware was operated. See the [safety rules](safety.md) and [initial review](review-2026-12-16.md).

## Reproduce the analysis

From `tools/` with standard-library Python, run

```sh
python -m unittest discover -s ../tests
python -m epdlut.planner ../tests/dashboard.json --details
python -m epdlut.planner ../tests/dashboard.json --capacity 2 --miss-ms 50 --overhead-ms 200 --indicator-limit 8
python -m epdlut.timing ../luts/bwry/bwry29_K10W10.bin --panel 2.9bwry --pll 02 --window
```

The example overheads are hypothetical. The indicator comparison prices a separate two-state widget already in a known HOME/MARK state. It stops at the supplied budget. It excludes setup and stock recovery. This changes the layout and palette.

For a local copy of our private archive, run

```sh
python -m epdlut.recheck /path/to/oneway_20261124
python -m epdlut.recheck /path/to/oneway_20261124 --source /private/archived-set6.bin
```

The first command scores the stored N1 and green summaries at 0 and 120 s. It checks every selected track's passing priors, recalculates N2 timing, compares both 7.09 camera scores and aggregates the product window logs. It does not extract colour from raw photographs. The second also builds and checks the 7.3 tables in memory. Use the original set 6 for this historical replay. Do not store private inputs or generated tables here.

## Planner contract

This is a simulator for a 7.3-inch set-6 profile. It does not talk to a panel. Time estimates use the longest selected track. A combination that passes charge checks still needs an optical test.

- `tests/dashboard.json` contains the eight changes from the filmed layout. Each key is a source and target colour. Counts represent changed pixels. An empty map means no change. Aggregate traces assume a known starting image and zero count. They cannot detect a stale prior.
- For pixel tracking, replace `updates` with `frames` as below. Keep a fixed pixel order and use a distinct unit and build identifier for each panel and software configuration. The first draw is stock. A stale tag, changed profile, lost state, unsupported band or spent budget forces stock. Change the build identifier on any firmware, table, layout or settings change.
- Use `--policy adaptive --state /private/simulation.json` to save a simulated frame, counter, tag and profile key atomically. Use a new path for the first run. A resumed trace needs a matching `prior_etag` on its first frame. If missing, the planner restarts at stock. Set `lost` or `stock` to true for an interruption or a forced scrub. Only advance a real device's state on confirmed completion. A local checksum cannot detect an external draw.
- Set `budget` from 1 to 10. After ten custom draws the next changed image is stock. Identical images cost zero. For comparison the policies use stock, F1e fast full, fixed S3 with fallback, or adaptive N2. Unsupported stock times use the 22.3 s baseline as a placeholder.
- The example uses `simulation-only`. With `--source`, supply the SHA256 of the first 799 bytes of that private input in `stock_sha256`. The final overlap byte is ignored for identity. The planner also checks the set-6 rail profile and uniform 949-frame structure. Only a fresh independent read can confirm the active set. If supplied, `temp_c` must be at least 20.5 and below 24.5 for this simulation. The tool cannot read the live band. Do not infer the band from ambient temperature.
- Cache capacity counts tables. The in-memory LRU starts cold. Identity includes the profile, source fingerprint, recipe version, rails, tracks and policy. With a source, each miss builds a table, checks it with nominal and lab reference rails, compresses it with zlib and counts the bytes. A hit restores it. Without a source, only cache keys are simulated. The total excludes pixel data and protocol headers. Latency adds the requested overhead per refresh and the miss cost per uncached table. Median and nearest-rank p95 include skipped events.

```json
{
  "panel": "7.3", "unit": "example", "band": 6, "build": "v1",
  "stock_sha256": "simulation-only", "budget": 10,
  "frames": [
    {"pixels": "WWKY", "etag": "draw1"},
    {"pixels": "BWKY", "prior_etag": "draw1", "etag": "draw2"}
  ]
}
```

### How it chooses tracks

For each target, intersect the measured passing tracks of all prior colours. Require median ≤1.5 and worst ≤3 ΔE00 at both time points. Use the shortest common passing choice. Reject R→W. K→B and R→B each work separately, but none of our tested blue tracks passed from both. Combining them in one target slot falls back to stock.

Four N1 steps crossed the band edge between the stock prior and reference. N1B_0125 actually scored well from white, contrary to the original narrative. Its prior was at 24.5 °C and reference at 23 °C. Exclude it until repeated. The planner therefore uses 2.493 s for white to blue. The 1 s demo remains an observation [1 ex] [cam] [prov].

The 30 non-green N1 drive sequences matched the archive on set 6. The generic green builder preserves internal dwell. The specific `track73` options `--colour G --scale 0.75 --green GQ_0750` and `--colour G --green GD_1000` reproduced the two repeated green tracks at 510 and 649 frames. Use the longer one for black priors in simulations. The 14.593 s GQ_1000 also passed from black once, but missed from yellow [1 ex] [cam] [prov]. It needs a repeat.

### Replay results in seconds

These are modeled refresh totals on the archived set 6. Each row starts with a known prior. Stock replaces a requested draw at a fallback. There is no final parking cost, transport or capture time. The experiment plans and logged arms have different lengths.

| Workload | Stock | F1e | S3 with fallback | Adaptive | Adaptive cache hits / misses | Compressed LUT bytes on misses |
|---|---:|---:|---:|---:|---:|---:|
| Eight demo changes | 178.4 | 133.4 | 142.6 | 75.5 | 0 / 8 | 841 |
| 20 dashboard changes | 446.0 | 339.1 | 331.6 | 186.4 | 9 / 10 | 856 |
| 80 random requests, six skips | 1650.2 | 1267.5 | 1292.6 | 881.4 | 6 / 60 | 6563 |

The default cache holds eight entries. Preloading recurring dashboard tracks looks useful. Replaying a unique sequence once gains nothing from a cold cache. The portable example gives 75.686 s using recorded track times. The rebuilt tables give 75.526 s by the frame model. The actual filmed comparison used a different band and build schedule. This is not a new speed record.

## What the archive changed

**7.3-inch unit A [1 ex] [cam].** The N2 dashboard logs show 20 custom updates per arm. Mean BUSY fell from 14.614 to 8.817 s. Mean wall time in the summaries fell from 28.4 to 24.8 s, only 13%. Random endurance has 94 actual custom draws per arm, not 100. Mean BUSY fell from 14.613 to 10.552 s. The custom N2 records have no per-draw temperature. Stock checkpoints cannot establish each live band. S3 rebuilt to 644 frames on set 6 and 709 on set 7.

**7.09-inch [1 ex] [cam].** At our measured rails (+14.82 / -14.69 V) the old F3c_s and G13 binaries and today's rebuilds are above 1 S-frame in all six active slots, at most 6.73 and 6.11. The original logs agree. This is no reason to reject them. The stock set 4 they are built from reaches 7.79 in the same calculation, our ten stock sets reach 7.0 to 21.1, and at nominal ±15 V all of them stay within about 1. Only two slots are above set 4: white (F3c 1.3, G13 1.6, set 4 1.1) and blue (3.0, 3.4, 1.9). The tools now compare a table with its stock set at measured rails. Mix709 stays within 1 at both rail pairs but differs from the lab prefix. Its archival G7x run had 100 custom draws, ten stock inserts and median DRF 11.533 s. The pre-read was warm throughout. Three post-reads exceeded 30 °C. Flat-relative scoring passed 100/100, median of medians 0.69, worst 2.74. Anchored scoring passed 0/100, median of medians 1.835, worst 7.0. These methods have different sensitivity to glare and calibration. Absolute accuracy remains unresolved.

**2.9-inch [1 ex] [cam] [prov].** The two demo binaries match the published hashes. Product runs recorded 100 window operations per arm. Their capture counts are lower. P1 and BW2 median DRF were 126 and 1120 ms. Median connection plus link times were 17.60 and 19.03 s. Link time may include DRF. P1 toggled K/W errors were 13.63/6.46 and BW2 gave 3.06/2.86. Outside black shifted by +3.38/+3.77 L* after 20. The scope and the stock fit seemed to disagree about header bytes 2 and 3. They use two different orders, see [format-bwry.md](format-bwry.md) section 3. In register order the white rail of all nine published tables is inside the stock range, and none of them drives black in Mode 1.

### Additional checks

- `epdlut.lint --seq` accepts explicit `POF 02 00` and warns on symbolic POF. It rejects missing, interleaved or duplicate uploads and invalid steps. A stock refresh may have no upload.
- For BWRY, `--require-envelope` needs all seven header fields. Each constraint is an inclusive range or a discrete rule such as `{"allowed":[2,8]}`. Write it in register order, so swap bytes 2 and 3 of a stock set. A partial or absent envelope cannot prove stock compliance. Verify actual power registers and VCOM separately. The manifest distinguishes pair and per-code checks.
- `python -m epdlut.pairs trace.json` audits a JSON array of stock and window events. Use `{"mode":"stock","pixels":"WW"}` followed by e.g. `{"mode":"bwry29_K10W10","pixels":"KW","driven":[0]}`. Indices are zero-based. Without a mask it assumes exactly the changed pixels were driven. It checks table continuity per pixel, palette, masks, the 20-window ceiling and cumulative residuals of closed pairs under both models. It reports open pairs separately.
- `epdlut.charge --panel 7.09 --pll 08` with a table and its actual PWR adds signed voltage-time diagnostics. It excludes VCOM and end hold. It does not measure current. The charge limit in S-frames still applies. `--vsh`, `--vsl` and `--stock` compare the table with its stock set at measured rails. BWRY dynamic timing needs one measured `--rates` code per active LUTC row. `--assume-s6-rates` is provisional. The short-window correction applies only to the 2.9-inch lab timing profile.

## Hardware queue

Confirm wiring and calibration first. The air and block sensors of a thermal chamber do not measure the panel temperature.

1. **Stock controls first.** Confirm which board is on each unit and that its read-back works. Check the actual POF and BUSY boundaries on a scope. Separate the energy for link, transfer and refresh with a power profiler. Confirm the BWRY byte order with one replica or one scope capture of a stock refresh, and check the VCOM.
2. **Chamber repeatability.** Use unit B with stock first. Log actual panel temperature, band identity, air, humidity and both timestamps. Establish plateaus near 22, 24, 25 and 27 °C panel temperature in both directions. Keep within 20–30 °C and the narrower verified profile. Stop on missing telemetry or temperature overshoot. Match the white flat field, ColorChecker, camera position, exposure and lamp. Reject captures with rig warnings. Check whether B really shares A's profile before comparing.
3. **7.3 transfer and colour.** Compare A and C against B's stock controls. Recheck F1e, F1d, S3 and the adaptive trace only after profile verification. Record the 6×6 chart at 0 and 120 s, fine detail and held patches. Prioritize white→blue, alternating blue/yellow, black→green and red→white. Check repeatability of short-track priors. Measure wall time with and without caching.
4. **7.09 accuracy.** Confirm warm-set identity on both dies. Resolve the two scoring methods with a spectrophotometer, glare control and a fixed reference patch. Test the actual gate-passing mixed recipe only after validating band compatibility. Compare F3c and G13 with stock in the same band, above all white and blue.
5. **BWRY product path.** Compare stock, null and separately qualified windows on two units. Use POF every time. Compare logic retained with supply cut. Measure a black control strip and timestamp DRF on the scope. Check at 1, 5, 10 and 20 or earlier if the pair limit is reached. Keep 2.66 and x4 separate.
6. **Endurance last.** Repeat only passing cases with rested controls and stock recovery. Report median, worst, drift, elapsed time and energy by unit and band. A short run cannot establish lifetime.

Every custom experiment requires its matching live stock set, stock rails and VCOM, a passing charge gate, no sensor read between upload and refresh, and POF `02 00` after each refresh. Keep all changes volatile. Follow [scrub budgets](partial-modes.md) and the [safety rules](safety.md). Custom waveforms can permanently damage a panel and void its warranty.
