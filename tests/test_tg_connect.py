# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Тесты tg_connect.py. Программа запускается, как из приложения: отдельным процессом на системном Python, с пустым окружением.
Домашняя папка — временная, codex, agy и gemini — поддельные: настоящие ~/.claude, ~/.codex, ~/.gemini не трогает.

    uv run --locked --script tests/test_tg_connect.py

Печатает OK/FAIL по каждой проверке, код выхода 1 при любом FAIL.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = Path(os.path.realpath(tempfile.mkdtemp()))
SKILL, READER = "skills/telegram-read", "agents/tg-reader.md"
fails = 0


def check(name, ok):
    global fails
    fails += not ok
    print("OK  " if ok else "FAIL", name)


def absent(name):
    """Программы нет в общих папках этого компьютера: их tg_connect.py смотрит всегда."""
    app = {"desktop": "Claude.app", "codex": "ChatGPT.app"}.get(name)
    return not any(os.path.exists(f"{p}/{name}") for p in ("/opt/homebrew/bin", "/usr/local/bin")) and not (app and os.path.exists(f"/Applications/{app}"))


# Поддельные codex, agy и gemini: правят настройки в HOME, как настоящие, и пишут свои аргументы в журнал
FAKE = r'''import json, os, re, sys
name, args, home = sys.argv[1], sys.argv[2:], os.environ["HOME"]
with open(home + "/argv.jsonl", "a") as f:
    f.write(json.dumps([name, *args]) + "\n")
if os.path.exists(home + "/broken"):
    print("секрет из настроек", file=sys.stderr)
    sys.exit(3)
if os.path.exists(home + "/result.toml"):  # что записал бы настоящий codex, байт в байт
    os.replace(home + "/result.toml", home + "/.codex/config.toml")
    sys.exit(0)
if name == "codex":
    path = home + "/.codex/config.toml"
    text = open(path).read() if os.path.exists(path) else ""
    text = re.sub(r'(?m)^\[mcp_servers\.tg-read\]\n(?:[^\[\n].*\n)*', "", text)
    if args[1] == "add":
        cmd = args[args.index("--") + 1:]
        text += "[mcp_servers.tg-read]\ncommand = " + json.dumps(cmd[0]) + "\nargs = " + json.dumps(cmd[1:]) + "\n"
elif name == "agy":
    path = home + "/.gemini/config/mcp_config.json"
    data = json.load(open(path)) if os.path.exists(path) else {}
    servers = data.setdefault("mcpServers", {})
    if args[1] == "add":
        i = args.index("--")
        servers[args[i - 1]] = {"command": args[i + 1], "args": args[i + 2:]}
    else:
        servers.pop(args[2])
    text = json.dumps(data)
else:
    path = home + "/.gemini/settings.json"
    data = json.load(open(path)) if os.path.exists(path) else {}
    servers = data.setdefault("mcpServers", {})
    if args[1] == "add":
        i = args.index("--")
        servers[args[4]] = {"command": args[5], "args": args[i + 1:]}
    else:
        servers.pop(args[4])
    text = json.dumps(data)
os.makedirs(os.path.dirname(path), exist_ok=True)
open(path, "w").write(text)
'''
(WORK / "fake.py").write_text(FAKE)


def put(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)
    return path


def copy(where):
    """Копия tg-read: сама программа и пустые файлы на тех местах, куда она смотрит."""
    for f in ("tg_read.py", "tg_read_mcp.py", SKILL + "/SKILL.md", READER):
        put(where / f, "")
    shutil.copy(ROOT / "tg_connect.py", where)
    return where


