#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_DIR="$ROOT_DIR/声笺.app"
LEGACY_APP_DIR="$ROOT_DIR/B-TQ v2.app"
MACOS_DIR="$APP_DIR/Contents/MacOS"
RES_DIR="$APP_DIR/Contents/Resources"
BIN_PATH="$MACOS_DIR/ShengJianApp"
ICONSET_DIR="$ROOT_DIR/runtime/tmp/AppIcon.iconset"

rm -rf "$APP_DIR" "$LEGACY_APP_DIR" "$ICONSET_DIR"
mkdir -p "$MACOS_DIR" "$RES_DIR" "$(dirname "$ICONSET_DIR")"

# Generate custom macOS AppIcon.icns (声笺 · Folio)
swift "$ROOT_DIR/macos/make_icon.swift" "$ICONSET_DIR"
iconutil -c icns "$ICONSET_DIR" -o "$RES_DIR/AppIcon.icns"
rm -rf "$ICONSET_DIR"

cat > "$APP_DIR/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleExecutable</key>
    <string>ShengJianApp</string>
    <key>CFBundleIdentifier</key>
    <string>com.folio.shengjian.app</string>
    <key>CFBundleName</key>
    <string>声笺</string>
    <key>CFBundleDisplayName</key>
    <string>声笺</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleVersion</key>
    <string>2.0.0</string>
    <key>CFBundleShortVersionString</key>
    <string>2.0.0</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>NSHighResolutionCapable</key>
    <true/>
</dict>
</plist>
EOF

swiftc \
  -O \
  -framework Cocoa \
  -framework WebKit \
  "$ROOT_DIR/macos/MenuBarApp.swift" \
  -o "$BIN_PATH"

chmod +x "$BIN_PATH"
codesign --force --deep --sign - "$APP_DIR" >/dev/null 2>&1 || true

# Install a real .app bundle into /Applications so macOS Launchpad & Spotlight index it
if [ -w "/Applications" ]; then
  rm -rf "/Applications/声笺.app"
  cp -R "$APP_DIR" "/Applications/声笺.app"
  codesign --force --deep --sign - "/Applications/声笺.app" >/dev/null 2>&1 || true
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "/Applications/声笺.app" >/dev/null 2>&1 || true
fi

echo "Built macOS Native App: $APP_DIR"
