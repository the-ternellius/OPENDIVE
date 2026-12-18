[← README](../README.md) · [Features](FEATURES.md) · [How it's fast](SPEED.md) · [Setup](SETUP.md) · [Architecture](ARCHITECTURE.md)

# Benchmarks

## OpenPeeP 2.0 component tests · 18 December 2026

**What changed on this test set?** Peep found the blue target at every grid position, handled four requests
like “second result” and recognised 11 more text commands locally. On three web pages it found one more
control at each display scale. It still missed three of the 20 controls on Retina.

We ran the local components on a 14-inch MacBook Pro with an M3, 16 GB of RAM and macOS 26.5.1.
The comparisons use Python 3.12.12, native colour search, Apple Vision and release builds of the Swift components.
We reused the inputs that exposed the bugs. These are regression tests. They do not measure speech recognition,
model reasoning, end-to-end task completion or performance over several hours.

The baseline was [OpenPeeP 0.1.1](https://github.com/the-ternellius/OpenPeeP/tree/7d162f29d1907a469760572e17bca9df6d77ed01).
We ran components from [Freefall](https://github.com/walidboulanouar/freefall/tree/2a563a4d4ed8cb9bc462d7e97de3753e4363d534)
and [Nexting OpenSkydive](https://github.com/Nexting-ai/open-skydive/tree/b681aa6f6fa6403d4668646a8b72bec754c46894)
on the same Mac. Each column covers only the component named in the test. An app can still handle an
unmatched request through a model or another tool.

### Parsing commands locally

Each matcher received the same 82 typed requests once. We checked the action and its argument, including
the bundle ID, URL, query, scroll direction or shortcut. Safari was the assumed browser. No actions ran.

| Expected outcome | OpenPeeP 0.1.1 | OpenPeeP 2.0 | Freefall | OpenSkydive |
|---|---:|---:|---:|---:|
| Open an app in English | 6/6 | 6/6 | 6/6 | 6/6 |
| Open an app in Russian | 5/6 | 6/6 | 0/6 | 0/6 |
| “Launch” or “Switch to” in English | 12/12 | 12/12 | 0/12 | 12/12 |
| Browser commands in English | 4/8 | 8/8 | 7/8 | 0/8 |
| Browser commands in Russian | 4/8 | 8/8 | 0/8 | 0/8 |
| Other English and Russian phrasings | 5/7 | 7/7 | 3/7 | 1/7 |
| App and browser commands in Chinese | 0/14 | 0/14 | 0/14 | 6/14 |
| App and browser commands in Spanish | 0/14 | 0/14 | 4/14 | 0/14 |
| Decline a negative, compound or indirect request | 7/7 | 7/7 | 7/7 | 7/7 |
| **Total** | **43/82** | **54/82** | **27/82** | **32/82** |

The mix favours English and Russian. On this set Peep now recognises “Открой Файндер” and maps
“Найди на странице” to ⌘F in a supported browser. A request to find text on the page no longer
becomes a web search in the local matcher.

### Finding a link or button

We tested the project sites from the three pinned revisions in offline Chromium at 1280 × 800 CSS pixels.
We included every fully visible button or link whose centre was clickable and whose visible label was
unique, nonempty and at most 48 characters long. There were 7 on OpenPeeP, 6 on Freefall and 7 on OpenSkydive.
The main test omitted trailing ↗, ↓ and → from the requested labels. We checked the actual control receiving
each click with navigation blocked and verified that the page layout matched the saved image.

| Input | OpenPeeP 0.1.1 | OpenPeeP 2.0 | Freefall | OpenSkydive |
|---|---:|---:|---:|---:|
| Supplied names, roles and rectangles | 20/20 | 20/20 · 0.054 ms | 19/20 · 0.036 ms | — |
| PNG at 1× | 14/20 | 15/20 · 231 ms | — | 8/20 · 225 ms |
| PNG at 2× | 16/20 | 17/20 · 519 ms | — | 10/20 · 276 ms |

Each of the three passes agreed on all 20 controls. Times are medians over all 60 attempts, including
abstentions, from available input to a point or refusal. PNG timings include decoding. The supplied
names came from the DOM, so the timings exclude reading a macOS Accessibility tree. A dash means we
did not measure an equivalent path. No returned point hit a different control. OpenSkydive returned a
point outside the intended link for one target at each scale. Peep abstained on each of its missed targets.

OpenSkydive processed these images faster. Peep found more targets. With trailing arrows retained on
the four affected links, Peep's scores fell to 12/20 at 1× and 14/20 at 2×. The results are sensitive to
label wording and the choice of three pages.

We also alternated Peep 0.1.1 and 2.0 in a separate process on the **same 60 Retina requests**.
Median lookup time fell from **656 ms to 478 ms** (27%). The three passes improved from 685, 633
and 618 ms to 514, 468 and 458 ms respectively. The number of correct clicks rose from 48 to 51.
Neither build returned an incorrect point. On these 2560 × 1600 images, 2.0 uses six overlapping OCR
tiles instead of nine. The additional hit per pass came from handling a leading play symbol in a label.

On the smaller 840 × 680 [Freefall invoice fixture](https://github.com/walidboulanouar/freefall/tree/2a563a4d4ed8cb9bc462d7e97de3753e4363d534/app/Sources/FixtureApp),
Peep and OpenSkydive both located all eight labels in each of three passes. In two runs, median OCR
lookup times were 63 and 85 ms for Peep and 108 and 150 ms for OpenSkydive. We checked coordinates
against hand-labelled rectangles without issuing clicks. Given element metadata, Peep and Freefall
also found all eight labels and the first, second, third and last results. Peep 0.1.1 missed all four
ordinal requests. The new lookup requires a single column of consistently labelled, non-overlapping rows.

### Locating a moving target

Each detector received identical in-memory BGRA frames with a blue square on a 16 × 16 grid. We took
three warm-ups and the next 200 cells from [Nexting's published sequence](https://github.com/Nexting-ai/open-skydive-bench/blob/465705bb2d38bec4db9cf9b75c4a9852081ae0f9/BlueGrid-Comparison/nexting-60s.csv).
We repeated the sequence in three fresh processes per size and alternated the order of the detectors.
The times cover only finding and checking a point. Capture, transfer, input events and display refresh
are outside this timer.

| Frame | Peep 0.1.1 | Peep 2.0, median | OpenSkydive SquareCenter, median |
|---|---:|---:|---:|
| 512 × 512 | 549/600 | 600/600 · 0.084 ms | 600/600 · 0.765 ms |
| 1024 × 1024 | 549/600 | 600/600 · 0.174 ms | 600/600 · 2.827 ms |

The 600 attempts include repeats. In a separate sweep of all 256 positions per size, Peep went from
225/256 to 256/256. The previous length check counted pixels past the frame boundary on the bottom
and right edges. Both detectors passed all 60 trials per size in each control condition, including
an empty grid, two identical targets requiring abstention, and one target with a red distractor.

### Activating a running app

A separate **0.1.1** live test switched between Calculator and System Settings with Accessibility disabled.
Each project reached the requested app four times out of four. Median time to focus was 421 ms for Peep,
17 ms for Freefall and 14 ms for OpenSkydive. Peep's function returned after 3.59 seconds at the median.
The sample was small, and the test disabled the Spotlight fallback.

Without Accessibility, 2.0 now goes straight to LaunchServices, verifies the foreground process and
skips the inaccessible window check. A simulated clock with immediate activation counted 3.30 seconds
of polling sleeps in 0.1.1 and zero in 2.0. **Live launch latency in 2.0 remains unmeasured.** A verified
foreground process by itself does not establish that the app has a usable window.

Run the regression tests from the repository root on macOS with the harness dependencies installed.

```sh
cd harness
.venv/bin/python -m pytest -q tests/test_reflex_boundaries.py tests/test_reflexes.py \
    tests/test_desktop_lookup.py tests/test_text_finder.py
```

These tests render local images and simulate desktop activation. They cover the fixes. The comparative
replays additionally used the pinned projects, a Swift adapter and an offline Chromium session.
[Recalculate the component results from the anonymised CSV files](bench/v2/README.md) with Python 3.

## Assistant checks · 18 December 2026

**Long sessions.** We exercised the actual extended budget with a simulated clock, scripted planner, synthetic screens and no-op desktop. One task completed 960 rounds at 30 simulated seconds per round. At rounds 60, 240, 720 and 960 the next prompt still contained the original goal, the correction made on round two and the latest batch number. It used at most three frames. A separate set of 1,920 short requests finished with 31 in-memory task records and 2,844 characters of prompt history. See the [complete profile](bench/v2/context.json).

```sh
harness/.venv/bin/python scripts/profile-session.py --hours 8 --long-mode
```

This checks retention under compaction. It does not measure eight hours of wall-clock operation, model comprehension, network reliability or recovery from a crash.

**Local examples.** The following were individual smoke tests on this Mac with a separate loopback Ollama process and cloud access disabled. There were no desktop actions. The timings include request processing and any model loading. Repetition and input choice affect them.

| Input | Observed result | Time |
|---|---|---:|
| Multiply 56 by 78 in Russian, then subtract 68 in English | Local calculator returned 4368 and 4300 | 1 ms and under 1 ms |
| Ask for the sum formula in Italian | Llama 3.2 returned `=A1+A2` | 4.00 s |
| Inventory of two red and five blue chairs | Llama 3.2 returned both rows and correct counts | 1.41 s |
| Connect Capture, Inspect and Store | Llama 3.2 returned three nodes and two ordered edges | 1.66 s |
| Stack two cubes of side 2 | Local box layout returned origins (0,0,0) and (0,0,2) | 1 ms |
| Count red circles and blue squares in a synthetic image | Gemma 4 E4B returned 3 and 2 | 35.05 s cold |

In earlier trials, Llama returned 4388 for the multiplication and placed the second cube beside the first. The exact calculator and literal layout path address those cases for supported expressions and dimensions. Free-form model answers can still be wrong. File validation checks structure and limits, not the truth of the content.

**Native checks.** Apple Vision read “Invoice 74286” from a synthetic JPEG with mirrored EXIF orientation. The optional online check retrieved 12 English and 12 Russian Wikipedia results, 12 Commons results and one JPEG. A separate run encountered a busy Commons backend. Peep retries a transient full-text error once and can fall back to file-name search on the same host. Rate limits can still prevent a result. The notebook tests reopened the database, verified saved image bytes and credit, edited a note and deleted an item.

## Earlier live reaction tests

A 16 × 16 grid shows one blue square at a time. Peep clicks it and the next one appears. A vision model
identifies the target once. Peep's local detector handles subsequent frames. The 120 Hz screen refreshes
every 8.3 ms. These timings include delivery of a click and use different starting points.

| Starting point | Earlier clean desktop run | 17 December 2026 with other apps open |
|---|---|---|
| Draw command | 24.68 ms mean, 2,343 hits/min | 38.9 ms mean, 32.8 ms median, 1,465 hits/min |
| Paint | 27.0 ms mean, 1,760 hits/min | 28.6 ms mean, 27.9 ms median, 1,824 hits/min |
| After drawing and flushing | 16.6 ms | 21.6 ms mean, **20.7 ms median**, **2,511 hits/min** |

The 17 December runs recorded zero wrong clicks. The flush run lasted 59.936 seconds from first
presentation to last hit. The first click arrived after 3.211 seconds. The 20.7 ms median and 21.6 ms
mean exclude the three warm-ups. Including them raises the mean to 23.0 ms. Recording the screen in a
separate run raised the flush median to 22.5 ms.

Run `opendive bench --seconds 60` for the draw clock. Add `--clock paint` or `--clock flush` for the
other methods. This benchmark uses real clicks. See the [development history](DEXTER_APPLE_SILICON.md).

## Earlier end-to-end tasks

The December 2026 runs used Claude Haiku 5.5 as the planner with thinking off. The examples below
describe individual scenarios. The 29 actions in Excalidraw make up one task.

| Task | Earlier implementation | After latency improvements |
|---|---|---|
| Time to first action | 0.7–10 s | 0.5–0.9 s |
| Inspect the screen between sets of actions | 1.3–1.4 s | About 0.8 s |
| Change copies, orientation and paper size, then cancel printing | 6 inspections, 9.6 s | 2 inspections, 4.3–4.7 s |
| Draw three labelled boxes and two arrows in Excalidraw | 3.5 s per box, with misses | 29 actions in 13.7 s, 0 failures |
| Build a small house in Blender by voice | 45–120 s | 11–24 s |
| Paste text into an app | 660 ms | 25–50 ms |
| Press a label without an accessibility tree | 3–5 s | 0.6–1.1 s |

### Typed tasks on 17 December 2026

The harness clock started with the typed request. Screen recording was active.

| Request | First action | Done | How it ran |
|---|---|---|---|
| “Open Calculator” | 1 ms | 1.55 s including launch | Local command |
| “Click the Calculator icon in the Dock” | 0.71 s | 0.83 s | 1 round |
| “What is open on the screen?” | Spoken answer | 1.85 s | 1 round |
| “Open Calculator and compute 56 × 78” | 0.77 s | 6.2 s | 2 rounds, 7 actions |
| “Quit Calculator” | 0.98–1.14 s | 1.06–1.24 s | 1 round |

## How other projects time their tests

- [Nexting Realtime](https://github.com/Nexting-ai/open-skydive/blob/b681aa6f6fa6403d4668646a8b72bec754c46894/README.md#L81-L107)
  reported 26.43 ms mean from draw command to correct click and 2,237 hits in 60 seconds. Nexting
  explicitly separates this colour test from OpenSkydive.
- [OpenSkydive 0.8.0](https://github.com/Nexting-ai/open-skydive-bench/blob/465705bb2d38bec4db9cf9b75c4a9852081ae0f9/Product/session-results/README.md#L3-L16)
  recorded 25/25 hits in five groups of five. Its window-specific driver measured 182.62 ms mean and
  162.43 ms median from drawing callback to mouse-down over 22 scored hits, including gaps between groups.
- [Freefall's planner test](https://github.com/walidboulanouar/freefall/blob/2a563a4d4ed8cb9bc462d7e97de3753e4363d534/BENCHMARKS.md#L3-L25)
  recorded 26/30 successes with Haiku 5.5 and 3.4 s median task time. Its separate
  [2.45 s click-action baseline](https://github.com/walidboulanouar/freefall/blob/2a563a4d4ed8cb9bc462d7e97de3753e4363d534/BENCHMARKS.md#L227-L238)
  used simulated delays for speech, model and safety decisions.

These clocks start and stop at different events. Ranking complete agents would require the same tasks,
permissions, models and success checks, timed from the end of speech to a verified result.
