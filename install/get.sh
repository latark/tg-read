#!/bin/bash
# Установка и обновление tg-read одной строкой (README, «Установка одной строкой»). Запускает человек в своём Терминале:
#
#   /usr/bin/env -i HOME="$HOME" TERM="$TERM" /bin/bash -c "$(/usr/bin/env -i /usr/bin/curl -qfsSL https://github.com/latark/tg-read/releases/latest/download/get.sh)"
#
# Окно — «Новая команда» → /bin/zsh -f, а env -i отбрасывает его окружение, и у загрузки тоже: профили оболочки (~/.zshrc) и переменные
# вроде CURL_CA_BUNDLE задаёт любая программа, и подменённая команда получила бы пароль администратора.
# 1) служба — под root, ставит install.py: коммит и хеши он берёт с GitHub сам и спрашивает «y»; 2) вход в Telegram; 3) приложение
# собирается здесь же, поэтому macOS не считает его скачанным. Тело — в функции: недокачанный скрипт ничего не выполнит.
set -euo pipefail

say() { printf '\n== %s\n' "$*"; }
stop() { printf '\n%s\n' "$*" >&2; exit 1; }

# Тег последнего выпуска: GitHub отвечает на /releases/latest переадресацией на его страницу
latest_tag() {
  local to
  to=$(/usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/curl -q --proto '=https' --tlsv1.2 -fsS -o /dev/null -w '%{redirect_url}' "$1/releases/latest") || return 1
  to=${to##*/tag/}
  [[ $to =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || return 1
  echo "$to"
}

# Приложение TG-Read, а не чужая программа с тем же именем
ours() {
  [ ! -L "$1" ] && [ "$(/usr/bin/plutil -extract CFBundleIdentifier raw -o - "$1/Contents/Info.plist" 2>/dev/null)" = local.tg-read.bar ]
}

absent() { [ ! -e "$1" ] && [ ! -L "$1" ]; }

# Ссылка $1, которую оставил keep_path: ведёт ровно на общую копию $2 (самой копии может уже не быть)
linked() { [ -L "$1" ] && [ "$(/usr/bin/readlink "$1")" = "$2" ]; }

# Куда поставить приложение: в общую папку «Программы» ($1), а если туда нельзя — в свою ($2). Нашу ссылку в своей папке заменит build-app.sh
app_dir() {
  local app=$1/TG-Read.app own=$2/TG-Read.app
  if [ -w "$1" ] && { absent "$app" || { ours "$app" && [ -w "$app" ]; }; }; then echo "$1"; return; fi
  if absent "$own" || ours "$own" || linked "$own" "$app"; then echo "$2"; return; fi
  return 1
}

# Прежние версии ставились в папку пользователя, и настройки ассистентов ведут внутрь той копии. Вместо неё ($1) — ссылка на новую ($2);
# прежняя уходит во временную папку $3. Чужое не трогаем, а не было копии — не нужна и ссылка. -ef: своя папка бывает ссылкой на общую
keep_path() {
  if ! ours "$1" || [ "$1" -ef "$2" ]; then return 0; fi
  /bin/mv -- "$1" "$3/prev.app" || return 1
  /bin/ln -s -- "$2" "$1" || { /bin/mv -- "$3/prev.app" "$1"; return 1; }
}

main() {
  export PATH=/usr/bin:/bin:/usr/sbin:/sbin LANG=en_US.UTF-8
  TMPDIR=$(/usr/bin/getconf DARWIN_USER_TEMP_DIR) && export TMPDIR
  local clt=/Library/Developer/CommandLineTools url=https://github.com/latark/tg-read tag py work installer uv p answer apps old=$HOME/Applications
  py=$clt/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3
  [ -t 0 ] && [ -t 1 ] || stop "Запустите эту строку сами, в приложении «Терминал»."
  [ "$(/usr/bin/id -u)" != 0 ] || stop "Без sudo: пароль администратора установщик спросит сам."
  [ "$(/usr/bin/uname -s)" = Darwin ] || stop "Эта установка — для Mac."
  [ "$(/usr/bin/sw_vers -productVersion | /usr/bin/cut -d. -f1)" -ge 14 ] || stop "Нужна macOS 14 или новее."
  if [ ! -x "$py" ]; then
    /usr/bin/xcode-select --install 2>/dev/null || true
    stop "Нужны инструменты Apple (Command Line Tools). Нажмите «Установить» в окне macOS, дождитесь конца и повторите строку."
  fi

  uv=
  for p in "$HOME/.local/bin/uv" /opt/homebrew/bin/uv /usr/local/bin/uv "$HOME/.cargo/bin/uv"; do
    [ ! -x "$p" ] || { uv=$p; break; }
  done
  if [ -z "$uv" ]; then
    read -r -p "Нужна программа uv: она запускает tg-read. Поставить с astral.sh? [Y/n] " answer
    case $answer in n*|N*|н*|Н*) stop "Поставьте uv сами (https://docs.astral.sh/uv) и повторите строку." ;; esac
    /usr/bin/curl -q --proto '=https' --tlsv1.2 -fsSL https://astral.sh/uv/install.sh | /bin/sh
  fi

  work=$(/usr/bin/mktemp -d "${TMPDIR:-/tmp}/tg-read-get.XXXXXX")
  # shellcheck disable=SC2064  # путь нужен сейчас: после выхода из функции переменной уже нет
  trap "/bin/rm -r -f -- '$work'" EXIT
  say "Загрузка tg-read с GitHub"
  tag=$(latest_tag "$url") || stop "GitHub не назвал последний выпуск: проверьте сеть."
  # Код для root — с GitHub сразу в переменную: файл в своей папке другая программа успела бы подменить
  installer=$(/usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/curl -q --proto '=https' --tlsv1.2 -fsSL "$url/releases/download/$tag/install.py") \
    || stop "GitHub не отдал установщик: проверьте сеть."
  /usr/bin/env -i HOME="$HOME" PATH=/usr/bin:/bin GIT_TERMINAL_PROMPT=0 GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null \
    $clt/usr/bin/git -c core.hooksPath=/dev/null clone --quiet --depth 1 --branch "$tag" "$url.git" "$work/src" || stop "GitHub не отдал tg-read: проверьте сеть."

  say "Служба tg-read. Введите пароль администратора: служба ставится так, чтобы другие программы не могли её подменить"
  # -k: пароль не запоминается, и программы, которые запустятся ниже, без него под root не попадут
  /usr/bin/env -i HOME="$HOME" TERM="${TERM:-xterm}" PATH=/usr/bin:/bin /usr/bin/sudo -k "$py" -I -c "$installer" install --latest

  say "Вход в Telegram"
  /usr/local/opt/tg-readd/bin/tg-readd setup || echo "Вход не закончен. Его можно повторить из приложения TG-Read."

  say "Приложение для строки меню (сборка — около минуты)"
  apps=$(app_dir /Applications "$old") || stop "Служба работает. Приложение не поставлено: в папке $old уже есть другая программа TG-Read."
  if /usr/bin/env -i HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" PATH=/usr/bin:/bin:/usr/sbin:/sbin "$work/src/app/mac/scripts/build-app.sh" "$apps" >"$work/build.log" 2>&1; then
    # Открытое приложение прежней версии: закрыть, иначе open только покажет его
    if /usr/bin/pkill -x -U "$(/usr/bin/id -u)" TgReadBar; then
      for p in 1 2 3 4 5 6 7 8 9 10; do /usr/bin/pgrep -x -U "$(/usr/bin/id -u)" TgReadBar >/dev/null || break; /bin/sleep 0.3; done
    fi
    if [ "$apps" != "$old" ]; then
      keep_path "$old/TG-Read.app" "$apps/TG-Read.app" "$work" || echo "Прежняя копия осталась в папке $old: заменить её ссылкой не получилось."
    fi
    /usr/bin/open "$apps/TG-Read.app"
    echo "Готово. Значок TG-Read — в строке меню; в его окне подключите свою модель."
  else
    /usr/bin/tail -n 15 "$work/build.log" >&2
    stop "Служба работает, а приложение не собралось. Обновите Command Line Tools (Настройки → Основные → Обновление ПО) и повторите строку."
  fi
}

main "$@"
