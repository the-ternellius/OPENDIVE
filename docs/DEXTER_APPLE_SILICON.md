# Dexter-1 on Apple Silicon

Measured on a base MacBook with Apple M3 (16 GB), MLX 0.32.5, Dexter-1 0.8B in bf16, at the 1512×982 capture size. One step is one forward pass over a ~1,109-token prefix: 10 text tokens, 486 frame tokens, 2 text tokens, 441 fovea tokens (the crop around the cursor), the cursor history and 4 head tokens.

## Where a step's time goes

| Part | ms |
|---|---|
| vision tower, frame (1,944 patches) | 222 |
| vision tower, fovea crop (1,764 patches) | 198 |
| language decoder, 24 layers (18 gated-delta, 6 attention) | ~660 |
| of which the gated-delta layers' recurrence | ~6 per layer at 1,100 tokens (~2.2 of it L2 norms, exp and float32 casts before the scan) |

The step is compute-bound (~1 TFLOP of matrix products). The sequential gated-delta scan is not the bottleneck; the projections and MLPs over ~1,100 tokens are. The stock scan runs one thread per state element (65,536 threads, more than a base M3 keeps resident), so its strictly sequential loop runs in several waves.

## What was tried

| Variant | ms per step | Speedup | Accuracy vs stock | Kept |
|---|---|---|---|---|
| Stock (bf16) | 1,015–1,060 | 1.00× | — | baseline |
| `mx.compile` of vision and decoder | ~954 | ~1.09× | identical outputs | yes, for the vision tower (inside the fast path) |
| fp16 instead of bf16 | ~same | ~1.0× | — | no |
| 8-bit decoder weights (`nn.quantize`) | 1,253 vs 1,061 | 0.85× | pointer Δ 0.0014 | no: slower (prefill is compute-bound) |
| 4-bit decoder weights | 1,207 vs 1,104 | 0.91× | pointer Δ 0.0010 | no: slower |
| Chunked gated-delta (WY form) instead of the Metal scan | 15.5 vs 7.1 per layer | slower | unstable in float32 (doubling inverse) | no |
| **Reuse the unchanged text + frame prefix**, still screen | **512** vs 1,015 | **1.98×** | pointer Δ ≤ 0.0067 on the same frames | **yes** |
| Same, changing screen (every step a new frame) | 980 vs 1,013 | 1.03× | pointer Δ 0.0012 | (no slowdown) |
| Same, cursor drawn into every frame, 7-step closed loop to 4 targets on a real screenshot | 657–912 vs 1,100–1,168 | 1.3–1.7× | every target reached within 1 pt (stock: 1–2 pt); waypoints Δ ≤ 0.021 | **yes** (default) |
| **Fused gated-delta kernel** (L2 norms, exp and the scan in one Metal kernel reading q, k, v straight from the mixed projection; 8 state rows per SIMD group; next step prefetched) | per layer 3.1 vs 6.1 at 1,100 tokens, 1.8 vs 3.4 at 600; per step 530 vs 572 in the closed loop, 505 vs 536 still screen, 948 vs 1,000 changing screen | 1.9–2.0× per layer, ~1.05–1.08× per step | state Δ ~2e-7 per layer; closed loop to 12 targets on a real screenshot: the same end point as stock for every target (±1 pt) | **yes** (default) |
| **Smaller input** (fovea 128 px rendered at 192 px = 36 tokens instead of 224→672 = 441, and 8 cursor states instead of 60; the setting neolite/faster-dexter found) | 71–75 vs 499–627 per step | ~7–9× | as many hits or more: 8/12 vs 7/12 on a real screenshot, 7/32 vs 2/32 on AX targets of four app screens; points land 3–8 px from where the trained input lands | **yes** (default; OPENDIVE_DEXTER_FOVEA=trained restores the trained input) |

Tried on the smaller input, 24 visible-text targets on five real screens (closed loop, 8 steps per target):

