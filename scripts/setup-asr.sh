#!/usr/bin/env bash
# Builds opendive-asr (the fast on-device speech recognizer, based on tinyasr) and downloads one language pack.
# Everything goes to ~/.opendive/asr. The OPENDIVE app uses it when it is there, and Apple's recognizer otherwise.
#
#   scripts/setup-asr.sh            # the pack for your macOS languages (English + Russian + Ukrainian by default)
#   scripts/setup-asr.sh fr-de      # a specific pack: see https://github.com/dkaraush/tinyasr#models
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TINYASR_REV="25cfa0b2a486b4f72b5fd59fdd8c86367a8870b6"
DEST="$HOME/.opendive/asr"
SRC="$DEST/tinyasr-src"

command -v cargo > /dev/null || { echo "Install Rust first (https://rustup.rs), then run this again."; exit 1; }
command -v clang > /dev/null || { echo "Install the Xcode Command Line Tools first: xcode-select --install"; exit 1; }

pack_for_languages() {
  local langs
  langs="$(defaults read -g AppleLanguages 2> /dev/null | tr -d ' "(),' | cut -d- -f1 | tr '\n' ' ')"
  for lang in $langs; do
    case "$lang" in
      ru | uk) echo "en-ru-uk"; return ;;
      es | it | pt) echo "en-es-it-pt"; return ;;
      fr | de) echo "fr-de"; return ;;
      pl | cs | sk) echo "pl-cs-sk"; return ;;
      tr | az) echo "tr-az"; return ;;
      id | ms) echo "id-ms"; return ;;
      zh | ja | ko | vi | ar | fa | he | el | mn | my | be) echo "$lang"; return ;;
    esac
  done
  echo "en-ru-uk"
}
PACK="${1:-$(pack_for_languages)}"

mkdir -p "$DEST/models"
if [[ ! -d "$SRC/.git" ]]; then
  echo "→ tinyasr source (without its 1.3 GB of models)"
  git clone -q --filter=blob:none --no-checkout https://github.com/dkaraush/tinyasr "$SRC"
fi
git -C "$SRC" fetch -q --depth 1 origin "$TINYASR_REV"
git -C "$SRC" sparse-checkout set --no-cone '/*' '!/models/*'
git -C "$SRC" checkout -q "$TINYASR_REV"

echo "→ build"
(cd "$SRC" && cargo build -q --release --features c-api)
clang -O2 -I"$SRC/include" "$ROOT/asr/opendive_asr.c" "$SRC/target/release/libtinyasr.a" \
  -framework Security -framework CoreFoundation -o "$DEST/opendive-asr"

fetch_model() {
  local name="$1"
  if [[ ! -f "$DEST/models/$name" ]]; then
    echo "→ model $name"
    curl -fsSL "https://raw.githubusercontent.com/dkaraush/tinyasr/$TINYASR_REV/models/$name.gz" | gunzip > "$DEST/models/$name.tmp"
    mv "$DEST/models/$name.tmp" "$DEST/models/$name"
  fi
}
fetch_model "silero_vad.onnx"
fetch_model "$PACK.tzf"
ln -sf "models/$PACK.tzf" "$DEST/model.tzf"
ln -sf "models/silero_vad.onnx" "$DEST/vad.onnx"

echo "Done: $DEST/opendive-asr with the $PACK pack. Restart OPENDIVE to use it."
