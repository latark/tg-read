#!/bin/bash
# Сборка TG-Read.app из последнего коммита (не из рабочей копии). Внутри — и клиент с MCP-сервером: ассистенту нужен один путь.
#
#   app/mac/scripts/build-app.sh [папка для готового приложения]
#
# Подпись — ad hoc: платной подписи Apple нет, поэтому на чужом Mac первый запуск — через «Всё равно открыть».
# Последняя строка вывода — путь к приложению.
set -euo pipefail
repo="$(cd "$(dirname "$0")/../../.." && pwd)"
out="${1:-$repo/app/mac/.build/app.noindex}"  # .noindex: Spotlight не показывает вторую копию приложения
work="$(mktemp -d "${TMPDIR:-/tmp}/tg-read-bar.XXXXXX")"
trap 'rm -r -f -- "$work"' EXIT

# Command Line Tools, а не Xcode: у людей стоят только они, и сборка должна проходить без остального
export DEVELOPER_DIR=/Library/Developer/CommandLineTools
sha="$(git -C "$repo" rev-parse HEAD)"
client=(tg_read.py tg_read.py.lock tg_read_mcp.py tg_read_mcp.py.lock tg_voice.py tg_voice.py.lock)
git -C "$repo" archive "$sha" -- app/mac "${client[@]}" | tar -x -C "$work"
src="$work/app/mac"
swift build --package-path "$src" -c release --product TgReadBar >&2
bin="$(swift build --package-path "$src" -c release --show-bin-path)"

app="$work/TG-Read.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources/client"
cp "$bin/TgReadBar" "$app/Contents/MacOS/"
cp "$src/Resources/Info.plist" "$app/Contents/"
for f in "${client[@]}"; do cp "$work/$f" "$app/Contents/Resources/client/"; done
plutil -replace CFBundleVersion -string "${sha:0:12}" "$app/Contents/Info.plist"
swift "$src/scripts/make-icon.swift" "$src/Resources/AppIcon.svg" "$work/AppIcon.iconset" >&2
iconutil -c icns "$work/AppIcon.iconset" -o "$app/Contents/Resources/AppIcon.icns"
codesign --force --options runtime --timestamp=none --sign - "$app" >&2
codesign --verify --strict "$app" >&2

mkdir -p "$out"
rm -r -f -- "$out/TG-Read.app"
mv "$app" "$out/"
echo "$out/TG-Read.app"
