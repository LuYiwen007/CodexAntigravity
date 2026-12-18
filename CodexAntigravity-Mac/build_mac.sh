#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
[[ "$(uname -s)" == Darwin ]] || { echo '请在 macOS 上打包'; exit 1; }
export PYTHONDONTWRITEBYTECODE=1
export PIP_DISABLE_PIP_VERSION_CHECK=1
export PYINSTALLER_CONFIG_DIR="${BUILD_WORK:-$PWD/build}/pyinstaller-cache"
WORK="${BUILD_WORK:-$PWD/build}"
VENV="${BUILD_VENV:-$WORK/venv}"
mkdir -p "$WORK"
# File Provider can add Finder metadata to .framework directories at creation.
# Build and sign locally before exporting the signed bundle to Documents.
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/CodexAntigravity.XXXXXXXX")"
trap '[[ "$STAGE" == */CodexAntigravity.???????? ]] && /usr/bin/find "$STAGE" -depth -delete' EXIT
if [[ ! -x "$VENV/bin/python" ]]; then
    if [[ -z "${PYTHON:-}" ]]; then
        PYTHON="$(command -v python3.13 || command -v python3)"
    fi
    "$PYTHON" -m venv "$VENV"
fi
PY="$VENV/bin/python"
"$PY" -c 'import sys; assert sys.version_info[:2] >= (3,10), "需要 Python 3.10 或以上"'
"$PY" -m pip install -r requirements.txt
ICON="${APP_ICON:-$PWD/assets/AppIcon.icns}"
if [[ ! -f "$ICON" ]]; then
  echo "未指定自定义图标，使用 PyInstaller 默认图标"
  ICON=NONE
fi
"$PY" -m PyInstaller --noconfirm --windowed --onedir --name CodexAntigravity \
    --specpath "$WORK" --workpath "$WORK/pyi" --distpath "$STAGE/package" \
    --osx-bundle-identifier local.codexantigravity.orchestrator --icon "$ICON" \
    --paths "$PWD/src" --add-data "$PWD/src/web:src/web" \
    --add-data "$PWD/config/providers.default.yaml:config" \
    --hidden-import webview.platforms.cocoa --exclude-module tkinter --exclude-module pytest \
    --exclude-module PyQt5 --exclude-module PyQt6 --exclude-module PySide6 --exclude-module cefpython3 \
    "$PWD/src/main.py"
APP="$STAGE/package/CodexAntigravity.app"
# The bootloader uses @rpath/Python. Export it as a standalone library so
# file providers cannot add Finder metadata to a nested .framework bundle.
fw="$APP/Contents/Frameworks"
res="$APP/Contents/Resources"
if [[ -L "$fw/Python" && -L "$res/Python.framework" && -f "$fw/Python.framework/Python" ]]; then
    cp -L "$fw/Python" "$STAGE/Python"
    mv "$fw/Python.framework" "$STAGE/Original.framework"
    mv "$fw/Python" "$STAGE/old-python-link"
    mv "$res/Python.framework" "$STAGE/old-framework-link"
    mv "$res/Python" "$STAGE/old-resource-link"
    mv "$STAGE/Python" "$fw/Python"
    ln -s ../Frameworks/Python "$res/Python"
fi
/usr/bin/plutil -replace CFBundleShortVersionString -string 1.2.1 "$APP/Contents/Info.plist"
/usr/bin/plutil -replace CFBundleDisplayName -string 'Codex × Antigravity' "$APP/Contents/Info.plist"
/usr/bin/codesign --force --deep --sign - "$APP"
/usr/bin/codesign --verify --deep --strict "$APP"
mkdir -p dist
if [[ -e dist/CodexAntigravity.app ]]; then
    /usr/bin/ditto -c -k --keepParent --norsrc dist/CodexAntigravity.app "$WORK/previous-$(date +%s).zip"
    mv dist/CodexAntigravity.app "$STAGE/previous"
fi
if ! /usr/bin/ditto --noextattr --norsrc "$APP" dist/CodexAntigravity.app ||
   ! /usr/bin/codesign --verify --deep dist/CodexAntigravity.app; then
    if [[ -e dist/CodexAntigravity.app ]]; then mv dist/CodexAntigravity.app "$STAGE/failed"; fi
    if [[ -d "$STAGE/previous" ]]; then mv "$STAGE/previous" dist/CodexAntigravity.app; fi
    exit 1
fi
/usr/bin/ditto -c -k --keepParent --norsrc "$APP" dist/CodexAntigravity.zip
echo "已生成 $PWD/dist/CodexAntigravity.app"
