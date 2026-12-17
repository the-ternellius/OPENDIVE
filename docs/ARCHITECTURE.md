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

- **Addressing** (`addressing.py` + the planner's `{"ignore"}` line): while voice input is active, Peep listens for requests. Talking to "chat", "guys" or
  "ребята" is dropped instantly; the mascot's name ("Peep, …") always counts; everything else is decided by the planner
  in the same call that plans, using the session so far and how long ago OpenPeeP last spoke. Chatter while a task
  runs is queued and judged afterwards, never cancelling the task.
- **Memory** uses a rolling log, the latest task and optional facts in `~/.opendive/memory.md`. See [session context](#session-context).
- **Speculative planning** can start on partial speech. Opening an app, bringing a window forward and some live typing can happen before the final transcript. The harness reconciles the plan with the final words and tracks early actions to avoid repeating them.
- **Captions**: `say` lines stream as `say_partial` events (word by word) and render as one black block anchored
  below the last place the agent worked, or the pointer.
- **Space**: the screen digest lists every window (all Spaces); `focus_window` and `arrange_window` act through AX in
  one call; browser tabs are in the element list.
- **Real-time play** (`game.py`): `{"do":"play"}` runs a see → decide → hold-keys loop with one-line decisions on a
  640 px frame; the next decision is requested while the current hold runs.

## Session context

`TaskWindow` keeps up to three recent user rounds with primary screen frames. On overflow, two rounds are folded together. The original task, ordered user corrections, a rolling buffer of 12 step-result summaries (up to 320 characters each) and the latest planner checklist, when present, guide the next round. The freshest screen remains available. App-preview images, text and total provider tokens have separate sizes. Three frames is not a token budget.

`SessionMemory` removes images when a task ends. Only the newest task keeps its compact turns. Up to 30 earlier requests remain available as cached summaries, rotated in blocks of ten. Full earlier user requests stay in the bounded in-memory list for the cross-task typing check. Old plans and screen images are not replayed. Long-term facts in `~/.opendive/memory.md` and per-app hints are separate.

A pending checklist normally stays relevant for 30 minutes. Explicit “continue”, “resume” or “продолжи” can recover the last unfinished checklist, original goal and corrections in the same known app for up to eight hours after its last update. A different checklist can replace it. A matching app can contain several documents. Check the target. Restarting the harness discards this session.

From the repository root, run `harness/.venv/bin/python scripts/profile-session.py` after setup. It profiles 1,440 short requests and a separate 720-round task with synthetic screens, a fake clock and a scripted planner. No external model or desktop is used. It overrides task limits for this test. Six simulated hours do not establish wall-clock reliability. See [setup](SETUP.md#long-sessions) for the actual limits.

## Latency path of one spoken task

| Step | What runs | Typical cost |
|---|---|---|
| user starts talking | app sends `prewarm`: prompt cache write, AX digest + frame prefetch, Dexter session open | hidden behind speech |
| end of utterance | depends on voice engine and language mode | see [voice settings](SETUP.md#fast-voice-tinyasr) |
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