class Mac:
    """Домашняя папка с программами."""

    def __init__(self, *tools, root=None):
        self.home = Path(tempfile.mkdtemp(dir=WORK))
        self.root = root or copy(self.home / "copy")
        self.uv = str(put(self.home / ".local/bin/uv", "", 0o755))
        for t in tools:
            if t == "codex":  # как у nvm: скрипт для node, а node лежит рядом
                nvm = self.home / ".nvm/versions/node"
                put(nvm / "v9.1.0/bin/codex", "#!/bin/sh\nexit 9\n", 0o755)  # прежняя версия node
                put(nvm / "v22.3.0/bin/codex", "#!/usr/bin/env node\n", 0o755)
                put(nvm / "v22.3.0/bin/node", f'#!/bin/sh\nshift\nexec "{sys.executable}" "{WORK}/fake.py" codex "$@"\n', 0o755)
            elif t == "desktop":
                (self.home / "Applications/Claude.app").mkdir(parents=True)
            elif t == "chatgpt":  # Codex только внутри приложения
                put(self.home / "Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
                    f'#!/bin/sh\nexec "{sys.executable}" "{WORK}/fake.py" codex "$@"\n', 0o755)
            else:
                put(self.home / ".local/bin" / t, f'#!/bin/sh\nexec "{sys.executable}" "{WORK}/fake.py" {t} "$@"\n', 0o755)

    def run(self, *argv):
        """(код, вывод, ошибки)"""
        r = subprocess.run(["/usr/bin/python3", "-I", str(self.root / "tg_connect.py"), *argv], capture_output=True, text=True, check=False,
                           env={"HOME": str(self.home), "PATH": "/usr/bin:/bin"})
        return r.returncode, r.stdout, r.stderr

    def state(self, name):
        return next(r["state"] for r in json.loads(self.run("list", "--json")[1])["models"] if r["id"] == name)

    def argv(self):
        path = self.home / "argv.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def server(self):
        return ["run", "--quiet", "--no-config", "--directory", str(self.root), "--locked", "--script", str(self.root / "tg_read_mcp.py")]


# --- что установлено ---
m = Mac()
rows = json.loads(m.run("list", "--json")[1])["models"]
check("список — всегда все программы, в своём порядке", [r["id"] for r in rows] == ["claude", "desktop", "codex", "antigravity", "gemini", "kimi"])
for name in ("claude", "desktop", "codex", "antigravity", "gemini", "kimi"):
    if absent({"antigravity": "agy"}.get(name, name)):
        check(f"{name} не установлен — «missing», подключить нельзя: код 1", m.state(name) == "missing" and m.run("add", name)[0] == 1)
m = Mac("claude")
code, out, _ = m.run("list")
check("list без --json — для человека", code == 0 and "Claude Code (claude): не подключён" in out)

# --- Claude Code ---
links = [m.home / ".claude" / SKILL, m.home / ".claude" / READER]
code, out, err = m.run("add", "claude")
check("Claude: две ссылки на файлы рядом с программой, «Откройте новый сеанс»", code == 0 and "новый сеанс" in out
      and [os.readlink(x) for x in links] == [str(m.root / SKILL), str(m.root / READER)] and m.state("claude") == "connected" and not m.argv())
check("Claude: повторное подключение ничего не меняет, отключение убирает только ссылки", m.run("add", "claude")[0] == 0
      and m.run("remove", "claude")[0] == 0 and not any(os.path.lexists(x) for x in links) and (m.root / READER).exists()
      and m.run("remove", "claude")[0] == 0 and m.state("claude") == "available")
other = copy(m.home / "other")
links[0].symlink_to(other / SKILL)
links[1].symlink_to(other / READER)
check("Claude: ссылки на другую копию tg-read — подключён, их не переделываем", m.state("claude") == "connected" and m.run("add", "claude")[0] == 0
      and os.readlink(links[0]) == str(other / SKILL))
shutil.rmtree(other)
check("Claude: та копия удалена — ссылки заменяются", m.state("claude") == "available" and m.run("add", "claude")[0] == 0
      and os.readlink(links[0]) == str(m.root / SKILL))
m = Mac("claude")
mine = put(m.home / ".claude" / READER, "мой агент")
code, _, err = m.run("add", "claude")
check("Claude: на месте ссылки чужой файл — отказ с путём, ни одной ссылки не создано", code == 1 and "~/.claude/agents/tg-reader.md" in err
      and mine.read_text() == "мой агент" and not (m.home / ".claude/skills").exists() and m.state("claude") == "conflict"
      and m.run("remove", "claude")[0] == 1 and mine.exists())
m = Mac("claude")
put(m.home / "чужое" / SKILL / "SKILL.md", "")
(m.home / ".claude/skills").mkdir(parents=True)
(m.home / ".claude" / SKILL).symlink_to(m.home / "чужое" / SKILL)
check("Claude: ссылка на чужой скилл с тем же именем — чужое", m.state("claude") == "conflict")

# --- Codex ---
m = Mac("codex")
config = put(m.home / ".codex/config.toml",
             'model = "x"\n\n[projects."/a/tg-read"]\ntrust_level = "trusted"\n\n[mcp_servers.other]\ncommand = "y"\n', 0o600)
