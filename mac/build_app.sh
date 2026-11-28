#!/bin/sh
# Builds "The Vigil.app" from main.swift and copies it to ~/Applications.
# Needs only Apple's command-line developer tools (swiftc, iconutil, codesign).
#
#   sh mac/build_app.sh
set -e
cd "$(dirname "$0")"
APP="build/The Vigil.app"

rm -rf build
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources" build/AppIcon.iconset

echo "Compiling..."
xcrun swiftc -O -swift-version 5 -o "$APP/Contents/MacOS/TheVigil" main.swift \
  -framework Cocoa -framework WebKit
cp Info.plist "$APP/Contents/Info.plist"
cp chat.html "$APP/Contents/Resources/chat.html"   # the Ask Claude card's page

echo "Drawing the icon..."
/usr/bin/env python3 -I - <<'EOF'
import importlib.util, pathlib
spec = importlib.util.spec_from_file_location("icons", pathlib.Path("../tools/make_icons.py").resolve())
icons = importlib.util.module_from_spec(spec); spec.loader.exec_module(icons)
out = pathlib.Path("build/AppIcon.iconset")
for size in (16, 32, 128, 256, 512):
    (out / f"icon_{size}x{size}.png").write_bytes(icons.png(size))
    (out / f"icon_{size}x{size}@2x.png").write_bytes(icons.png(size * 2))
EOF
iconutil -c icns build/AppIcon.iconset -o "$APP/Contents/Resources/AppIcon.icns"

# Signed for this Mac only; Apple-silicon Macs will not open an unsigned app.
# With the self-signed "The Vigil Local Signing" certificate (made once in
# Keychain Access; see README) every build has the same identity, so the
# keychain keeps trusting the app. Without it the app is signed ad hoc ("-"),
# which macOS treats as a new app after every rebuild.
IDENTITY="The Vigil Local Signing"
if security find-certificate -c "$IDENTITY" >/dev/null 2>&1; then
  codesign --force --sign "$IDENTITY" "$APP"
else
  echo "No \"$IDENTITY\" certificate: signing ad hoc (the keychain will ask again after this rebuild)."
  codesign --force --sign - "$APP"
fi

mkdir -p "$HOME/Applications"
rm -rf "$HOME/Applications/The Vigil.app"
cp -R "$APP" "$HOME/Applications/"
echo "Installed: $HOME/Applications/The Vigil.app"
