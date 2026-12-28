#!/bin/bash
# Установка и обновление tg-read на Linux одной строкой (README, «Linux»). Запускает человек в своём терминале:
#
#   /usr/bin/env -i HOME="$HOME" TERM="$TERM" /bin/bash -c "$(/usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/curl -q --proto '=https' --tlsv1.2 -fsSL https://github.com/latark/tg-read/releases/latest/download/get-linux.sh)"
#
# 1) служба — под root, ставит install_linux.py: коммит и хеши он берёт с GitHub сам и спрашивает «y»; 2) вход в Telegram; 3) программа для
# чтения и значок — в ~/.local/share/tg-read. Тело — в функции: недокачанный скрипт ничего не выполнит.
set -euo pipefail

say() { printf '\n== %s\n' "$*"; }
stop() { printf '\n%s\n' "$*" >&2; exit 1; }
fetch() { /usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/curl -q --proto '=https' --tlsv1.2 -fsSL "$1"; }

# Пакеты для значка: у каждого дистрибутива свои имена
tray_packages() {
  if [ -x /usr/bin/apt-get ]; then echo "sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1"
  elif [ -x /usr/bin/dnf ]; then echo "sudo dnf install python3-gobject gtk3 libayatana-appindicator-gtk3"
  elif [ -x /usr/bin/pacman ]; then echo "sudo pacman -S python-gobject gtk3 libayatana-appindicator"
  elif [ -x /usr/bin/zypper ]; then echo "sudo zypper install python3-gobject typelib-1_0-Gtk-3_0 typelib-1_0-AyatanaAppIndicator3-0_1"
  else echo "поставьте PyGObject, GTK 3 и AyatanaAppIndicator3"; fi
}

tray() {
  local app=$1 python=/usr/bin/python3 uid old
  uid=$(/usr/bin/id -u)
  /bin/mkdir -p "$HOME/.config/autostart" "$HOME/.local/share/applications"
  printf '[Desktop Entry]\nType=Application\nName=TG-Read\nKeywords=tgread;tg-read;tg read;telegram;телеграм;\nComment=Состояние tg-read и настройка ассистентов\nExec="%s" -I "%s/app/linux/tg_read_tray.py"\nIcon=%s/app/mac/Resources/AppIcon.svg\nTerminal=false\nCategories=Utility;\n' \
    "$python" "$app" "$app" >"$HOME/.local/share/applications/tg-read.desktop"
  /bin/cp "$HOME/.local/share/applications/tg-read.desktop" "$HOME/.config/autostart/tg-read.desktop"
  if ! "$python" -I "$app/app/linux/tg_read_tray.py" --check 2>/dev/null; then
    echo "Значку нужны системные пакеты. Поставьте их и войдите в систему заново:"
    echo "  $(tray_packages)"
    return 0
  fi
  export XDG_RUNTIME_DIR=/run/user/$uid
  # Прежний значок закрыть: иначе останется старая версия
  running() { /usr/bin/pgrep -U "$uid" -f "^$python -I $app/app/linux/tg_read_tray.py"; }
  for old in $(running || true); do kill "$old" 2>/dev/null || true; done
  /bin/sleep 1
  # Менеджер сеанса знает адрес экрана, а у этого окна окружение пустое
  if /usr/bin/systemd-run --user --collect --quiet "$python" -I "$app/app/linux/tg_read_tray.py" 2>/dev/null && /bin/sleep 2 && running >/dev/null; then
    echo "Готово. Значок TG-Read — на панели; там же настройка для вашего ассистента."
  else
    echo "Готово. Значок TG-Read появится после следующего входа в систему."
  fi
}

# Тег последнего выпуска: GitHub отвечает на /releases/latest переадресацией на его страницу
latest_tag() {
  local to
  to=$(/usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/curl -q --proto '=https' --tlsv1.2 -fsS -o /dev/null -w '%{redirect_url}' "$1/releases/latest") || return 1
  to=${to##*/tag/}
  [[ $to =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || return 1
  echo "$to"
}

main() {
  export PATH=/usr/bin:/bin:/usr/sbin:/sbin LANG=C.UTF-8
  local url=https://github.com/latark/tg-read tag
  local home=$HOME/.local/share app=$HOME/.local/share/tg-read uv p answer installer
  [ -t 0 ] && [ -t 1 ] || stop "Запустите эту строку сами, в терминале."
  [ "$(/usr/bin/id -u)" != 0 ] || stop "Без sudo: пароль установщик спросит сам."
  [ "$(uname -s)" = Linux ] || stop "Эта установка — для Linux."
  for p in python3 git curl sudo pgrep; do [ -x "/usr/bin/$p" ] || stop "Нет программы $p: поставьте её из репозитория дистрибутива и повторите строку."; done

  uv=
  for p in "$HOME/.local/bin/uv" /usr/local/bin/uv /usr/bin/uv "$HOME/.cargo/bin/uv"; do [ ! -x "$p" ] || { uv=$p; break; }; done
  if [ -z "$uv" ]; then
    read -r -p "Нужна программа uv: она запускает tg-read. Поставить с astral.sh? [Y/n] " answer
    case $answer in n*|N*|н*|Н*) stop "Поставьте uv сами (https://docs.astral.sh/uv) и повторите строку." ;; esac
    fetch https://astral.sh/uv/install.sh | /bin/sh
  fi

  say "Служба tg-read. Введите пароль: служба ставится так, чтобы другие программы не могли её подменить"
  tag=$(latest_tag "$url") || stop "GitHub не назвал последний выпуск: проверьте сеть."
  # Код для root — с GitHub сразу в переменную: файл в своей папке другая программа успела бы подменить
  installer=$(fetch "$url/releases/download/$tag/install_linux.py") || stop "GitHub не отдал установщик: проверьте сеть."
  /usr/bin/env -i HOME="$HOME" TERM="${TERM:-xterm}" LANG=C.UTF-8 PATH=/usr/bin:/bin /usr/bin/sudo -k /usr/bin/python3 -I -c "$installer" install

  say "Программа для чтения и значок"
  /bin/mkdir -p "$home"
  if [ -e "$app" ] && [ ! -f "$app/tg_read_mcp.py" ]; then stop "Папка $app занята не tg-read: уберите её и повторите строку."; fi
  /bin/rm -r -f -- "$app.new"
  GIT_TERMINAL_PROMPT=0 GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null \
    git -c core.hooksPath=/dev/null clone --quiet --depth 1 --branch "$tag" "$url.git" "$app.new" || stop "GitHub не отдал tg-read: проверьте сеть."
  /bin/rm -r -f -- "$app"
  /bin/mv "$app.new" "$app"

  say "Вход в Telegram"
  /usr/local/opt/tg-readd/bin/tg-readd setup || echo "Вход не закончен. Повторить: /usr/local/opt/tg-readd/bin/tg-readd setup"

  tray "$app"
}

main "$@"
