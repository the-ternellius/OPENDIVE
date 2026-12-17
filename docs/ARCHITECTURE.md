# OpenPeeP architecture

```
 OPENDIVE.app (Swift)                         harness (Python, `opendive serve`)                Dexter-1 server
 ┌───────────────────────────┐  ws :8777  ┌──────────────────────────────────────────┐  ws :8765  ┌──────────────┐
 │ Peep + pill / Talk or type │──task────▶ │ reflexes ──hit──▶ executor               │            │ VLA 0.8B     │
 │ voice (on-device STT)     │──prewarm─▶ │    │miss                                 │            │ MLX (Mac) or │
 │ ⌃Space ⌘D Esc×2           │            │ context (AX digest + 1 frame)            │            │ CUDA (4090)  │
 │ overlay: cursor, marks,   │◀─events─── │    ▼                                     │            └──────▲───────┘
 │ answer cards, review card │            │ planner ── JSONL stream ──▶ line parser  │                   │
 └───────────────────────────┘            │                    each line ──▶ executor ── pointer ──────┘
                                          │ executor: AX press → frame click → VLA   │  hot session: live
                                          │           LaunchServices, CGEvent typing │  30 fps stream +
                                          └──────────────────────────────────────────┘  keepalive
```

## Live-conversation layer (what makes it feel like Skydive)

- **Addressing** (`addressing.py` + the planner's `{"ignore"}` line): the mic is always on. Talking to "chat", "guys" or
  "ребята" is dropped instantly; the mascot's name ("Peep, …") always counts; everything else is decided by the planner
  in the same call that plans, using the session so far and how long ago OpenPeeP last spoke. Chatter while a task
  runs is queued and judged afterwards, never cancelling the task.
- **Memory** (`memory.py`): every request carries the session as text turns (the last 8 tasks verbatim, older ones as
  one-line summaries) plus long-term facts from `~/.opendive/memory.md` (`{"remember": …}` lines).
- **Speculative planning**: on a 0.3 s pause in speech the app sends the partial transcript (`speculate`); the
  harness starts the planner but runs nothing. If the final transcript matches, the buffered lines execute at once;
  otherwise the draft is dropped.
- **Captions**: `say` lines stream as `say_partial` events (word by word) and render as one black block anchored
  below the last place the agent worked, or the pointer.
- **Space**: the screen digest lists every window (all Spaces); `focus_window` and `arrange_window` act through AX in
  one call; browser tabs are in the element list.
- **Real-time play** (`game.py`): `{"do":"play"}` runs a see → decide → hold-keys loop with one-line decisions on a
  640 px frame; the next decision is requested while the current hold runs.

## Latency path of one spoken task

| Step | What runs | Typical cost |
|---|---|---|
| user starts talking | app sends `prewarm`: prompt cache write, AX digest + frame prefetch, Dexter session open | hidden behind speech |
| end of utterance | 0.75 s of silence (`VoiceInput.endOfUtteranceSilence`) | 0.75 s |
| reflex check | regex over the transcript | < 1 ms |
| context | prefetched digest reused if < 1.5 s old and the same app is in front | 0 to 0.4 s |
| planner TTFT | cached system prompt, low effort, fast mode on Fastest | provider-dependent |
| first action | starts as soon as its JSONL line ends | 1 line of tokens after TTFT |
| AX press / typing / menu | native calls | 5 to 50 ms |
| VLA pointer | Dexter-1 closed loop | 133 ms per prediction on a 4090, 700 ms+ on MLX |

`opendive run "…" --dry-run --repeat N` prints median TTFT, time to first action and total for your planner.

## Planner output contract

One JSON object per line: `title`, `say`, `do` (open_app, open_url, key, menu, type, press, pointer, click, scroll, wait, annotate, clear_annotations), `check`, `done`. The full contract with examples is the system prompt in `harness/src/opendive/prompts.py`. `plan.py` validates every line, and an invalid line is reported back to the planner, not executed.

## UI protocol (ws://127.0.0.1:8777, JSON text frames)

UI → harness: `task {text, source: voice|typed}`, `speculate {text}`, `stop`, `prewarm`, `confirm {id, approve}`, `settings {model_speed, action_speed}`, `clear_annotations`.

Harness → UI: `hello`/`status {planner, vla, …}`, `task`, `state {state: thinking|acting|paused|confirming|done|ignored|stopped|error, detail}`, `title`, `say_partial {id, text, x, y}`, `say {id, text, x, y}`, `heard {text, verdict}`, `remembered`, `speculating`, `speculation_used`, `game_step`, `step {id, label, status, ms}`, `cursor {x, y, action: click} | {action: follow|idle}`, `annotate {id, shape, rect}`, `clear_annotations`, `confirm_request {id, label, reason}`, `confirm_closed`, `metrics {ttft_ms, first_action_ms, total_ms, …}`.

Coordinates are global screen points with the origin at the top-left of the main display.

## Next ideas for more speed

- **Plan cache.** Replay a verified plan when the same request repeats in the same app, then verify once at the end.
- **A small local planner for medium tasks** (e.g. qwen3 8B on MLX), with escalation to the big model on failure.
- **Dexter-1 4B** (hosted by Steelman Labs) or the 0.8B on a GPU box. The MLX path is the main bottleneck on a laptop.
- **Multi-display overlay** and dragging the widget to the top corners, as in Skydive.