code, out, err = m.run("add", "codex")
data = tomllib.loads(config.read_text())
check("Codex: новейший node из nvm найден без PATH терминала, команда — mcp add tg-read -- uv …", code == 0 and m.argv() == [
    ["codex", "mcp", "add", "tg-read", "--", m.uv, *m.server()]])
check("Codex: срок ответа 300 с, прочие настройки и права целы", data["mcp_servers"].get("tg-read") == {
    "command": m.uv, "args": m.server(), "tool_timeout_sec": 300} and data["model"] == "x"
    and data["mcp_servers"]["other"] == {"command": "y"} and config.stat().st_mode & 0o777 == 0o600 and m.state("codex") == "connected")
check("Codex: отключение убирает только наш сервер", m.run("remove", "codex")[0] == 0 and "tg-read" not in tomllib.loads(config.read_text())["mcp_servers"]
      and "other" in config.read_text() and m.state("codex") == "available")
calls = len(m.argv())
check("Codex: отключать нечего — codex не запускаем", m.run("remove", "codex")[0] == 0 and len(m.argv()) == calls)
script = m.server()[-1]
for title, text, state in (
        ("чужой сервер с тем же именем", '[mcp_servers.tg-read]\ncommand = "чужое"\nargs = ["x"]\n', "conflict"),
        ("запись другой формы", 'mcp_servers = { tg-read = { command = "x" } }\n', "conflict"),
        ("запись в общей таблице", '[mcp_servers]\n"tg-read" = { command = "x" }\n', "conflict"),
        ("наш сервер, имя в кавычках, аргументы в столбик", f'[mcp_servers."tg-read"]\nargs = [\n  "run",\n  "{script}",\n]\n[a]\n', "connected"),
        ("наш сервер от удалённой копии", '[mcp_servers.tg-read]\nargs = ["/нет/tg_read_mcp.py"]\n', "available"),
        ("наш путь в соседнем сервере", f'[mcp_servers.tg-read]\ncommand = "x"\n[mcp_servers.b]\nargs = ["{script}"]\n', "conflict")):
    config.write_text(text)
    calls = len(m.argv())
    got = m.state("codex")
    kept = got != "conflict" or (m.run("add", "codex")[0] == 1 and m.run("remove", "codex")[0] == 1 and config.read_text() == text
                                 and len(m.argv()) == calls)
    check(f"Codex: {title} — {state}", got == state and kept)
text = f'model = "x"\r\n\r\n[mcp_servers.tg-read]\r\ncommand = "y"\r\nargs = ["{script}"]\r\n\r\n[a]\r\nb = 1\r\n'
config.write_bytes(b'model = "x"\r\n')
(m.home / "result.toml").write_bytes(text.encode())
code = m.run("add", "codex")[0]
got = config.read_bytes().decode()
check("Codex: переводы строк Windows (CRLF) сохранены, срок ответа вписан", code == 0 and got.count("\n") == got.count("\r\n")
      and got == text.replace("[mcp_servers.tg-read]\r\n", "[mcp_servers.tg-read]\r\ntool_timeout_sec = 300\r\n")
      and tomllib.loads(got)["mcp_servers"]["tg-read"]["tool_timeout_sec"] == 300)
config.write_text("")
(m.home / "broken").touch()
code, out, err = m.run("add", "codex")
check("Codex: команда не удалась — код 1 и понятный текст, без её вывода", code == 1 and "Codex не принял настройку" in err and "секрет" not in out + err)

# --- Antigravity CLI ---
m = Mac("agy")
config = put(m.home / ".gemini/config/mcp_config.json", '{"mcpServers": {"b": {"command": "ё"}}, "z": 1}', 0o640)
code, out, _ = m.run("add", "antigravity")
data = json.loads(config.read_text())
check("Antigravity: команда — agy mcp add tg-read -- uv …", code == 0 and "новый сеанс" in out and m.argv() == [
    ["agy", "mcp", "add", "tg-read", "--", m.uv, *m.server()]])
check("Antigravity: срок ответа 300 с, чужие серверы, ключи и права целы", data == {"mcpServers": {
    "b": {"command": "ё"}, "tg-read": {"command": m.uv, "args": m.server(), "timeoutSeconds": 300}}, "z": 1}
    and config.stat().st_mode & 0o777 == 0o640 and m.state("antigravity") == "connected")
check("Antigravity: Gemini CLI при этом не подключён и не найден", not (m.home / ".gemini/settings.json").exists()
      and (not absent("gemini") or m.state("gemini") == "missing"))
