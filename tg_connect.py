#!/usr/bin/python3 -I
"""Подключить tg-read к приложениям Claude и ChatGPT и к программам в терминале: Claude Code, Codex, Antigravity CLI, Gemini CLI, Kimi Code.
Зовёт и приложение TG-Read, и человек сам.

  tg_connect.py list [--json]   что установлено и что уже подключено
  tg_connect.py add ИМЯ         подключить: claude, desktop (приложение Claude), codex (он же ChatGPT), antigravity, gemini или kimi
  tg_connect.py remove ИМЯ      отключить

Claude Code получает скилл и изолированного читателя (две ссылки в ~/.claude), остальные — MCP-сервер tg_read_mcp.py: читателя у них нет, а
сырые выгрузки основной сессии читать нельзя. Codex, Antigravity CLI и Gemini CLI меняют свои настройки сами, их командой mcp; у Kimi Code
и приложения Claude такой команды нет, и файл правится здесь. У ChatGPT и Codex настройки общие, а сам Codex лежит и внутри ChatGPT.
Чужое под тем же именем не трогается никогда.

Только стандартная библиотека Python 3.9 (/usr/bin/python3). К Telegram, службе и ключу отношения не имеет.
"""

import argparse
import contextlib
import glob
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.realpath(__file__))  # папка tg-read: рядом лежат tg_read_mcp.py, skills/ и agents/
HOME = os.path.expanduser("~")
NAME = "tg-read"
TIMEOUT_S = 300  # выгрузка большого чата идёт минуты
RUN_LIMIT = 60
MODELS = {"claude": "Claude Code", "desktop": "Приложение Claude", "codex": "ChatGPT и Codex", "antigravity": "Antigravity CLI",
          "gemini": "Gemini CLI", "kimi": "Kimi Code"}
STATES = {"connected": "подключён", "available": "не подключён", "conflict": "нужно ваше решение", "missing": "не установлен"}
AFTER = {"desktop": "Закройте Claude полностью (⌘Q) и откройте снова.", "codex": "Перезапустите ChatGPT, а в терминале откройте новый сеанс."}
PROGRAMS = {"antigravity": "agy"}  # у остальных команда зовётся так же, как здесь
CODEX_INSIDE = "ChatGPT.app/Contents/Resources/codex-cli/bin/codex"  # терминальный Codex человек мог и не ставить
LINKS = ("skills/telegram-read", "agents/tg-reader.md")


class Fail(Exception):
    """Не вышло: текст показывается человеку."""


# --- Где стоят программы ---------------------------------------------------------------------------------------


def places():
    """Обычные места программ: у приложения с окном нет PATH терминала, а оболочку пользователя мы не запускаем."""
    nvm = glob.glob(os.path.join(HOME, ".nvm/versions/node/*/bin"))
    nvm.sort(key=lambda p: [int(n) for n in re.findall(r"\d+", p.split("/")[-2])], reverse=True)
    own = (".local/bin", ".claude/local", ".npm-global/bin", ".volta/bin", ".bun/bin", ".kimi-code/bin", ".cargo/bin")
    return [*(os.path.join(HOME, p) for p in own), "/opt/homebrew/bin", "/usr/local/bin", *nvm]


def program(name):
    paths = (os.path.join(p, name) for p in places())
    return next((p for p in paths if os.path.isfile(p) and os.access(p, os.X_OK)), None)


def application(inside):
    """Приложение из общей или своей папки программ (или файл внутри него)."""
    paths = (os.path.join(p, inside) for p in ("/Applications", os.path.join(HOME, "Applications")))
    return next((p for p in paths if os.path.exists(p)), None)


