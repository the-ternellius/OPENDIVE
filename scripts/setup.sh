#!/bin/zsh
# One-time setup: harness deps + the app bundle.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

command -v uv > /dev/null || { echo "Install uv first: curl -LsSf https://astral.sh/uv/install.sh | sh"; exit 1; }
command -v swift > /dev/null || { echo "Install Xcode or the Command Line Tools first: xcode-select --install"; exit 1; }

echo "→ harness"
(cd "$ROOT/harness" && uv sync --python 3.13)

echo "→ app"
"$ROOT/scripts/build-app.sh"
echo "→ fast speech recognizer (tinyasr)"
if command -v cargo > /dev/null; then
  "$ROOT/scripts/setup-asr.sh" || echo "   skipped: setup-asr.sh failed; OPENDIVE will use Apple's recognizer"
else
  echo "   skipped: install Rust (https://rustup.rs) and run scripts/setup-asr.sh for faster, multilingual voice"
fi

mkdir -p "$HOME/.opendive"
if [[ ! -f "$HOME/.opendive/env" ]]; then
  cat > "$HOME/.opendive/env" <<'ENV'
# OPENDIVE settings (real environment variables win over this file)
# Planner: anthropic (default, `ant auth login` or ANTHROPIC_API_KEY) or openai (any OpenAI-compatible server)
# OPENDIVE_PROVIDER=anthropic
# OPENDIVE_MODEL=claude-opus-5-5
# ANTHROPIC_API_KEY=...
# Fastest hosted planner found (OpenAI-compatible; check the exact model id in the Cerebras docs):
# OPENDIVE_PROVIDER=openai
# OPENDIVE_BASE_URL=https://api.cerebras.ai/v1
# OPENDIVE_API_KEY=...
# OPENDIVE_MODEL=<Qwen3.8-27B model id>
# OPENDIVE_REASONING_EFFORT=none
# Local ollama instead:
# OPENDIVE_PROVIDER=openai
# OPENDIVE_MODEL=qwen3:8b
# Dexter-1 server (MLX on this Mac by default; a 4090 box is much faster):
# OPENDIVE_DEXTER_URL=ws://127.0.0.1:8765/ws
ENV
fi

cat <<NEXT

Done. Next:
  1. Planner credentials:   ant auth login        (or put ANTHROPIC_API_KEY in ~/.opendive/env)
  2. Dexter-1 hand:         cd harness && uv run opendive dexter-server
                            (first start downloads the server and weights; or point OPENDIVE_DEXTER_URL at a GPU)
  3. Start:                 open build/OPENDIVE.app
     Allow OPENDIVE in System Settings → Privacy & Security: Accessibility, Screen & System Audio Recording,
     Microphone, Speech Recognition.
  Try the UI with no model and no screen actions:  cd harness && uv run opendive serve --demo  then open the app.
NEXT