check("Antigravity: отключение убирает только наш сервер", m.run("remove", "antigravity")[0] == 0
      and json.loads(config.read_text()) == {"mcpServers": {"b": {"command": "ё"}}, "z": 1} and m.state("antigravity") == "available")
calls = len(m.argv())
for bad in ("{", '{"mcpServers": {"tg-read": {"command": "чужое"}}}'):
    config.write_text(bad)
    code, _, err = m.run("add", "antigravity")
    check(f"Antigravity: {bad} — не трогаем и говорим", code == 1 and "~/.gemini/config/mcp_config.json" in err and config.read_text() == bad
          and m.run("remove", "antigravity")[0] == 1 and len(m.argv()) == calls)
config.write_text("{}")
(m.home / "broken").touch()
code, out, err = m.run("add", "antigravity")
check("Antigravity: команда не удалась — код 1 и понятный текст, без её вывода", code == 1 and "Antigravity CLI не принял настройку" in err
      and "секрет" not in out + err)

# --- Gemini CLI ---
m = Mac("gemini")
settings = put(m.home / ".gemini/settings.json", '{"theme": "тёмная"}')
code, _, _ = m.run("add", "gemini")
check("Gemini: mcp add -s user, прочие настройки целы", code == 0 and m.argv() == [
    ["gemini", "mcp", "add", "-s", "user", "tg-read", m.uv, "--", *m.server()]]
    and json.loads(settings.read_text())["theme"] == "тёмная" and m.state("gemini") == "connected")
check("Gemini: отключение", m.run("remove", "gemini")[0] == 0 and m.state("gemini") == "available")
settings.write_text("{ // пояснение\n}")
check("Gemini: настройки не разобрать — отказ, файл цел", m.run("add", "gemini")[0] == 1 and settings.read_text() == "{ // пояснение\n}")

# --- Kimi Code ---
m = Mac("kimi")
config = m.home / ".kimi-code/mcp.json"
code, _, _ = m.run("add", "kimi")
check("Kimi: файла не было — создан с правами 600, kimi не запускали", code == 0 and not m.argv() and config.stat().st_mode & 0o777 == 0o600
      and json.loads(config.read_text())["mcpServers"]["tg-read"]["toolTimeoutMs"] == 300000 and m.state("kimi") == "connected")
real = put(m.home / "dotfiles/mcp.json", '{"mcpServers": {"b": {"command": "ё"}}, "z": 1}', 0o640)
config.unlink()
config.symlink_to(real)
check("Kimi: чужие серверы и ключи целы, права прежние, ссылка осталась ссылкой", m.run("add", "kimi")[0] == 0 and config.is_symlink()
      and json.loads(real.read_text())["mcpServers"]["b"] == {"command": "ё"} and json.loads(real.read_text())["z"] == 1
      and real.stat().st_mode & 0o777 == 0o640 and m.run("remove", "kimi")[0] == 0
      and json.loads(real.read_text()) == {"mcpServers": {"b": {"command": "ё"}}, "z": 1})
for bad in ("{", "[]", '{"mcpServers": []}', '{"mcpServers": {"tg-read": {"command": "чужое"}}}', '{"mcpServers": {"tg-read": 1}}'):
    real.write_text(bad)
    code, _, err = m.run("add", "kimi")
    check(f"Kimi: {bad} — не трогаем и говорим", code == 1 and "~/.kimi-code/mcp.json" in err and real.read_text() == bad
          and m.run("remove", "kimi")[0] == 1 and real.read_text() == bad)
half = r'{"mcpServers": {"b": {"command": "\ud83d"}}}'
real.write_text(half)
code, _, err = m.run("add", "kimi")
check("Kimi: половина эмодзи в чужой записи — понятная ошибка, файл цел, временного нет", code == 1 and "Не получилось записать" in err
      and "Traceback" not in err and real.read_text() == half and [p.name for p in real.parent.iterdir()] == ["mcp.json"])
config.unlink()
config.parent.chmod(0o500)
code, _, err = m.run("add", "kimi")
config.parent.chmod(0o700)
check("Kimi: записать нельзя — код 1, следов нет", code == 1 and "Не получилось записать" in err and not list(config.parent.iterdir()))
m = Mac("kimi")
(m.home / ".kimi").mkdir()
check("прежний kimi-cli с тем же именем команды — не Kimi Code", m.state("kimi") == "missing")