def run(tool, *args):
    """Команда чужой программы. Её вывод не показываем: в нём бывают чужие настройки."""
    path = os.pathsep.join([os.path.dirname(tool), *places(), "/usr/bin", "/bin", "/usr/sbin", "/sbin"])  # codex и gemini ищут node в PATH
    try:
        r = subprocess.run([tool, *args], env={**os.environ, "PATH": path}, cwd=HOME, timeout=RUN_LIMIT, check=False,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def server():
    """Команда MCP-сервера: программа и аргументы."""
    uv = program("uv")
    if uv is None:
        raise Fail("Сначала установите программу uv: brew install uv")
    script = os.path.join(ROOT, "tg_read_mcp.py")
    return uv, ["run", "--quiet", "--no-config", "--directory", ROOT, "--locked", "--script", script]


# --- Файлы настроек --------------------------------------------------------------------------------------------


def folder(variable, default):
    return os.environ.get(variable) or os.path.join(HOME, default)


def read(path):
    """Текст файла с его переводами строк; файла нет — пустая строка."""
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return ""
    except (OSError, UnicodeDecodeError):
        raise Fail(f"Не получилось прочитать {short(path)}. Файл не изменён.") from None


def write(path, text):
    """Заменить файл целиком через временный рядом: права прежние, у нового — только владельцу."""
    path = os.path.realpath(path)  # файл бывает ссылкой на папку с настройками
    tmp = None
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o600
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tg-read-")
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except (OSError, UnicodeEncodeError):  # второе — половина эмодзи («\ud83d») в чужой записи JSON
        if tmp:
            with contextlib.suppress(OSError):
                os.remove(tmp)
        raise Fail(f"Не получилось записать {short(path)}. Файл не изменён.") from None


def short(path):
    return "~" + path[len(HOME):] if path.startswith(HOME + "/") else path


def judge(script, path):
    """Состояние записи по пути её скрипта: нашей считаем ту, что запускает tg_read_mcp.py."""
    if script is None:
        raise Fail(f"В {short(path)} уже есть другой сервер с именем {NAME}. Уберите его, если он не нужен.")
    return "connected" if os.path.isfile(script) else "available"  # файла нет — запись от удалённой копии, её заменит подключение


def json_config(path):
    text = read(path)
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("mcpServers", {}), dict):
        raise Fail(f"Не получилось разобрать {short(path)}. Файл не изменён.")
    return data


def json_state(path):
    servers = json_config(path).get("mcpServers", {})
    if NAME not in servers:
        return "available"
    entry = servers[NAME]
    args = entry.get("args") if isinstance(entry, dict) else None
    found = [a for a in args if isinstance(a, str) and a.endswith("/tg_read_mcp.py")] if isinstance(args, list) else []
    return judge(found[0] if found else None, path)


def json_change(path, edit):
    data = json_config(path)
    before = json.dumps(data)
    edit(data.setdefault("mcpServers", {}))
    if not data["mcpServers"] and "mcpServers" not in json.loads(before):
        return  # убирать нечего
    write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


# --- Claude Code: ссылки ---------------------------------------------------------------------------------------


def claude_links():
    home = folder("CLAUDE_CONFIG_DIR", ".claude")
    return [(os.path.join(home, name), os.path.join(ROOT, name), name) for name in LINKS]


def link_state(link, name):
    """free — места ничто не занимает; ours — ссылка на tg-read (на любую его копию); stale — она же, но копии уже нет; alien — чужое."""
    if not os.path.lexists(link):
        return "free"
    target = os.path.realpath(link)
    if not os.path.islink(link) or not target.endswith("/" + name):
        return "alien"
    if not os.path.exists(target):
        return "stale"
    return "ours" if os.path.isfile(os.path.join(target[:-len(name)], "tg_read.py")) else "alien"


def claude_state():
    states = []
    for link, _, name in claude_links():
        states.append(link_state(link, name))
        if states[-1] == "alien":
            raise Fail(f"{short(link)} уже занят другим файлом. Уберите его, если он не нужен.")
    return "connected" if set(states) == {"ours"} else "available"


def claude_add(_tool):
    server()  # скилл запускает tg_read.py через uv
    try:
        for link, target, name in claude_links():
            state = link_state(link, name)
            if state == "ours":
                continue
            os.makedirs(os.path.dirname(link), exist_ok=True)
            if state == "stale":
                os.remove(link)
            os.symlink(target, link)
    except OSError:
        raise Fail(f"Не получилось создать ссылки в {short(folder('CLAUDE_CONFIG_DIR', '.claude'))}.") from None


