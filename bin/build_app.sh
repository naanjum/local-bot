#!/usr/bin/env bash
# Build ~/Applications/JARVIS.app from app/ (needs Xcode Command Line Tools: swiftc).
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP="$HOME/Applications/JARVIS.app"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
command -v swiftc >/dev/null || { echo "swiftc not found. Run: xcode-select --install" >&2; exit 1; }

osascript -e 'tell application id "com.localbot.jarvis.app" to quit' >/dev/null 2>&1 || true
sleep 1
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
# The Command Line Tools sometimes ship an SDK newer than the compiler. Try the default
# SDK first, then each installed one, newest first, and use the first that compiles.
built=""
for sdk in "" $(ls -d /Library/Developer/CommandLineTools/SDKs/MacOSX[0-9]*.sdk 2>/dev/null | sort -rV); do
  args=(-O -swift-version 5)
  [ -n "$sdk" ] && args+=(-sdk "$sdk")
  if swiftc "${args[@]}" "$REPO/app/main.swift" -o "$APP/Contents/MacOS/JARVIS" >"$TMP/build.log" 2>&1; then
    built="${sdk:-default}"; break
  fi
done
[ -n "$built" ] || { cat "$TMP/build.log" >&2; echo "could not compile the app with any installed SDK" >&2; exit 1; }
echo "compiled with SDK: $built"
cp "$REPO/app/Info.plist" "$APP/Contents/Info.plist"

# icon
ICON_SDK=""; [ "$built" != "default" ] && ICON_SDK="-sdk $built"
swiftc $ICON_SDK "$REPO/app/icon.swift" -o "$TMP/mkicon" && "$TMP/mkicon" "$TMP/icon.png"
mkdir "$TMP/AppIcon.iconset"
for s in 16 32 64 128 256 512; do
  sips -z $s $s "$TMP/icon.png" --out "$TMP/AppIcon.iconset/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) "$TMP/icon.png" --out "$TMP/AppIcon.iconset/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$TMP/AppIcon.iconset" -o "$APP/Contents/Resources/AppIcon.icns"

codesign --force --sign - --identifier com.localbot.jarvis.app "$APP"
echo "built $APP"
