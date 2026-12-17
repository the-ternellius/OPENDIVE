[← README](../README.md) · [Features](FEATURES.md) · [How it's fast](SPEED.md) · [Setup](SETUP.md) · [Architecture](ARCHITECTURE.md)

# Benchmarks

Two kinds of speed matter for a voice computer-use agent. **Reaction** is how fast Peep clicks something it has
already recognised. **Flow** is how a whole task feels: how soon the first action comes and how long Peep pauses to
look between actions. All OpenPeeP numbers below were measured on one MacBook Pro 14" (M3, 16 GB, 120 Hz) with real
models, nothing simulated. Other projects' numbers are what they publish about their own Macs, so the tables compare
methods, not machines. Only running two agents on the same Mac compares them exactly.

## Reaction: clicking a target as fast as it appears

A 16x16 grid shows one blue square at a time. The agent clicks it, and the next one appears. The vision model finds
the target once; after that, Peep's reflex finds it again in every new frame and clicks it, with no model in the loop.

| Method (who measures this way) | OpenPeeP | Others, as they publish |
|---|---|---|
| From the draw command (Nexting-ai's blue grid) | **24.68 ms** mean (median 24.84, p90 28.4), **2,343 hits/min**, 0 misses | Nexting Realtime 26.43 ms, 2,237 hits/min (on a 75 Hz display) |
| From the paint (Rikinshah787's `src/bench.rs`) | **27.0 ms** (median 23.4), 1,760 hits/min | Rikinshah787 colour reflex 42 ms (on an M5) |
| After the square is drawn and flushed (AshtonVaughan/Skydive) | **16.6 ms** (floor on this Mac: 2 frames at 120 Hz) | AshtonVaughan 12.87 ms, 4,500/min (M6, 75 Hz) |
| Landed clicks a minute, own method | **2,343/min** clean desktop; 1,740/min with Blender, Safari, Dia, TextEdit open | tcmartin/noground 1,156-1,728/min |

The busy-desktop run matters: with many apps open, the window server takes ~70% of a core and every click lands a
few ms later (32.6 ms median that night).

Reproduce: `opendive bench --seconds 60` (add `--clock paint` or `--clock flush` for the other methods). Full
history and how each number was reached: [DEXTER_APPLE_SILICON.md](DEXTER_APPLE_SILICON.md).

### Re-run, 17 December 2026 (busy desktop)

Same Mac and test (`opendive bench --seconds 60`), with the user's usual apps open, 0 misses in every run:

| Clock | Median | Mean | p90 | Hits a minute |
|---|---|---|---|---|
| From the draw command (Nexting's) | 32.8 ms | 38.9 ms (two stalls of 375 and 685 frames) | 42.3 ms | 1,465 |
| From the paint (Rikinshah787's) | 27.9 ms | 28.6 ms | 34.6 ms | 1,824 |
| After drawing and flushing (AshtonVaughan's) | **20.7 ms** | 21.6 ms | 31.9 ms | **2,511** |

With the screen recorder running at the same time (for the film), the paint clock's median rose to 33.4 ms and the
flush clock's to 22.5 ms: recording the whole Retina screen at 120 Hz costs the window server. The clean-desktop best
results above stay the reference; these show what a busy Mac does.

## Flow: whole tasks, end to end

Measured in December 2026 with Claude Haiku 5.5 as the planner (thinking off; a stronger model only after a real
failure) and the user's own apps open.

| Task | Before the flow work | Now |
|---|---|---|
| Time to the first action after the request | 0.7-10 s (the model thought first) | **0.5-0.9 s** (often earlier: Peep starts while you are still talking) |
| One "look" at the screen between bursts | 1.3-1.4 s | **~0.8 s** (0.53 s to the model's first token + reading the screen) |
| Print dialog: copies, orientation, paper size, Cancel | 6 looks, 9.6 s | **2 looks, 4.3-4.7 s**, 8 actions in ~2 s (about 4 actions/s) |
| Excalidraw: three labelled boxes and two arrows | 3.5 s per box (vision hand), often missed | **29 actions in 13.7 s**, 0 failures |
| Blender: build a small house by voice | 45-120 s | **11-24 s** |
| Paste text into an app | 660 ms | **25-50 ms** |
| Press a label in an app without an accessibility tree (Blender, games) | 3-5 s (vision hand) | **0.6-1.1 s** (reads the screen's text) |

For reference, the Skydive demo video we compare against does about 3 actions a second with ~0.6 s pauses between
bursts. In dialogs and forms OpenPeeP now matches that pace. In tasks where it must read something back (a console's
output, a list it has not seen), each look still costs about 0.8 s.

What a look costs does not depend on the screenshot's size: 533 ms to the first token at 1280 px, 546 ms at 1024 px,
585 ms at 768 px (5 runs each, `debug_look_cost`). So OpenPeeP keeps the larger screenshot, which keeps small labels
readable.

### Typed tasks, re-run 17 December 2026

Claude Haiku 5.5, typed requests, the harness's own clock from the request; the screen recorder was running:

| Request | First action | Done | How it ran |
|---|---|---|---|
| "Open Calculator" | 1 ms | 1.55 s (includes the launch) | reflex, no model call |
| "Click the Calculator icon in the Dock" | 0.71 s | 0.83 s | 1 round |
| "What is open on the screen?" | (a spoken answer) | 1.85 s | 1 round |
| "Open Calculator and compute 56 × 78" | 0.77 s | 6.2 s | 2 rounds, 7 actions (it looked again after the launch) |
| "Quit Calculator" | 0.98-1.14 s | 1.06-1.24 s | 1 round |

## What others publish (read 17 December 2026)

Their own numbers, from their own documents (read through the GitHub API, nothing of theirs was run). Machines and
clocks differ, so this places methods side by side; only two agents on one Mac compare exactly.

| Project | What they measure | Their number | How |
|---|---|---|---|
| AshtonVaughan/Skydive | target drawn → click (reflex, no model) | 12.87 ms mean, 4,500 hits/min | Apple M6, 75 Hz display |
| Nexting-ai | draw command → correct click (colour, no model) | 26.43 ms mean, 2,237 hits/min | Mac not stated |
| Rikinshah787 | reflex reaction (no model) | 42 ms mean (median 37), 1,442 clicks/min | Apple M5, 30 s |
| tcmartin/noground | landed clicks a minute (reflex) | 1,156-1,728 /min | Linux |
| tcmartin/noground | hands-free first action | 357 ms median (9 tries) | Sonnet 5.5; starts at a short pause |
| Nexting-ai | local command hits a target after speech | about 620 ms | sample not stated |
| Rikinshah787 | time to first action | "usually 0.4-0.8 s" (15 runs) | Gemini 4 Live; clock start not defined |
| saadkamal/opensky | last voiced audio → first changed pixels | 266 ms | local command, no model; M3 Max |
| saadkamal/opensky | end of speech → action ready (live model) | 1.16-1.31 s median (n=4 each) | Gemini Live, simulated desktop |
| walidboulanouar/freefall | end of speech → click action | 2.45 s p50 | stand-in models (1,200 ms to first token), not live |
| lymvista/DeskDive | screen capture / control loop | 5.74 ms / 49.32 ms p50 | Linux, i9 + RTX 4090; no speech-to-action number |

Where OpenPeeP stands on these methods: on clicking a target it has already recognised, first on Nexting's clock
(24.68 ms against 26.43 ms) and Rikinshah787's (27.0 ms against 42 ms) on a clean desktop, second after AshtonVaughan's
75 Hz M6 on the flush clock (16.6 ms against 12.87 ms) and in hits a minute (2,511 against 4,500). From the request to
the first action with a live model, 0.5-0.9 s, in the same range as Rikinshah787 and Nexting and behind noground's
357 ms, which starts at a pause before the sentence ends.

## Notes on others' benchmarks

- Freefall publishes end-of-speech timings (BENCHMARKS.md) from runs with **stand-ins** for the models (1,200 ms to
  first token). Their click scenario reaches the first action at 2.47 s (p50). Ours above are live runs with real
  models, so the two are not like for like.
- Nexting's and AshtonVaughan's reaction numbers come from their own Macs and displays: a 75 Hz display gives a
  13.3 ms frame against our 8.3 ms, and an M5 or M6 is faster than an M3.
