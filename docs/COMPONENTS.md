# Components that can make OpenPeeP faster (survey, 2026-12-14)

A ranked shortlist from a web survey. Numbers marked (vendor) are self-reported; "unverified" means only a
secondary source was found. Check licenses before shipping anything.

## The speed target

Skydive's Fastest tier clicks about 300 times a minute, so **~200 ms per action** is the target for the hands loop
([TechCrunch](https://techcrunch.com/2026/12/14/openais-skydive-offers-high-speed-voice-controlled-computer-use/)).
Dexter-1 predicts every ~133 ms on a 4090, but MLX on a Mac is 700 ms+ per round trip
([Dexter README](https://github.com/Steelman-Labs/dexter)). Its step is a single forward pass dominated by prefill
(visual tokens), so quantization alone does not fix it: a 3-bit WebGPU build still takes ~505 ms per step on an M2 Max
([WaveCut/Dexterity](https://huggingface.co/WaveCut/Dexterity)). Realistic options: a remote GPU, or fewer / cached
visual tokens.

## 1. Fast planners (plug into OpenPeeP's `openai` or `anthropic` provider)

| Option | Why | Notes |
|---|---|---|
| **Cerebras + Qwen3.8-27B** | ~1,850 tok/s, image input, tool calling, JSON schema; OSWorld-Verified 84.3 (vendor) | Reasoning is on by default: set `OPENDIVE_REASONING_EFFORT=none`. [models](https://inference-docs.cerebras.ai/models/overview), [card](https://huggingface.co/Qwen/Qwen3.8-27B) |
| Groq + Qwen3.8-27B | ~450 tok/s (preview) | [Groq models](https://console.groq.com/docs/models) |
| Cerebras gpt-oss-120b | ~3,000 tok/s, text only (feed it the AX digest, `OPENDIVE_VISION=0`) | first answer token 1.52 s at high reasoning ([Artificial Analysis](https://artificialanalysis.ai/models/gpt-oss-120b/providers)) |
| Claude Opus 5.5 fast mode (default Fastest tier) | up to 2.5x output tok/s; no TTFT gain | [fast mode](https://platform.claude.com/docs/en/build-with-claude/fast-mode.md); message threads (beta) cut TTFT in long loops |

## 2. Small local models

| Model | Use in OpenPeeP | Numbers / license |
|---|---|---|
| **Holo3.1 0.8B / 4B** (H Company) | one-shot click-point grounder when AX fails and a drag/VLA is not needed; Dexter-1 is fine-tuned from the 0.8B | Apache-2.0; MLX and Ollama builds exist ([0.8B](https://huggingface.co/Hcompany/Holo-3.1-0.8B), [blog](https://huggingface.co/blog/hcompany/holo31)) |
| LFM3-VL-2B (Liquid) | grounder plus tool caller under 2B | ScreenSpot-Pro 55.5 (vendor); LFM license, free under $10M revenue ([card](https://huggingface.co/LiquidAI/LFM3-VL-2B)) |
| Qwen3.5-0.8B / 2B | base for fine-tuning your own heads | ScreenSpot-Pro 46.5 / 54.5; Apache-2.0 ([card](https://huggingface.co/Qwen/Qwen3.5-2B)) |
| **FunctionGemma 270M** | fine-tune on OpenPeeP's JSONL actions as an instant local router for trivial commands (beyond the regex reflexes) | fine-tuning lifted Google's Mobile Actions eval from 58% to 85% ([card](https://ai.google.dev/gemma/docs/functiongemma/model_card)) |
| LFM3-1.7B | small tool caller, BFCL v4 71.4 (vendor) | LFM license ([card](https://huggingface.co/LiquidAI/LFM3-1.7B)) |
| OmniParser v2 detector | set-of-marks boxes for canvas / non-AX apps | icon_detect_v3 is MIT ([card](https://huggingface.co/microsoft/omniparser-v2.0)) |

Avoid for a product: UI-Venus (research only), xLAM-2 (non-commercial), GTA1 (weight license unclear).

## 3. Apple on-device

- **SpeechAnalyzer / SpeechTranscriber** (macOS 26): WER 2.1% clean / 4.6% noisy vs 9.0% / 16.3% for
  SFSpeechRecognizer, the API OpenPeeP uses today ([Inscribe benchmark](https://get-inscribe.com/blog/apple-speech-api-benchmark.html)). Best
  zero-dependency upgrade for voice; streaming latency is unpublished, so measure it.
- **Foundation Models framework** (~3B on device): guided generation and tools, good as a local router or screen-text
  summarizer, not as the planner. Prewarm and reuse sessions: schema compilation can take 20 s+ the first time
  ([forum](https://developer.apple.com/forums/thread/791993)). Image input and better tool calling need macOS 27.
- **Vision OCR `.fast`** on changed regions only; benchmark locally.

## 4. Fast speech on Apple Silicon

- STT: **Parakeet TDT 0.6B via FluidAudio** (Swift, CoreML on the Neural Engine, ~190x real time on an M4 Pro, with
  an end-of-utterance model) ([FluidAudio](https://github.com/FluidInference/FluidAudio)); Kyutai STT 1B (~125 ms after
  speech ends with its flush trick, EN/FR) ([Kyutai](https://kyutai.org/stt)).
- TTS: Kyutai Pocket TTS (~200 ms to first audio on CPU, CC-BY-4.0, gated) ([card](https://huggingface.co/kyutai/pocket-tts)); Kokoro-82M.
- Turn-taking: Silero VAD, Smart Turn v3.2, Parakeet EOU ([speech-swift](https://github.com/soniqo/speech-swift)).

## 5. Harness techniques worth copying

1. **AX element-indexed actions with per-PID background delivery**: how Codex computer use works (AX tree as primary
   context). Open implementations: [Cua Driver](https://github.com/trycua/cua) (MIT; SkyLight per-PID clicks,
   focus without raising, Chromium primer click), [mac-cua](https://github.com/hyprcat/mac-cua) (Apache-2.0),
   [Peekaboo](https://github.com/openclaw/Peekaboo) (MIT).
2. **Change gating**: ScreenCaptureKit gives `dirtyRects` per frame; skip VLA/OCR when nothing changed and crop to
   what did ([docs](https://developer.apple.com/documentation/screencapturekit/scstreamframeinfo.md)).
3. **Pre-compiled policy branches (AAPT)**: plan guarded branches while the screen is idle, fire them with a small
   observer without decoding (success in a 650 ms window 0.50 → 0.79) ([paper](https://www.alphaxiv.org/abs/2607.28399.md)).
4. **Trajectory caching / deterministic replay**: Stagehand action cache, Browser Use rerun scripts
   ([Stagehand](https://docs.stagehand.dev/v3/best-practices/caching.md), [Browser Use](https://docs.browser-use.com/cloud/agent/cache-script.md)).
5. **Visual KV / image caching**: vllm-mlx content-hash cache (repeat image query 21.7 s → 0.78 s on an M4 Max)
   ([repo](https://github.com/waybarrios/vllm-mlx)).

## What OpenPeeP already does from this list

Streaming JSONL plans executed line by line, regex reflexes with no model, AX press before VLA, unicode typing,
hot Dexter session, prompt-cache prewarm, speculative planning on partial transcripts, action chunking in the game
loop, and an OpenAI-compatible provider that works with Cerebras / Groq (`OPENDIVE_REASONING_EFFORT`).
