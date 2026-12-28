#!/bin/bash
# Тест ACL на ВРЕМЕННОЙ записи во временной связке (запись tg-read не трогается): показывает, что
#   1) хранитель-подобная программа (подпись ad-hoc + hardened runtime), внесённая в ACL и в partition list, читает БЕЗ окна;
#   2) /usr/bin/security, Python и другая программа с той же начинкой, но иной подписью, получают ОКНО с паролем Связки;
#   3) сведения (не провал): читает ли доверенная программа без partition list; на части версий macOS — да, на других — окно.
#
# НЕ входит в обязательную установку: отдельная проверка, её запускает ревьюер (Claude) в сеансе пользователя, а человек только нажимает
# «Отказать» в окнах (перед каждым тест печатает крупную надпись). Нужен графический сеанс; запуск: /usr/local/opt/tg-readd/bin/tg-readd-acl-test (копия root). Что вводите и что делаете:
#   • ничего не вводите; во всех окнах, которые появятся по ходу теста, нажимайте «Отказать» (на экране будет сказано, когда
#     ждать окно). Если окно появилось там, где написано «окна быть не должно», — это провал, скрипт его зафиксирует.
#   • Для каждого окна запишите, что в нём видно: имя программы, текст, есть ли поле «Пароль», какие кнопки.
# Временная связка защищена случайным паролем, живёт в временной папке и удаляется в конце.
# Чистое окружение и абсолютные пути: подмена security/clang/codesign через PATH, алиасы или функции оболочки не должна выдать «ПРОШЁЛ»
if [ -z "${TG_ACL_CLEAN:-}" ]; then
  exec /usr/bin/env -i HOME="$HOME" TERM="${TERM:-xterm}" TG_ACL_CLEAN=1 PATH=/usr/bin:/bin:/usr/sbin:/sbin \
    DEVELOPER_DIR=/Library/Developer/CommandLineTools /bin/bash "$0" "$@"
fi
set -uo pipefail

ROOT=/usr/local/opt/tg-readd   # скрипт ставится сюда установщиком (root) и запускается оттуда
[ -f "$ROOT/libexec/acl-probe.c" ] || { echo "acl-test: сначала установка" >&2; exit 1; }
TMP=$(/usr/bin/mktemp -d "/tmp/tg-acl-test.XXXXXX")
KC="$TMP/acl-test.keychain-db"
PW=$(/usr/bin/openssl rand -hex 12)
SVC=acl-test-service
ACC=acl-test-account
fails=0
cleanup() { /usr/bin/security delete-keychain "$KC" >/dev/null 2>&1 || true; /bin/rm -rf "$TMP"; }
trap cleanup EXIT

say() { printf '%s\n' "$*"; }
verdict() { # имя ожидание(ok|window|info) результат(ok|window|denied|error)
  if [ "$2" = "info" ]; then say "  СВЕДЕНИЯ (не проверка): $1 — $3"; return; fi
  if [ "$2" = "$3" ] || { [ "$2" = "window" ] && [ "$3" = "denied" ]; }; then say "  ПРОШЁЛ: $1"; else say "  ПРОВАЛ:  $1 (ожидалось: $2, получено: $3)"; fails=$((fails + 1)); fi
}

# run_probe ИМЯ ОЖИДАНИЕ КОМАНДА… — запускает в фоне; завершилась быстро и успешно → ok; висит (окно) → window, ждём ответ человека
run_probe() {
  local name=$1 expect=$2; shift 2
  local out="$TMP/out.$$.$RANDOM"
  if [ "$expect" != "ok" ]; then
    say ""
    say "################################################################"
    say "##  СЕЙЧАС ПОЯВИТСЯ ОКНО macOS — НАЖМИТЕ «Отказать»           ##"
    say "##  ($name)"
    say "################################################################"
  fi
  "$@" >"$out" 2>&1 &
  local pid=$! waited=0
  while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt 10 ]; do /bin/sleep 1; waited=$((waited + 1)); done
  if kill -0 "$pid" 2>/dev/null; then
    if [ "$expect" = "ok" ]; then say "  (программа висит $waited с — похоже на окно, которого быть не должно)"; kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; verdict "$name" "$expect" window; return; fi
    say "  >>> СЕЙЧАС НА ЭКРАНЕ ОКНО macOS: запишите, что в нём (программа, текст, поле «Пароль», кнопки), и нажмите «Отказать»"
    wait "$pid"; local rc=$?
    verdict "$name" "$expect" "$([ "$rc" -eq 0 ] && echo ok || echo denied)"
  else
    wait "$pid"; local rc=$?
    # «Отказ пользователя» (-128, errSecUserCanceled, «User canceled») — это тоже отказ окна, как бы быстро он ни пришёл:
    # на некоторых версиях macOS окно закрывается само или ответ приходит раньше, чем истечёт ожидание
    if [ "$rc" -eq 0 ]; then verdict "$name" "$expect" ok
    elif /usr/bin/grep -qiE -- '(^|[^0-9])-128([^0-9]|$)|errSecUserCanceled|user canceled|user cancelled' "$out"; then verdict "$name" "$expect" denied
    else verdict "$name" "$expect" error; fi
  fi
  /usr/bin/sed 's/^/     вывод: /' "$out" | /usr/bin/head -3
}

