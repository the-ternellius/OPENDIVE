# Skydive in the wild: storyboard and timings

Measured from two screen recordings of a live stream using Skydive (ChatGPT for Mac, GPT-6.1 Terra) on 2026-12-14.
Timestamps are seconds from the start of each recording. Speech timings come from a Whisper transcript of the
stream audio (streamer and Skydive's voice are mixed); screen events come from frame-by-frame review and
scene-change detection. Accuracy is about ±0.5 s.

## Recording 1 (151 s): "Draw usage diagram" in Kleki (web paint app in Chrome)

The request was made before the recording starts; the pill already reads "Draw usage diagram".

| t | What Skydive does |
|---|---|
| 0–4 | text tool, click on canvas → "Add Text" dialog |
| 8 | title text typed in one go: "How your usage works" |
| 12–20 | re-opens the dialog to fix size, places the title |
| 22–28 | list block (5 lines) placed |
| 30 | "One shared allowance" placed |
| 34–36 | two more lines placed |
| 44 | rounded box drawn around "One shared allowance" (freehand mouse drag) |
| 48 | bracket and arrow drawn |
| 54 | green rounded box around "Instant text chats…" |
| 58 | curved brown arrow drawn |
| 62–66 | purple "Counts toward:" heading |
| 68–70 | footer line placed |
| 76–94 | export: save dialog → name "Usage allowance diagram.png" → new folder Documents/Skydive → Save |
| 117–151 | streamer talks to chat ("Am I the only one that's not getting this?", "Why is this so cryptic…"); Skydive stays silent. Then: "Open up the paint tool tab again. And then clear out…" (a command) |

**Throughput:** 8 text blocks, 4 freehand shapes, 3 colour changes and a save-to-new-folder flow in about 94 s:
roughly 4–6 s per diagram element, or about 1 s per primitive action including looking at the result.
Text is entered a whole line at a time.

## Recording 2 (45 s): memory, window switching, addressing

| t | Event |
|---|---|
| 0–7 | "Talk or type" field open (typing mode, mic dots moving) |
| 7.6–15 | Skydive answers aloud and in a caption **next to the pointer**: "I can't hear the music / Only Up was open earlier / It may still be running" (from memory of earlier in the session) |
| 13.1–15.5 | streamer: "find Only Up and close that out" (command) |
| 15–19 | pill still "Listening" |
| **20.0** | pill shows the task title **"Find Only Up"** (4.5 s after the end of speech) |
| 20–24 | orb dim: thinking |
| 24–39 | streamer talks to chat: "chat, do you guys want me to keep going with skydive…": **ignored**, the task keeps running |
| 25 | orb bright: acting |
| **27** | Chrome's Window menu opened (first visible action, ~11.5 s after the end of speech) |
| 29–30 | switches to the game window (Only Up / "Ronin's Ascent", paused screen) |
| 31 | game window gone (closed), back to Kleki |
| 33–35 | Window menu again (verifies) |
| **36–37** | caption streams in next to the pointer: "Only Up is closed / Also open: YouTube / Van Halen – Panama / Playback not verified" |

**Latency budget seen here:** end of speech → title 4.5 s, → first visible action ~11.5 s, → final answer ~21 s,
with about 2 s per step (act + look). Not instant: the speed claim is about the per-step loop, not about
time-to-first-action on a cold multi-step request.

## Recording 3 (139 s): driving a 3D game, opinions, taking over, window moves

| t | Event |
|---|---|
| 0–15 | Skydive drives a first-person lawn-mower game towards the house ("get a little bit closer so I can look at the steps") |
| 13.9–19.9 | streamer: "Skydive, what do you think about this game? … rating out of 10? And be precise." |
| **18** | caption already streaming: "Surprisingly charming – the estate looks great" (answer starts **before the question ends**) |
| 21–30 | "8/10 – charming estate and satisfying mowing / The sun glare and steering hold it back a bit" |
| 23.6–37.4 | streamer pushes for more digits → **33**: "8.2/10 …" → **~39**: "8.23/10 – great atmosphere and satisfying mowing / Glare and steering hold it back" (≈1.5–2 s after each nudge; the caption is replaced, not appended) |
| 49.8–52.5 | "why don't I try driving myself for one second" → the streamer takes the controls |
| 57.7–60.8 | "You don't like the steering? I feel like the steering is great." |
| **63–69** | caption: "Fair! Timed key holds made fine turns tricky for me / That may be my input method, not the game" (~2.2 s after the question) → Skydive steers games with **timed key holds** |
| 76–89 | streamer to chat ("most insane lawn mower simulator, guys… type W in chat"): **ignored** |
| 92–99 | "go back to Katana, go to the agent that is fiddling around with building you a voice" → game paused (Esc) at ~96 |
| 111–114 | "Bring Katana to my main screen in the middle of it, right away" |
| **~120–123** | the Katana window slides onto the main screen and centers (~7–9 s after the command) |
| 126.7–128.6 | "Scroll up a little bit and see what this is saying" → scrolled at ~129 |
| 131.7–135.6 | "send a follow-up prompt: I need this ASAP" → caption at the input field: "Agent reports: local Kokoro app and API built / Speech and Stop tested; a guide is still in progress" |

## Recording 4 (24 s): real-time skiing

A browser ski game ("Fall Line '88") opens and goes full window by 4 s; Skydive presses Space at ~7 s
(countdown 3-2-1), then steers through gates and takes jumps (AIR 1.1 s) in real time from 11 s on. Continuous
control at human-like reaction speed, i.e. a closed loop, not plan-then-check.

## What OpenAI and the press say about the internals

(Collected 2026-12-14; [C] = stated by the source, [S] = speculation.)

- [C] One model (GPT-6.1 Terra) takes a **continuous live video feed of the whole desktop and streaming mic audio**
  as tokens, and emits actions while input keeps streaming. It sees what happens while its actions run
  ([OpenAI](https://openai.com/index/meet-skydive/), [Engadget](https://www.engadget.com/2345641/chatgpt-can-now-use-your-computer-while-you-tell-it-what-to-do/)).
- [C] It **often starts the first step while you are still describing** the request ([OpenAI](https://openai.com/index/meet-skydive/), [MacStories](https://www.macstories.net/stories/openais-skydive-redefines-computer-use-again/)).
- [C] **No push-to-talk:** it decides itself whether speech is meant for it ([VentureBeat](https://venturebeat.com/orchestration/openai-unveils-skydive-a-persistent-audio-visual-agent-that-controls-your-entire-computer-by-voice-in-near-realtime)).
- [C] Fastest tier: about **300 clicks per minute** (~200 ms per click), 26x the old ChatGPT computer use; Default is 17x
  ([TechCrunch](https://techcrunch.com/2026/12/14/openais-skydive-offers-high-speed-voice-controlled-computer-use/)).
- [C] The inference stack and the Mac client were rebuilt for speed; "the model, the network, and the client" all had
  to be fast ([OpenAI](https://openai.com/index/meet-skydive/), [TechCrunch](https://techcrunch.com/2026/12/14/openais-skydive-offers-high-speed-voice-controlled-computer-use/)).
- [C] Action speed (Deliberate/Balanced/Fast) is a client-side setting for how fast it clicks and types, independent
  of model speed ([OpenAI Help](https://help.openai.com/en/articles/20001745-using-skydive-on-your-mac)).
- [C] Safety: activation **probes** reading the model's internals plus a fast second-stage reasoning check run
  synchronously ahead of every action ([system card](https://deploymentsafety.openai.com/gpt-6-1-terra/skydive)).
- [C] Memory: a "reset Skydive's memory" setting; it shares ChatGPT's memory engine ([docs](https://learn.chatgpt.com/docs/features/skydive), [MacStories](https://www.macstories.net/stories/openais-skydive-redefines-computer-use-again/)).
- Not disclosed: frame rate, resolution, tokens per frame, action format, coordinate system, whether Spotlight or
  Accessibility are used. The public GPT-6.1 Terra API has no audio/video input and no realtime endpoint, so the
  Skydive path is not available to developers ([model page](https://developers.openai.com/api/docs/models/gpt-6.1-terra)).
- [S] Hacker News guesses: Cerebras-style serving for Fastest, persistent per-user inference sessions, joint/delta
  frame encoding ([HN](https://news.ycombinator.com/item?id=50895017)).

## UI details confirmed by the recordings

- Orb under the menu bar, centered; dim/translucent while listening or thinking, bright blue while acting.
- Pill under it: "Listening", then the task title ("Draw usage diagram", "Find Only Up") with a ■ stop button.
- "Talk or type" field replaces the orb in typing mode: blue focus ring, mic-level dots, stop button.
- Answers are captions in one black rounded block with white text, placed just below the pointer / last work spot,
  streaming word by word with a white dot at the end.
- Its own pointer: a rounded triangle with a white outline.
- Window switching goes through the app's Window menu; apps are opened through Spotlight (per the user's
  observation); talking to an audience is not treated as a request.

## OPENDIVE, measured (2026-12-14, MacBook with Apple M3, 16 GB; brain: Claude Haiku 5.5)

| Task | First action | Done |
|---|---|---|
| "What is open on the screen?" (answer in captions) | first caption words 0.84 s | 1.39 s |
| "Open Calculator and compute 56 × 78" (key-code typing) | 0.90 s | 1.91 s |
| "Find the USD→RUB rate online, compute 250 $ in Calculator, tell me" (browser + reading + Calculator, 3 rounds) | 1.32 s | 4.94 s |
| "Click the Calculator icon in the Dock" (click on screenshot pixels, no VLA) | 1.13 s | 1.23 s |

Dexter-1 0.8B on this M3 (MLX, bf16), one step at the trained resolution (prefix ≈ 1,109 tokens):

| Part | ms |
|---|---|
| prepare (JPEG decode, resize, patchify) | 21 |
| vision tower, frame (1,944 patches) | 224 |
| vision tower, fovea crop (1,764 patches) | 199 |
| language decoder: 18 gated-delta layers / 6 attention layers | 525 / 137 |
| heads | 7 |
| **total** | **~1,040** (live server median 1,167 incl. transport) |

`mx.compile` brings it to ~954 ms with identical outputs; fp16 gives no gain. The step is compute-bound (~1 TFLOP), so a
base M3 cannot reach the ~133 ms the model was trained for; Pro/Max/M5 GPUs or a remote GPU can. The pointer head is a
next waypoint (≈ half the remaining distance per step), not a final target, so a single forward pass cannot replace
the closed loop. Hence OPENDIVE clicks visible targets from the planner's own screenshot coordinates (hardware
independent) and keeps Dexter for continuous gestures.

## OPENDIVE targets

| Step | Skydive (measured) | OPENDIVE path |
|---|---|---|
| one-step command ("open Telegram") | n/a | reflex, no model: ~0.1 s |
| end of speech → title | 4.5 s | silence 0.75 s + planner TTFT (first JSONL line) |
| title → first action | ~7 s | next JSONL line; AX press / focus_window are 5–50 ms |
| switch window | Window menu, ~2 s | `focus_window` via AX raise, ~50 ms |
| per primitive step (act + look) | ~1–2 s | AX/typing: tens of ms; VLA: 133 ms per prediction on a 4090, 700 ms+ on MLX |
| answer captions | stream word by word | `say_partial` events, ~60 ms per word in the demo |
| spoken question → first caption words | 1.5–2.5 s (sometimes before the question ends) | 0.45 s end-of-sentence silence (speculative plan already running) + remaining TTFT |
| game steering | continuous, timed key holds | `play`: one-line decisions on a 640 px frame, next decision requested during the current hold |
| move a window to the main screen, centered | ~7–9 s | `arrange_window`, one AX call |

`opendive run "…" --dry-run --repeat 5` and the metrics line under the pill (first action / total) are what to
compare against the numbers above.