# --- приложения Claude и ChatGPT ---
m = Mac("desktop")
config = m.home / "Library/Application Support/Claude/claude_desktop_config.json"
check("приложение Claude: отключать нечего — файл не создаём", m.run("remove", "desktop")[0] == 0 and not config.exists())
code, out, _ = m.run("add", "desktop")
check("приложение Claude: файла не было — создан с правами 600, сказано перезапустить", code == 0 and "⌘Q" in out and config.stat().st_mode & 0o777 == 0o600
      and json.loads(config.read_text()) == {"mcpServers": {"tg-read": {"command": m.uv, "args": m.server()}}} and m.state("desktop") == "connected")
theirs = {"mcpServers": {"other": {"command": "x"}}, "preferences": {"тема": "тёмная"}}
put(config, json.dumps(theirs))
check("приложение Claude: чужие серверы и настройки целы", m.run("add", "desktop")[0] == 0 and json.loads(config.read_text())["preferences"] == theirs["preferences"]
      and m.run("remove", "desktop")[0] == 0 and json.loads(config.read_text()) == theirs)
put(config, "{битый")
check("приложение Claude: непонятный файл не трогаем", m.run("add", "desktop")[0] == 1 and config.read_text() == "{битый")
if absent("codex"):
    m = Mac("chatgpt")
    check("ChatGPT без Codex в терминале: подключает его внутренний Codex", m.run("add", "codex")[0] == 0 and m.state("codex") == "connected"
          and m.run("remove", "codex")[0] == 0 and m.state("codex") == "available")

# --- общее ---
m = Mac("kimi", "claude", root=copy(WORK / "AppTranslocation/X/client"))
check("временная копия приложения macOS — просим перенести", all("«Программы»" in m.run("add", n)[2] for n in ("kimi", "claude"))
      and m.state("kimi") == "available")
# Приложение переехало в общую папку, а на прежнем месте осталась ссылка: записи и ссылки ведут через неё
m = Mac("codex", "agy", "gemini", "kimi", "claude")
inside = "TG-Read.app/Contents/Resources/client"
m.root = copy(m.home / "common" / inside)
(m.home / "Applications").mkdir()
(m.home / "Applications/TG-Read.app").symlink_to(m.home / "common/TG-Read.app")
before = m.home / "Applications" / inside
entry = json.dumps({"mcpServers": {"tg-read": {"command": m.uv, "args": ["--script", f"{before}/tg_read_mcp.py"]}}})
files = [put(m.home / ".codex/config.toml", f'[mcp_servers.tg-read]\ncommand = "uv"\nargs = ["{before}/tg_read_mcp.py"]\n'),
         *(put(m.home / p, entry) for p in (".gemini/config/mcp_config.json", ".gemini/settings.json", ".kimi-code/mcp.json"))]
for name in (SKILL, READER):
    (m.home / ".claude" / name).parent.mkdir(parents=True)
    (m.home / ".claude" / name).symlink_to(before / name)
texts, everyone = [f.read_text() for f in files], ("claude", "codex", "antigravity", "gemini", "kimi")
check("приложение переехало: записи с прежним путём — подключены", [m.state(n) for n in everyone] == ["connected"] * 5)
check("приложение переехало: повторное подключение ничего не меняет", all(m.run("add", n)[0] == 0 for n in everyone)
      and [f.read_text() for f in files] == texts and not m.argv() and os.readlink(m.home / ".claude" / SKILL) == str(before / SKILL))
check("приложение переехало: отключить можно", all(m.run("remove", n)[0] == 0 and m.state(n) == "available" for n in everyone))
if absent("uv"):
    m = Mac("kimi", "claude")
    os.remove(m.uv)
    check("нет uv — сказано, что поставить; отключить можно и без него", all("brew install uv" in m.run("add", n)[2] for n in ("kimi", "claude"))
          and m.run("remove", "claude")[0] == 0)
source = (ROOT / "tg_connect.py").read_text(encoding="utf-8")
modules = set(re.findall(r"^(?:import|from) (\w+)", source, re.M))
check("только стандартная библиотека, без сокета, ключа и оболочки", modules <= set(sys.stdlib_module_names) - {"socket"}
      and not re.search(r"(?i)keychain|bin/security|shell=True", source))

shutil.rmtree(WORK, ignore_errors=True)
print("\nFAILS:", fails)
sys.exit(1 if fails else 0)
