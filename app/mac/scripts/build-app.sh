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

# Поставить приложение $1 в папку $2. Прежнее (или ссылка на его месте) удаляется, только когда новое уже стоит; сбой — возвращается
place() {
  local app="$2/TG-Read.app" stage
  mkdir -p "$2" || return 1
  stage="$(mktemp -d "$2/.tg-read.XXXXXX")" || return 1
  if mv "$1" "$stage/new.app"; then  # сначала на тот же диск: дальше — только переименования
    if { [ ! -e "$app" ] && [ ! -L "$app" ]; } || mv "$app" "$stage/old.app"; then
      if mv "$stage/new.app" "$app"; then rm -r -f -- "$stage" || true; return 0; fi
      if [ -e "$stage/old.app" ] || [ -L "$stage/old.app" ]; then
        mv "$stage/old.app" "$app" || { echo "Прежнее приложение осталось в $stage/old.app" >&2; return 1; }
      fi
    fi
  fi
  rm -r -f -- "$stage" || true
  echo "Не получилось поставить приложение в $2; прежнее на месте" >&2
  return 1
}

# Command Line Tools, а не Xcode: у людей стоят только они, и сборка должна проходить без остального
export DEVELOPER_DIR=/Library/Developer/CommandLineTools
sha="$(git -C "$repo" rev-parse HEAD)"
client=(tg_read.py tg_read.py.lock tg_read_mcp.py tg_read_mcp.py.lock tg_voice.py tg_voice.py.lock tg_connect.py skills agents)
git -C "$repo" archive "$sha" -- app/mac "${client[@]}" | tar -x -C "$work"
src="$work/app/mac"
swift build --package-path "$src" -c release --product TgReadBar >&2
bin="$(swift build --package-path "$src" -c release --show-bin-path)"

app="$work/TG-Read.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources/client"
cp "$bin/TgReadBar" "$app/Contents/MacOS/"
cp "$src/Resources/Info.plist" "$app/Contents/"
for f in "${client[@]}"; do cp -R "$work/$f" "$app/Contents/Resources/client/"; done
plutil -replace CFBundleVersion -string "${sha:0:12}" "$app/Contents/Info.plist"
swift "$src/scripts/make-icon.swift" "$src/Resources/AppIcon.svg" "$work/AppIcon.iconset" >&2
iconutil -c icns "$work/AppIcon.iconset" -o "$app/Contents/Resources/AppIcon.icns"
codesign --force --options runtime --timestamp=none --sign - "$app" >&2
codesign --verify --strict "$app" >&2

place "$app" "$out"
echo "$out/TG-Read.app"
