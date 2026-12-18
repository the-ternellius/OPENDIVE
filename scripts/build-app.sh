#!/bin/zsh
# Builds build/OPENDIVE.app (release, ad-hoc signed) from app/ and points it at harness/.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$ROOT/build/OPENDIVE.app"
WORK="$ROOT/build/work"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/harness/pyproject.toml" | head -1)"
[[ -n "$VERSION" ]] || { echo "Missing project version" >&2; exit 1; }

cd "$ROOT/app"
swift build -c release
BIN="$ROOT/app/.build/release/OPENDIVE"

if [[ -d "$APP" && "$APP" == "$ROOT/build/OPENDIVE.app" ]]; then
  rm -r "$APP"
fi
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources" "$WORK"
cp "$BIN" "$APP/Contents/MacOS/OPENDIVE"

# The sea used in installer artwork (app/Shaders/DeepSea.metal). With Xcode's Metal toolchain the shader is compiled here and
# the prebuilt copy in app/Resources is refreshed; without it (`xcodebuild -downloadComponent MetalToolchain` adds
# it) the prebuilt one is used.
SHADER="$ROOT/app/Shaders/DeepSea.metal"
PREBUILT="$ROOT/app/Resources/DeepSea.metallib"
if [[ ! -f "$PREBUILT" || "$SHADER" -nt "$PREBUILT" ]] && xcrun -f metal > /dev/null 2>&1; then
  xcrun metal -c "$SHADER" -o "$WORK/DeepSea.air" && xcrun metallib "$WORK/DeepSea.air" -o "$PREBUILT"
fi
if [[ -f "$PREBUILT" ]]; then cp "$PREBUILT" "$APP/Contents/Resources/DeepSea.metallib"; fi

# Icon: Peep, rendered by the app itself
"$BIN" --snapshot "$WORK/snapshots" > /dev/null
ICONSET="$WORK/AppIcon.iconset"
mkdir -p "$ICONSET"
for size in 16 32 128 256 512; do
  sips -z $size $size "$WORK/snapshots/app-icon.png" --out "$ICONSET/icon_${size}x${size}.png" > /dev/null
  sips -z $((size * 2)) $((size * 2)) "$WORK/snapshots/app-icon.png" --out "$ICONSET/icon_${size}x${size}@2x.png" > /dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"

# Setup's demo clips (app/Resources/onboarding/*.mp4), when they are there
if [[ -d "$ROOT/app/Resources/onboarding" ]]; then
  mkdir -p "$APP/Contents/Resources/onboarding"
  cp "$ROOT/app/Resources/onboarding/"*.mp4 "$APP/Contents/Resources/onboarding/" 2>/dev/null || true
fi

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>dev.opendive.app</string>
  <key>CFBundleName</key><string>OpenPeeP</string>
  <key>CFBundleDisplayName</key><string>OpenPeeP</string>
  <key>CFBundleExecutable</key><string>OPENDIVE</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>3</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSCameraUsageDescription</key><string>Take one photo when you press Capture. You can preview it before sharing it with a model.</string>
  <key>NSMicrophoneUsageDescription</key><string>Peep listens to your voice instructions while it is open.</string>
  <key>NSSpeechRecognitionUsageDescription</key><string>Peep turns your voice into instructions, on this Mac.</string>
  <key>OPENDIVEHarnessPath</key><string>$ROOT/harness</string>
</dict>
</plist>
PLIST

# Signing: a real identity keeps macOS privacy permissions (Screen Recording, Accessibility) across rebuilds,
# because they are tied to the signature. Ad-hoc signatures change with every build.
# Override with OPENDIVE_SIGN_IDENTITY="<name or SHA-1>"; "-" forces ad-hoc.
IDENTITY="${OPENDIVE_SIGN_IDENTITY:-}"
if [[ -z "$IDENTITY" ]]; then
  IDENTITY="$(security find-identity -v -p codesigning 2>/dev/null | awk '/Apple Development/ {print $2; exit}')"
fi
if [[ -n "$IDENTITY" && "$IDENTITY" != "-" ]]; then
  codesign --force --deep --timestamp=none --identifier dev.opendive.app --sign "$IDENTITY" "$APP" > /dev/null
  echo "Signed with the Apple Development identity"
else
  codesign --force --deep --sign - "$APP" > /dev/null
  echo "Signed ad-hoc (permissions will need re-granting after each rebuild)"
fi
echo "Built $APP"