def claude_remove(_tool):
    try:
        for link, _, name in claude_links():
            if link_state(link, name) in ("ours", "stale"):
                os.remove(link)
    except OSError:
        raise Fail(f"Не получилось убрать ссылки в {short(folder('CLAUDE_CONFIG_DIR', '.claude'))}.") from None


# --- Codex -----------------------------------------------------------------------------------------------------

SECTION = re.compile(r"""^[ \t]*\[[ \t]*mcp_servers[ \t]*\.[ \t]*(?:tg-read|"tg-read"|'tg-read')[ \t]*\][^\n]*(?:\n|\Z)"""
                     r"""(?P<body>(?:(?![ \t]*\[)[^\n]+(?:\n|\Z)|\n)*)""",
                     re.MULTILINE)
# То же другой записью TOML: разбирать её здесь нечем (tomllib — с Python 3.11)
OTHER_FORM = re.compile(r"""^[ \t]*(?:mcp_servers[ \t]*[.=]|(?:tg-read|"tg-read"|'tg-read')[ \t]*[.=])""", re.MULTILINE)


def codex_config():
    return os.path.join(folder("CODEX_HOME", ".codex"), "config.toml")


def codex_state():
    path = codex_config()
    text = read(path)
    m = SECTION.search(text)
    if m is None:
        if OTHER_FORM.search(text):
            raise Fail(f"Не получилось разобрать {short(path)}. Файл не изменён.")
        return "available"
    script = re.search(r"""(?:"((?:[^"\\\n]|\\.)*/tg_read_mcp\.py)"|'([^'\n]*/tg_read_mcp\.py)')""", m["body"])
    if script and script[1] is not None:
        try:
            return judge(json.loads(f'"{script[1]}"'), path)
        except ValueError:
            return judge(None, path)
    return judge(script and script[2], path)


def codex_add(tool):
    uv, args = server()
    if not run(tool, "mcp", "add", NAME, "--", uv, *args):
        raise Fail("Codex не принял настройку. Обновите Codex и попробуйте ещё раз.")
    # Своей опции для срока ответа у команды нет, а по умолчанию он — минута
    path = codex_config()
    text = read(path)
    m = SECTION.search(text)
    if m and not re.search(r"^[ \t]*tool_timeout_sec[ \t]*=", m["body"], re.MULTILINE):
        at = m.start("body")
        gap = "" if text[:at].endswith("\n") else "\n"
        end = "\r\n" if text[:at].endswith("\r\n") else "\n"
        write(path, f"{text[:at]}{gap}tool_timeout_sec = {TIMEOUT_S}{end}{text[at:]}")


def codex_remove(tool):
    if not run(tool, "mcp", "remove", NAME):
        raise Fail("Codex не убрал настройку. Обновите Codex и попробуйте ещё раз.")


# --- Antigravity CLI: Google перевёл на него часть пользователей Gemini CLI ------------------------------------


def antigravity_config():
    return os.path.join(HOME, ".gemini", "config", "mcp_config.json")


def antigravity_state():
    return json_state(antigravity_config())


def antigravity_add(tool):
    uv, args = server()
    if not run(tool, "mcp", "add", NAME, "--", uv, *args):
        raise Fail("Antigravity CLI не принял настройку. Обновите Antigravity CLI и попробуйте ещё раз.")
    # Опции для срока ответа у команды нет, а по умолчанию он — три минуты
    if antigravity_state() == "connected":
        json_change(antigravity_config(), lambda servers: servers[NAME].setdefault("timeoutSeconds", TIMEOUT_S))


def antigravity_remove(tool):
    if not run(tool, "mcp", "remove", NAME):
        raise Fail("Antigravity CLI не убрал настройку. Обновите Antigravity CLI и попробуйте ещё раз.")


# --- Gemini CLI ------------------------------------------------------------------------------------------------


def gemini_state():
    return json_state(os.path.join(HOME, ".gemini", "settings.json"))


def gemini_add(tool):
    uv, args = server()
    if not run(tool, "mcp", "add", "-s", "user", NAME, uv, "--", *args):
        raise Fail("Gemini CLI не принял настройку. Обновите Gemini CLI и попробуйте ещё раз.")


def gemini_remove(tool):
    if not run(tool, "mcp", "remove", "-s", "user", NAME):
        raise Fail("Gemini CLI не убрал настройку. Обновите Gemini CLI и попробуйте ещё раз.")


