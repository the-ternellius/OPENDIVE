# OpenPeeP 2.0 component results

From the repository root, run the following command with Python 3.8 or later.

```sh
python3 docs/bench/v2/replay.py
```

The script uses the standard library and reads the CSVs next to it. It recalculates scores and
medians offline, without opening apps or generating input events. See the [benchmark methods](../../BENCHMARKS.md)
for the source revisions, hardware and limitations.

`old` means OpenPeeP 0.1.1, `v2` means 2.0, and `skydive` means Nexting OpenSkydive.
The files contain generated commands, fixture geometry, anonymous control IDs, detector outputs and
elapsed times. They exclude screen images, audio and live desktop sessions.

| File | How to score it |
|---|---|
| [context.json](context.json) | Separate offline profile of 1,920 requests and one 960-round desktop task. See the [clock and planner setup](../../../scripts/profile-session.py). |
| [commands.csv](commands.csv) | Compare each local matcher's output to `expected`. A dash means no local action. The 82 input phrases are scripted. |
| [controls.csv](controls.csv) | Compare the intended control ID to the one Chromium received. IDs are local to each page. Blank coordinates mean abstention. Coordinates with a blank `clicked` field indicate a point outside the controls. |
| [invoice.csv](invoice.csv), [boxes.csv](boxes.csv) | Compare names directly or check whether the point falls in the target rectangle, excluding the right and bottom edges. This includes the final OCR run. Only the medians of the earlier run survived, so they cannot be recalculated here. |
| [grid.csv](grid.csv) | Each row pairs the same cell across detectors. Count a point inside the blue area as a hit. For empty and two-target frames, both negative coordinates indicate a correct refusal. Timings are in nanoseconds. |
| [sweep.csv](sweep.csv) | Both Peep versions see all 256 positions once at each resolution. The script checks that each position appears exactly once. |
| [waits.csv](waits.csv) | Sum the simulated polling sleeps per build. A zero-duration `done` row records completion even if no sleeps occurred. The totals exclude actual launch time. |

In the web data, P, F and S identify frozen copies of the OpenPeeP, Freefall and OpenSkydive sites.
The main series includes three passes over 20 targets. The script checks that all three passes agree
before reporting hits per 20. It takes the median over all 60 requests, including refusals. The literal
label comparison replaces four targets with their `arrow` trials. The separate `paired` series alternates
the two Peep builds on the same Retina inputs.