| Variant | Hits | First step of a new instruction | Later steps | Kept |
|---|---|---|---|---|
| Smaller input, trained prefix order | 16–17/24 | 510–534 ms | 73–75 ms | **yes** |
| Trained input (224→672, 60 states), same test | 11/24 | — | 503 ms | no |
| **Frame encoder on the Neural Engine** (scripts/setup-ane.sh) | 17/24 | **398 ms** (vs 512–551) | 72 ms | **yes**, when installed |
| Same, a model for each of the four frame grids the server fits views to (2026-12-15: before, only the full-screen grid, and a window view stayed on the GPU); measured on a busier Mac, a synthetic board, new screen | — | **~910 ms** (vs 1,310–1,410 on the GPU), window view and whole screen alike | 110–180 ms | **yes** |
| **No cursor in the captured frames** (opendive/capture_child.py; the cursor's place comes from the cursor history) | **20/24** (cursor drawn in the frame: 16; only in the fovea: 18) | — | frames no longer change while the cursor flies | **yes** (OPENDIVE_CURSOR_IN_FRAME=1 restores it) |
| Frame before the instruction (so the frame's state survives a new instruction) | 0/24 | 537 ms | 93 ms | no: the model needs the instruction first |
| Smaller frame (327,680 px instead of 518,400) | 12/24 | 335 ms | 70 ms | no: too many misses |
| Skip decoder layers 21–22 / 17, 18, 21, 22 / 9–10 | 15/24 / 16/24 / 11/24 | 483 / 463 / 487 ms | 69 / 65 / 70 ms | no: 5–10 % faster for fewer hits |

**Click-speed test** (docs/bench/click-test.html, a replica of the test in OpenAI's Skydive launch video: a blue square
jumps on a 13x13 grid, 60 s; the hand alone, "Click the blue square" again and again, base M3, Safari):

| Run | Clicks / min | Avg. reaction | Accuracy |
|---|---|---|---|
| ChatGPT Computer Use (OpenAI's video) | 12 | 4,656 ms | — |
| OPENDIVE, before the frame-cache fix | 6 | 1,201 ms | 6 of 84 clicks hit: a jumped square changed ≤8 patches, so the old frame was reused |
| **OPENDIVE, hand alone** | **55** | **1,061 ms** | 55 of 56 |
| OPENDIVE, hand alone, client clock 2x (Action speed: Fast) | 72 | 819 ms | 36 of 37 (30 s run) |
| same, clock 3x | 60 | 979 ms | 30 of 31: the client asks faster than the model answers |
| hand alone, clock 2x, frames without the cursor (60 s) | 66 | 894 ms | 66 of 67; all 124 steps re-encoded the frame: the page's "Clicks / min" counter changes every step |
| the whole of Peep from a typed request, before pointer "repeat_s" | 0 | — | Claude listed 28 pixel clicks from one screenshot; the square had moved |
| the whole of Peep, pointer "repeat_s" | 51 | 852 ms | 51 of 88: its instruction said where the square was ("in the center") |
| hand alone, frame kept through far ticks (up to 64 patches, 2 steps) | 54 | 1,089 ms | 54 of 123: a click and the square's jump (at the cursor and far away) were taken for ticks, so the next gesture pressed the old spot; rolled back |
| same, but no reuse after a press or for mixed changes | 42 in 42 s | 968 ms | 42 of 51, no faster; rolled back |
| pointer "repeat_s" without the settle between clicks | 57 | 1,027 ms | 57 of 91: the next look saw the screen from before the click; fixed (it settles like any step) |

**The reflex** (harness/src/opendive/reflex.py): the vision hand clicks the target once; Peep remembers how that
place looked in the frame just before the press and finds it again in every new frame by template matching (an FFT
correlation at a reduced scale, then a check that it is unique and an element of the same size), and clicks at once,
like Skydive's Fast pace, which moves the pointer immediately. Frames come raw from a 60 fps capture without the cursor
and without Peep's own windows. Every 60 reflex clicks, or whenever the match is not sure, the vision hand looks again
and teaches the reflex anew. Clicks stay inside the planned app's window; the user's mouse, Esc and another app in
front stop it.

| Run (60 s, base M3, Safari) | Clicks / min | Avg. reaction | Accuracy |
|---|---|---|---|
| reflex, first try (Peep's own ripple was in the frames) | 288 | 202 ms | 288 of 299 |
| reflex, Peep left out of the frames | 338 | 167 ms | 338 of 349 |
| **reflex, 60 fps capture, background window guard, verify every 60** | **546** | **96 ms** | 546 of 558 |
| same, while another app used 250% CPU (load average 10), default 1x client clock | 488 | 113 ms | 488 of 497 |
| the whole of Peep from a typed request (Claude pressed Start, the hand and the reflex clicked) | 488 | 111 ms | 488 of 490 |
| reflex, vision-hand check every 20 s, sub-ms size check, 13x13 | 885 | 60 ms (median 46) | 885 of 888 |
| **reflex, frames through shared memory (0.7 ms to the reflex), check every 30 s, 13x13** | **954** | **54 ms** (median 48) | 954 of 957 |
| same, 16x16 | 856 | 62 ms (median 54) | 856 of 859 |
| same, capture at 120 fps (the MacBook Pro's ProMotion screen), Safari | 920 | 57 ms (median 49) | 920 of 923 |
| same, 120 fps, in Dia (Chromium) | 789 | 71 ms (median 61) | 789 of 792 |
| same with the reflex's own in-process window stream (slower: its frame copies compete with the reflex) | 486 | 115 ms (median 78) | 486 of 488 |
| same, 16x16 grid (the grid the open-source numbers below use) | 699 | 77 ms (median 62) | 699 of 702 |
| Skydive Default / Fastest (OpenAI's video) | 210 / 322 | 276 / 178 ms | — |

Runs vary with what else the Mac is doing: the same code gave 885 hits at 60 ms and, while another app compiled and
ran tests (load average 12), 629 hits at 87 ms.

**Native reaction test** (`python -m opendive.reaction_test`, 16x16, timed from the draw command to the click the
window receives, the way Nexting-ai and Rikinshah787 measure; MacBook Pro 14", M3, 120 Hz):

| Run | Hits | Avg. reaction | Median | Where the time went (median) |
|---|---|---|---|---|
| reflex, clicks with a move + down + up through the HID stream, 30 s | 536, 0 misses | 56 ms | 48 ms | screen 33, capture to reflex 4, reflex 2, click to window 10 |
| bare down + up through the HID stream, 20 s | 399, 0 misses | 50 ms | 41 ms | screen 29, 4, 3, click 7 |
| **down + up through the session stream, 20 s** | **423, 0 misses** | **47 ms** | **40 ms** | screen 27, 5, 3, click 7 |
| same, 60 s, while the Mac compiled another project | 998, 0 misses | 60 ms | 57 ms | screen 36, capture to reflex 12, reflex 3, click 6 |
| same with the user-interactive service class for the capture queue and the reflex, 60 s, another project's tests running (load 18) | 1,057, 2 misses | 57 ms | 47 ms | screen 29, capture to reflex 7.6, reflex 2.7, click 6.6 |

| the test as Rikinshah787's src/bench.rs runs it (continuous repaint, clock from the paint), 56 s, load 13-17 | 1,001, 0 misses | 49 ms | 46 ms (fastest 24) | screen 28, capture to reflex 8.3, reflex 4.2, click 5.6 |

| **same method, a quiet Mac (load 3-4), frames shared straight from the capture buffer, 60 s** | **1,904, 1 miss** | **28.3 ms** | **22.9 ms (fastest 19.7)** | screen 15.6, capture to reflex 1.2, reflex 4.0, click 1.0 |

Without clicking, under similar load: frames reached the reflex in 4.5 ms (median) with the user-interactive class,
10.2 ms without it. The runs above the last one were taken while another project on this Mac built and tested itself
every few minutes (load average 5-25); on the quiet Mac every link but the reflex's own shrank: the screen from 28 to
16 ms, frame delivery from 8 to 1.2, click delivery from 6 to 1.

Web replica (13x13, Safari) on the same quiet Mac: **1,407 hits, 36 ms average, median 28, 1 miss**.

Like for like, on the quiet Mac, the native test run with each project's own clock (16x16, 60 s, the average after
three warm-up hits, as Nexting reports it):

| Clock | OPENDIVE | Hits / min | Theirs |
|---|---|---|---|
| from the paint (Rikinshah787's src/bench.rs) | **27.0 ms** (median 23.4) | 1,760, 1 miss | Rikinshah787 reflex: 42 ms (on an M5) |
| from the draw command (Nexting's blue-grid method) | **31.3 ms** (median 30.5) | 1,787, 1 miss | Nexting Realtime: 26.4 ms (Mac not given); Cua Driver: 118 ms |
| from the draw command, coarser search for one-colour targets (find 0.6-1.2 ms) | 30.7 ms (median 26.5) | 1,840, 1 miss | as above |
| **from the draw command, no collector pauses, region-only shared frames, quieter window guard** | **29.3 ms** (median 25.3, fastest 16.1) | **1,954, 1 miss** | Nexting Realtime: 26.4 ms |

| **same, Dexter server's MLX buffer cache limited to 512 MB (it had grown to 7.8 GB of GPU memory and pushed the Mac into 12 GB of swap)** | **27.5 ms** (median 25.0) | **2,109, 0 misses** | Nexting Realtime: 26.4 ms |

| **same, the reflex in the capture child (finds and clicks in ScreenCaptureKit's frame callback)** | **26.9 ms** (median 25.0, 73% of reactions in 3 frames) | **2,110, 0 misses** | Nexting Realtime: 26.4 ms |

In back-to-back pairs on the same quiet Mac the reflex in the capture child averaged 26.87, 27.02, 26.90 and 26.92
ms, the reflex in the harness 27.53, 27.46 and 27.37 ms. The frame reaches the child's reflex 0.3 ms after capture
instead of 0.9, and fewer clicks miss the refresh that ends a 3-frame reaction.

Timed AshtonVaughan/Skydive's way (`--clock flush`: each square drawn and flushed to the window server at once, the
clock starting after the flush, no continuous repaint), on the same Mac at 120 Hz: **16.5-16.8 ms** on average
(median 15.9), 3,238-3,270 hits a minute, 0 misses, 88-90% of reactions in 2 screen frames. They publish 12.87 ms on
an M6 at 75 Hz, "frame-bound": one 13.3 ms frame. The pipeline is the same length on both Macs. From the flush to
the frame is ~10 ms, then ~0.7 ms in OPENDIVE and ~4 ms for the window server to hand the click to the window. At
75 Hz that fits in one frame; at 120 Hz it needs two (16.7 ms), which is where OPENDIVE is. The click's route
measured the same through the session's event stream and the system's input stream (16.6 and 16.5 ms); posted
straight to the app it never reached the test window's handler. Only the test window instead of the whole display
made a change reach this process 1.5 ms sooner (13.4 vs 14.9 ms from flush to frame), part of it the smaller copy.

Where that floor comes from, measured on 3,033 flush-timed reactions with every click's frame timestamp:
- The frame that shows a square never comes at the refresh right after the flush. Across 3,033 squares the flush to
  frame time was at least 8.32 ms (median 9.95), and squares flushed 7-8 ms before a refresh waited for the
  next one too. macOS composes the new window contents at one refresh and shows them at the next, and
  ScreenCaptureKit's frame comes with the second.
- After that frame's timestamp: 1.1 ms to OPENDIVE's capture callback, 0.7 ms in OPENDIVE, 4.2 ms for the window server
  to hand the click to the window (5.9 ms in all).

So on this Mac (M3, built-in 120 Hz display, macOS 26) a flush-timed reaction takes at least ~14 ms whatever an agent
does, and OPENDIVE averages 16.6. One refresh (8.3 ms) cannot be reached here. AshtonVaughan's 12.87 ms on an M6 with a
75 Hz display is less than one of its refreshes (13.3 ms), so their Mac or macOS delivers frames sooner than this one.
Only running both agents on the same Mac compares them.

With fewer apps open (the window server at ~40% CPU instead of 55-65%), the same test, Nexting's timing, 60 s each:
**25.73 ms** (median 24.86, 2,228 hits) and **24.75 ms** (median 24.77, 2,345 hits), 0 misses in both. The click now
reached the window in 2.4-2.6 ms instead of 4.4, and some reactions took only 2 frames. Then with the reflex's clicks
from their own event source (no 0.25 s hold-back of the user's input after each click): **25.35 ms** (median 24.91,
2,233 hits) and **25.37 ms** (median 24.91, 2,292 hits), 0 misses, click 2.2 ms, 91% of reactions in 3 frames, p90
28.5 ms. The four runs average 25.3 ms. Nexting Realtime publishes 26.43 ms (median 24.43, 2,237 hits) on its own Mac
at 75 Hz. `opendive bench` (the same test in one command), started with the cursor on the Dock: **24.68 ms** (median
24.84, p90 28.36), **2,343 hits, 0 misses**.

The runs where every press of the vision hand missed (3 of ~40, presses along the bottom row) had the cursor outside
the hand's view when the gesture began: the model knows the cursor only from its history in the view's coordinates,
and a start outside the view was off its training. A gesture with a window view now starts with the cursor moved to
the view's centre (opendive/vla.py, _cursor_into); started from the Dock, the hand hit at once.

Nexting's 26.43 ms, link by link, from their own per-click data (docs/blue-grid/nexting-60s.csv in
Nexting-ai/open-skydive):
- Their presentation times lie on a 13.33 ms grid, so their run was on a 75 Hz display. This Mac's is 120 Hz.
- Median times per link:

  | Link | Nexting Realtime (75 Hz) | OPENDIVE (120 Hz) |
  |---|---|---|
  | draw command to the agent having the frame | 21.1 ms | 19.8 ms |
  | deciding | 0.8 ms | 0.7 ms |
  | sending the click to the window receiving it | 1.9 ms | 4.4 ms |
  | reaction | median 24.4, mean 26.4 | median 25.0, mean 26.8-28.3 over runs |

- The click's 4.4 ms here is the window server. A posted click got its event timestamp 3.1 ms after OPENDIVE sent it,
  then took 1.1 ms in the window. The timestamps cluster 4.4-5.4 ms after a refresh, whenever the click was sent.
  OPENDIVE clicks right after seeing a frame, which is when the window server, at 55-65% CPU from the other open apps,
  is composing the next one.
- Posting the click straight to the test window's process (CGEventPostToPid, even with the window number set)
  never reached its handler.
- No event tap delays it: the session's taps are listen-only, and SmoothScroll's active taps sit at the HID level
  and do not take clicks.

On both published timings OPENDIVE now sits at its Mac's floor: 2 frames at 120 Hz on AshtonVaughan's, 3 frames
(~73% of reactions) on Nexting's, whose window repaints on a timer before the square can show. The remaining
differences between projects are the Mac and its display rate. A ranking needs each agent run on the same Mac.

The screen link is not ours and moves with the rest of the Mac: in runs minutes apart it was 19.3 ms or 27-28 ms
(reactions then took 4 frames, ~33 ms), with OPENDIVE's code unchanged. The window server ran at 55-65% CPU from the
other open apps; OPENDIVE's 120 fps capture accounted for about 3 points of it (measured by pausing the capture).

That limit also explains a regression to 42 ms in five runs between: the window server and the test window waited on
swapped-out memory (screen link 28-34 ms, click delivery 5-9 ms instead of 19 and 3). In the last run 68% of reactions
took 3 frames of the 120 Hz screen and 31% took 4. With the hand's view of just the test window (as in the 29.3 ms
run): 2,013 hits, 0 misses, 27.9 ms. The first run right after the server restarted missed instead: the model
pressed 28 times on an empty cell and the reflex refused to learn it; the next window-view run was clean.

In that last run OPENDIVE's own links were 4.5 ms in all (frame delivery 0.5, the reflex 1.5, click delivery 2.5); the
other 20.4 ms ran from the test window's draw command until the frame left the screen's compositor.

A test window that repainted on the display link (vsync) instead of a 120 Hz timer made the from-the-paint clock worse
(33.7 ms: painting moved to the start of each frame, further from its display) and the other no better: not kept.
Between runs on the same quiet Mac the average moves by about ±3 ms, mostly in the screen and delivery links.

The reflex itself takes 2-3 ms; the rest is the screen (from the draw command until the frame is captured), the
capture's delivery and macOS's delivery of the click, and they grow with whatever else the Mac is doing.

Published results of others on this test (average reaction):

| Project | How it clicks | Avg. reaction | Hits / min |
|---|---|---|---|
| Nexting Realtime (Nexting-ai/open-skydive) | colour search only, no model | 26 ms | ~2,237 |
| Rikinshah787/open-skydive reflex (M5) | colour blob, no model | 42 ms | 1,442 |
| **OPENDIVE (MacBook Pro 14", M3), native test as Rikinshah787 measures** | **a model finds the target once, the reflex repeats it by its look** | **28 ms** | **1,904** |
| OPENDIVE, web replica in Safari | same | 36 ms | 1,407 |
| Cua Driver (in Nexting's runs) | — | 118 ms | 507 |
| Skydive Fastest / Default | a model | 178 / 276 ms | 322 / 210 |
| ChatGPT Computer Use | a model per click | 4,656 ms | 12 |

So, measured each project's own way, OPENDIVE is second: behind Nexting's colour search (26.4 vs 31.3 ms from the
draw command), ahead of Rikinshah787's colour reflex (42 vs 27.0 ms from the paint, theirs on a faster M5) and of Cua
Driver (118 ms), and the fastest of the agents that find their target with a model: about 6x Skydive Fastest. On a 60 Hz screen, waiting for the
next refresh and the capture's own frame of delay take about 25 ms of every reaction before any code runs; a 120 Hz
screen halves that. This Mac (MacBook Pro 14", M3) has a 120 Hz ProMotion screen, but Safari draws pages at about
60 fps, and capturing at 120 fps did not change the result in Safari.

Per reflex click: the frame reaches the harness ~5.5 ms after capture, matching and checks take ~5.5 ms, the guard
and the click ~0.1 ms; the rest is the screen and the capture.

Not adopted yet: the prefix check compared the whole text-token bank, including the cursor rows' timestamps that
come after the frame and change with every step's timing, so live the frame was never reused. Comparing only the
tokens the prefix uses fixes that (checked: same output as a fresh run), but on this page every frame changes
anyway, and the reuse it allows did not make clicks faster live.
| Skydive Default / Fastest (OpenAI's video) | 210 / 322 | 276 / 178 ms | — |

A click takes ~1.04 s inside the gesture: ~400 ms for the first step on a new frame (Neural Engine frame encoding plus the
decoder over ~500 frame tokens) and ~400–500 ms of cursor flight played at 30 Hz before the press.

The first step of each new instruction (frame encoding plus the decoder over the instruction and the ~500 frame tokens)
is now the biggest cost of a pointer action; the steps after it take ~75 ms.

Δ is the largest difference of the normalized pointer (a share of the screen). The closed-loop test moves the cursor to each waypoint, draws it into the next frame as the live stream does, and checks where the cursor ends after 7 steps.

## How the fast path works

`harness/src/opendive/dexter_fast.py` patches the server at load time (our modification; the Dexter-1 server itself is fetched and run as before):

- The first ~498 prefix tokens (text + frame) only change when the screen or the instruction changes, and the model is causal, so their results can be kept: the vision tower's encoding of the frame, the keys and values of the 6 attention layers, and the recurrent state and convolution tail of the 18 gated-delta layers. A step then runs only the fovea and the rest of the prefix.
- The live stream draws the mouse cursor, so during a gesture 3–9 of the frame's 1,944 patches change per step. A frame that differs only in patches within 2.5 patches of the cursor (where it is now, or where it was when the frame was encoded), and in at most 8 of them, counts as the same screen; any change away from the cursor is a new screen. The cursor's real place still reaches the model through the cursor history and the fovea, which are always fresh.
- A cached frame is dropped when the instruction changes, when the cursor has moved more than 25% of the screen since the frame was encoded, after 6 steps or after 4 seconds. Without the cursor check, a cached frame showing the cursor far away once sent a waypoint 45% of the screen off course.

## How to use it

`opendive dexter-server` starts the server through the fast path by default:

```bash
cd harness && uv run opendive dexter-server
```

Switches (environment variables of the server process):

| Variable | Default | Meaning |
|---|---|---|
| `OPENDIVE_DEXTER_FAST` | `1` | `0` runs the stock `dexter-server` command |
| `OPENDIVE_DEXTER_CURSOR_PATCHES` | `8` | changed patches still counted as the same screen; `0` reuses only identical frames |
| `OPENDIVE_DEXTER_MAX_REUSE` | `6` | steps a cached frame may serve |
| `OPENDIVE_DEXTER_FUSED_DELTA` | `1` | `0` uses the stock gated-delta kernel inside the fast path |
| `OPENDIVE_DEXTER_FOVEA` / `OPENDIVE_DEXTER_HISTORY` | `128:192` / `8` | the model's input size; `trained` restores 224:672 and 60 |
| `OPENDIVE_DEXTER_ANE` | `1` | `0` keeps the frame encoder on the GPU even when `scripts/setup-ane.sh` installed the Neural Engine model |

The biggest remaining costs are the fovea encoding (~200 ms) and the decoder over the fovea and history tokens (~300 ms). On Pro/Max/M5 chips every part scales with GPU size; on a 4090 the model was trained for ~133 ms per step.