# --- Kimi Code -------------------------------------------------------------------------------------------------


def kimi_config():
    return os.path.join(folder("KIMI_CODE_HOME", ".kimi-code"), "mcp.json")


def kimi_state():
    return json_state(kimi_config())


def kimi_add(_tool):
    uv, args = server()
    entry = {"command": uv, "args": args, "toolTimeoutMs": TIMEOUT_S * 1000}
    json_change(kimi_config(), lambda servers: servers.update({NAME: entry}))


def kimi_remove(_tool):
    json_change(kimi_config(), lambda servers: servers.pop(NAME, None))


# --- Приложение Claude -----------------------------------------------------------------------------------------


def desktop_config():
    return os.path.join(HOME, "Library", "Application Support", "Claude", "claude_desktop_config.json")


def desktop_state():
    return json_state(desktop_config())


def desktop_add(_tool):
    uv, args = server()
    json_change(desktop_config(), lambda servers: servers.update({NAME: {"command": uv, "args": args}}))


def desktop_remove(_tool):
    json_change(desktop_config(), lambda servers: servers.pop(NAME, None))


# --- Команды ---------------------------------------------------------------------------------------------------


def find(name):
    if name == "desktop":
        return application("Claude.app")
    tool = program(PROGRAMS.get(name, name))
    if name == "codex" and tool is None:
        return application(CODEX_INSIDE)
    # Прежняя программа kimi-cli зовётся так же, а настройки у неё другие (~/.kimi)
    if name == "kimi" and tool and not os.path.isdir(folder("KIMI_CODE_HOME", ".kimi-code")) and os.path.isdir(os.path.join(HOME, ".kimi")):
        return None
    return tool


def state_of(name):
    """(состояние, пояснение для человека)."""
    if find(name) is None:
        return "missing", ""
    try:
        return globals()[f"{name}_state"](), ""
    except Fail as e:
        return "conflict", str(e)


def change(cmd, name):
    tool = find(name)
    if tool is None:
        raise Fail(f"{MODELS[name]} не найден на этом компьютере.")
    state, note = state_of(name)
    if state == "conflict":
        raise Fail(note)
    want = "connected" if cmd == "add" else "available"
    if cmd == "add" and state != want:
        # macOS открывает скачанное приложение из временной копии, пока его не перенесли: такой путь скоро пропадёт
        if "/AppTranslocation/" in ROOT:
            raise Fail("Сначала перенесите TG-Read в папку «Программы» и откройте оттуда.")
        globals()[f"{name}_add"](tool)
    elif cmd == "remove":
        entry = name in ("claude", "desktop", "kimi") or state == "connected"  # чужим командам удалять нечего — они ответили бы ошибкой
        if entry:
            globals()[f"{name}_remove"](tool)
    state, note = state_of(name)
    if state != want:
        raise Fail(note or f"{MODELS[name]}: настройка не сохранилась.")


def main():
    p = argparse.ArgumentParser(description="Подключить tg-read к Claude, ChatGPT, Codex, Antigravity CLI, Gemini CLI или Kimi Code.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="что установлено и подключено").add_argument("--json", action="store_true")
    for cmd, text in (("add", "подключить"), ("remove", "отключить")):
        sub.add_parser(cmd, help=text).add_argument("name", choices=tuple(MODELS))
    args = p.parse_args()
    if args.cmd == "list":
        rows = [(name, *state_of(name)) for name in MODELS]
        if args.json:
            print(json.dumps({"models": [{"id": n, "state": s, "note": note} for n, s, note in rows]}, ensure_ascii=False))
        else:
            for n, s, note in rows:
                print(f"{MODELS[n]} ({n}): {STATES[s]}" + (f". {note}" if note else ""))
        return
    try:
        change(args.cmd, args.name)
    except Fail as e:
        print(e, file=sys.stderr)
        sys.exit(1)
    print(f"{MODELS[args.name]}: " + ("подключён. " + AFTER.get(args.name, "Откройте новый сеанс.") if args.cmd == "add" else "отключён."))


if __name__ == "__main__":
    main()