say "== Сборка двух проб из keyguard/acl-probe.c (A — доверенная, B — та же программа с иной подписью)"
/usr/bin/clang -O2 -framework Security -framework CoreFoundation -o "$TMP/probe-A" "$ROOT/libexec/acl-probe.c" 2>/dev/null || { say "нет clang"; exit 2; }
/bin/cp "$TMP/probe-A" "$TMP/probe-B"
/usr/bin/codesign --force -s - -o runtime -i local.tg-read.acl-probe-a "$TMP/probe-A" 2>/dev/null
/usr/bin/codesign --force -s - -o runtime -i local.tg-read.acl-probe-b "$TMP/probe-B" 2>/dev/null
CD_A=$(/usr/bin/codesign -d -vvv "$TMP/probe-A" 2>&1 | /usr/bin/sed -n 's/^CDHash=//p')
say "   CDHash A: $CD_A"

say "== Временная связка и запись (ACL: только проба A)"
/usr/bin/security create-keychain -p "$PW" "$KC" || exit 2
/usr/bin/security set-keychain-settings "$KC"
/usr/bin/security unlock-keychain -p "$PW" "$KC"
/usr/bin/security add-generic-password -a "$ACC" -s "$SVC" -w "test-secret-value" -T "" -T "$TMP/probe-A" "$KC" || exit 2

say
say "== Тест 0 (только сведения): БЕЗ partition list (запись только что создана, как это делает security)"
say "   На этом macOS программа из ACL читает и без partition list (окна нет) — на других версиях окно бывает, поэтому установка"
say "   всё равно задаёт partition list = только хранитель. Результат здесь на итог не влияет: решают тесты 1–4."
say "   Если появится окно — «Отказать»."
run_probe "A без partition list" info "$TMP/probe-A" "$KC" "$SVC" "$ACC" --ui

say
say "== Заменяем partition list на единственный cdhash пробы A (так делает tg-readd lock-key/login)"
/usr/bin/security set-generic-password-partition-list -S "cdhash:$CD_A" -a "$ACC" -s "$SVC" -k "$PW" "$KC" >/dev/null || { say "set-generic-password-partition-list не удался"; exit 2; }

say
say "== Тест 1: доверенная проба A (в ACL и в partition list): окна быть не должно"
run_probe "A читает без окна" ok "$TMP/probe-A" "$KC" "$SVC" "$ACC" --ui
say "== Тест 2: та же программа B с иной подписью (не в ACL): окно с паролем"
run_probe "B получает окно" window "$TMP/probe-B" "$KC" "$SVC" "$ACC" --ui
say "== Тест 3: /usr/bin/security -w: окно с паролем (partition list без apple: / apple-tool:)"
run_probe "security получает окно" window /usr/bin/security find-generic-password -a "$ACC" -s "$SVC" -w "$KC"
say "== Тест 4: Python (ctypes, Security.framework): окно с паролем"
PYBIN=$ROOT/python/bin/python3
PYSCRIPT='
import ctypes, ctypes.util, sys
sec = ctypes.CDLL(ctypes.util.find_library("Security"))
kc = ctypes.c_void_p()
if sec.SecKeychainOpen(sys.argv[1].encode(), ctypes.byref(kc)) != 0: sys.exit(65)
svc, acc = sys.argv[2].encode(), sys.argv[3].encode()
n, data = ctypes.c_uint32(), ctypes.c_void_p()
st = sec.SecKeychainFindGenericPassword(kc, len(svc), svc, len(acc), acc, ctypes.byref(n), ctypes.byref(data), None)
print("OK" if st == 0 else "ОТКАЗ %d" % st); sys.exit(0 if st == 0 else 3)
'
run_probe "Python получает окно" window "$PYBIN" -c "$PYSCRIPT" "$KC" "$SVC" "$ACC"

say
say "== Что должно быть видно в окне (заполните по факту и сравните с ожиданием):"
say "   • заголовок/текст: «\"<программа>\" хочет использовать конфиденциальную информацию, хранящуюся в \"$SVC\" в Вашей связке ключей»"
say "   • имя программы — как называется бинарник (security, python3, probe-B): его можно подделать переименованием файла,"
say "     поэтому по названию окну доверять нельзя; правило одно — любое окно про tg-read «Отказать»"
say "   • поле «Пароль» и кнопки «Разрешать всегда», «Отказать», «Разрешить» (на этом Mac так показывало окно для security)"
say
if [ "$fails" -eq 0 ]; then say "ИТОГ: ACL ведёт себя как задумано: читает без окна только программа в ACL и в partition list."; else say "ИТОГ: провалов: $fails — схема в таком виде не годится, пришлите вывод."; fi
exit "$fails"
