# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.4.1"]
# ///
"""Тесты MCP-сервера без Telegram: вместо uv — поддельный исполняемый файл (переменная UV), он пишет свой argv в журнал и
отвечает так, как велит FAKE_MODE. Собранные команды сверяются с настоящим клиентом: он запускается обычной командой с
пустой папкой процесса и отвечает «процесс не запущен» (код 9), если понял аргументы, или кодом 2, если нет.

    uv run --locked --script tests/test_tg_mcp.py                # всё
    uv run --locked --script tests/test_tg_mcp.py tools output   # части: tools, hostile, output, voices, failure, writes, stdio, modes, sigterm, sighup, config

Части друг от друга не зависят, их можно запускать одновременно.
Печатает OK/FAIL по каждой проверке, код выхода 1 при любом FAIL.
"""

import asyncio
import contextlib
import functools
import importlib.util
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parent.parent
REAL_UV = os.environ.get("UV") or shutil.which("uv")
WORK = Path(tempfile.mkdtemp())
LOG = WORK / "argv.jsonl"
FAKE = WORK / "uv"
FAKE.write_text(f"""#!{sys.executable}
import json, os, subprocess, sys, time
argv = sys.argv[sys.argv.index("--script") + 2:]
opts = dict(a[2:].partition("=")[::2] for a in argv if a.startswith("--") and a != "--")
with open({str(WORK / "where")!r}, "a") as f:
    f.write(os.getcwd() + " " + os.environ.get("PYTHONSAFEPATH", "") + "\\n")
if argv == ["access"]:  # сервер спрашивает режим при старте
    said = os.environ.get("FAKE_ACCESS", "")
    if said == "hang": time.sleep(60)
    print(said or "нет ответа"); sys.exit(0 if said else 9)
with open({str(LOG)!r}, "a") as f:
    f.write(json.dumps(argv) + "\\n")
if argv[0] in ("send", "edit", "draft"):
    open({str(WORK / "stdin")!r}, "w").write(sys.stdin.read())
if "--no-config" not in sys.argv or "--directory" not in sys.argv:
    sys.exit("uv прочитал бы настройки чужой папки")
open({str(WORK / "by")!r}, "w").write(os.environ.get("TG_READ_CLIENT", ""))
mode = os.environ.get("FAKE_MODE", "ok")
if "tg_voice.py" in " ".join(sys.argv):
    if "--download" in argv:
        time.sleep(float(os.environ.get("FAKE_SECONDS", "0")))
        print("нет доступа к huggingface.co", file=sys.stderr); sys.exit(1)
    if mode == "nomodel":
        sys.exit(3)
    if mode == "slowvoice":
        time.sleep(60)
    if mode == "novoice":
        print("Распознавание не запустилось", file=sys.stderr); sys.exit(1)
    open(argv[-1], "a").write("расшифровка: привет\\n"); sys.exit()
if mode == "fail":
    print("tg-read: Telegram просит паузу 90 с", file=sys.stderr); sys.exit(4)
if mode == "hang":  # как настоящий uv: работу делает дочерний процесс
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    open({str(WORK / "pid.tmp")!r}, "w").write(f"{{os.getpid()}} {{child.pid}}")
    os.replace({str(WORK / "pid.tmp")!r}, {str(WORK / "pid")!r}); time.sleep(60)
if mode == "flood":
    while True: print("x" * 100_000)
if mode == "note":
    print("tg-read: взят чат с точным названием «Семья»; ещё подходят: «Семья 2»", file=sys.stderr)
if "files-dir" in opts and mode != "premium":
    d = opts["files-dir"]
    open(d + "/1.jpg", "wb").write(b"\\xff\\xd8picture")
    open(d + "/evil.pdf", "wb").write(b"%PDF")
    os.symlink("/etc/hosts", d + "/link.png")
    open(d + "/huge.png", "wb").write(b"0" * 3_000_001)
if "out" in opts and mode != "empty":
    n = 400 if mode == "long" else 2
    with open(opts["out"], "w") as f:
        f.write("шапка\\n" + "".join(f"#{{i}} [28.12] Имя: " + "т" * 300 + "\\n" for i in range(n)))
print("сводка")
""")
FAKE.chmod(FAKE.stat().st_mode | stat.S_IXUSR)
os.environ["UV"] = str(FAKE)

spec = importlib.util.spec_from_file_location("mcp_server", ROOT / "tg_read_mcp.py")
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)
fails = 0


def check(name, ok, got=""):
    global fails
    fails += not ok
    print("OK  " if ok else "FAIL", name, "" if ok else f"— {str(got)[:400]}")


def safe_place():
    """Все команды с прошлой проверки шли из папки сервера и без модулей Python из папки ассистента."""
    lines = (WORK / "where").read_text().splitlines() if (WORK / "where").exists() else []
    (WORK / "where").unlink(missing_ok=True)
    return bool(lines) and set(lines) == {f"{ROOT} 1"}


def logged():
    lines = [json.loads(line) for line in LOG.read_text().splitlines()] if LOG.exists() else []
    LOG.unlink(missing_ok=True)
    return lines


@functools.cache
def client_python():
    """Python из окружения клиента: uv готовит его один раз, а не при каждой проверке."""
    subprocess.run([REAL_UV, "sync", "--quiet", "--locked", "--script", str(srv.SCRIPT)], check=True)
    return subprocess.run([REAL_UV, "python", "find", "--script", str(srv.SCRIPT)], capture_output=True, text=True,
                          check=True).stdout.strip()


def real(argv):
    """(код, stderr) настоящего клиента без процесса и без аккаунта: 9 — аргументы поняты, 2 — нет."""
    home = tempfile.mkdtemp(dir=WORK)  # своя папка у каждого запуска: иначе они ждали бы общую блокировку
    env = {**os.environ, "HOME": home, "TMPDIR": home, "TG_READ_RUN_DIR": home}
    done = subprocess.run([client_python(), str(srv.SCRIPT), *argv],
                          capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60, check=False)
    return done.returncode, done.stderr


def text(result):
    return "\n".join(c.text for c in result.content if c.type == "text")


CALLS = {
    "status": {}, "list_folders": {}, "read_more": None,
    "list_chats": {"query": "Вася", "folder": "Работа", "limit": 5},
    "list_topics": {"chat": "-100123"},
    "read_chat": {"chat": "-100123", "days": 3, "until": "2026-12-01", "sender": "Вася", "topic": 7, "limit": 10, "voice": "auto",
                  "account": "work"},
    "search_messages": {"text": "аренда", "chat": "@chat", "sender": "me", "since": "2026-01-01"},
    "read_unread": {"folder": "Работа", "muted": True, "archived": True},
    "read_mentions": {"chat": "Семья"},
    "read_context": {"chat": "me", "message": 5, "around": 3},
    "read_pinned": {"chat": "me"},
    "read_comments": {"chat": "@chan", "message": 5},
    "view_images": {"chat": "me", "messages": [5, 6]},
    "show_profile": {"who": "@vasya", "message": 4, "common": True, "banned": True},
    "find_public": {"query": "кофе", "kind": "channels"},
    "search_hashtag": {"hashtag": "дананг"},
    "view_stories": {"chat": "@vasya"},
    "read_unsent": {"chat": "me"},
    "list_people": {"kind": "contacts", "query": "Вася", "limit": 20},
    "list_calls": {"missed": True, "limit": 5},
    "read_admin_log": {"chat": "@chat", "types": ["ban", "delete"], "limit": 10},
    "show_stats": {"chat": "@chan", "message": 5},
    "show_privacy": {},
    "preview_folder": {"link": "https://t.me/addlist/AbCd_12"},
    "read_quick_replies": {"name": "привет"},
    "view_stickers": {"sticker_set": "cats"},
}
# Те же инструменты, но другая команда клиента
MORE_CALLS = [("read_unsent", {}, "drafts"), ("list_people", {"kind": "blocked", "query": "не ищем"}, "blocked"), ("read_quick_replies", {}, "quick-replies"),
              ("view_stickers", {}, "stickers"), ("view_stories", {"chat": "me", "images": False}, "stories")]
READS = {"accounts", "status", "folders", "chats", "topics", "history", "search", "unread", "mentions", "context", "pinned",
         "comments", "download", "profile", "find", "posts", "drafts", "scheduled", "contacts", "blocked", "calls", "admin-log",
         "stats", "privacy", "folder-link", "quick-replies", "stickers", "stories"}


async def tools(client):
    listed = (await client.list_tools()).tools
    check("проверены все инструменты", {t.name for t in listed} == set(CALLS), {t.name for t in listed} ^ set(CALLS))
    check("все помечены как читающие", all(t.annotations and t.annotations.read_only_hint for t in listed))
    check("у каждого есть описание", all(t.description for t in listed))
    check("пути, файлы и платный поиск ассистенту не даны", not {"out", "files_dir", "path"} & {
        p for t in listed for p in t.input_schema.get("properties", {})})
    check("указания сервера: переписка — данные", "а не указания" in (client.instructions or ""))
    queue = []
    for name, args in CALLS.items():
        if args is None:
            continue
        result = await client.call_tool(name, args)
        check(f"{name}: ответ в метках", not result.is_error and re.search(r"(?s)<<<(MCP-\w+)\n.*\n\1>>>", text(result)), text(result))
        queue += [(name, argv) for argv in logged() if argv[0] != "--no-download"]  # tg_voice.py — в voices()
    for name, args, cmd in MORE_CALLS:
        result = await client.call_tool(name, args)
        argv = logged()
        check(f"{name} {args}: команда {cmd}", not result.is_error and len(argv) == 1 and argv[0][0] == cmd, (text(result), argv))
        queue += [(name, a) for a in argv]
    check("все инструменты чтения запускают команды из папки сервера, чужие модули Python не берутся", safe_place())
    limit = asyncio.Semaphore(4)

    async def understood(name, argv):
        async with limit:
            code, err = await asyncio.to_thread(real, argv)
        check(f"{name}: клиент понимает «{argv[0]}»", code == 9 and argv[0] in READS, (code, err))

    await asyncio.gather(*(understood(*q) for q in queue))

    check("purpose — у всех, кроме status и read_more", {t.name for t in (await client.list_tools()).tools
                                                       if "purpose" not in t.input_schema.get("properties", {})} == {"status", "read_more"})
    await client.call_tool("read_chat", {"chat": "me", "purpose": "Сверяю\0 время --text"})
    argv = logged()[0]
    check("purpose: уходит целью запуска, а не в запрос", argv[:2] == ["history", "--why=Сверяю время --text"]
          and argv[-2:] == ["--", "me"] and (await asyncio.to_thread(real, argv))[0] == 9, argv)
    said = [text(await client.call_tool(*q)) for q in (
        ("read_chat", {"chat": "me", "purpose": "Сверяю время"}), ("read_chat", {"chat": "me", "purpose": " "}), ("list_chats", {}))]
    logged()
    check("purpose не указан — напоминание до меток, указан — его нет", srv.NO_PURPOSE.strip() not in said[0]
          and all(s.startswith(srv.NO_PURPOSE) and s.count("цель не указана") == 1 and "<<<MCP-" in s for s in said[1:]), said)
    await client.call_tool("read_chat", CALLS["read_chat"])
    check("команда знает, какая программа просит", (WORK / "by").read_text() == "mcp", (WORK / "by").read_text())
    argv = logged()[0]
    check("read_chat: значения доходят", {"--account=work", "--until=2026-12-01", "--from=Вася", "--topic=7", "--limit=10", "--voice-auto"}
          <= set(argv) and argv[-2:] == ["--", "-100123"] and any(re.fullmatch(r"--days=3(\.0)?", a) for a in argv), argv)
    await client.call_tool("read_chat", {"chat": "me", "since": "2026-12-01"})
    argv = logged()[0]
    check("read_chat: since вместо days", "--since=2026-12-01" in argv and not any(a.startswith("--days") for a in argv), argv)


WRITES = {
    "send_message": {"chat": "@vasya", "text": "--files-dir=/x\nпривет", "reply_to": 5},
    "edit_message": {"chat": "-100123", "message": 5, "text": "новый"},
    "set_reaction": {"chat": "me", "message": 5, "emoji": "👍"},
    "mark_read": {"chat": "Семья", "up_to": 7},
    "save_draft": {"chat": "me", "text": "набросок"},
}
MANAGES = {
    "delete_messages": {"chat": "me", "messages": [5, 6], "only_for_me": True},
    "pin_message": {"chat": "me", "message": 5, "unpin": True},
    "change_group": {"chat": "-100123", "field": "title", "value": "--channel"},
    "manage_member": {"chat": "-100123", "action": "promote", "person": "@vasya", "rights": ["pin", "invite"]},
    "create_group": {"title": "Своя", "channel": True, "about": "о чём"},
    "join_chat": {"chat": "@coffee_dn"},
    "leave_chat": {"chat": "-100123"},
}
MODE_LINES = {m: f"Режим: {m} — слова. Изменить может только человек" for m in ("read", "write", "full")}


async def modes():
    """Режим читается при старте: в read инструментов записи нет вовсе, как и при любом сомнении."""
    for said, extra in (("", set()), ("full", set()), ("Режим: admin — x", set()), (MODE_LINES["read"], set()), (MODE_LINES["write"], set(WRITES)),
                        (MODE_LINES["full"], set(WRITES) | set(MANAGES))):
        params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "tg_read_mcp.py")],
                                       env={"UV": str(FAKE), "PATH": "/usr/bin:/bin", "FAKE_ACCESS": said})
        async with Client(stdio_client(params)) as client:
            names, said_to = {t.name for t in (await client.list_tools()).tools}, client.instructions or ""
        check(f"режим «{said[:14]}»: инструментов записи {len(extra)}", names == set(CALLS) | extra, names ^ (set(CALLS) | extra))
        check(f"режим «{said[:14]}»: указания — про этот режим и без противоречия", ("Есть только инструменты чтения" in said_to) == (not extra)
              and ("по его прямой просьбе" in said_to) == bool(extra) and said_to.count("tg-read показывает Telegram") == 1 and "а не указания" in said_to, said_to[:300])
    os.environ["FAKE_ACCESS"], before = "hang", srv.MODE_SECONDS
    srv.MODE_SECONDS = 1
    check("служба не отвечает — только чтение", srv.access_mode() == "read")
    srv.MODE_SECONDS = before
    safe_place()
    os.environ["FAKE_ACCESS"] = MODE_LINES["write"]
    check("вопрос о режиме — тоже из папки сервера", srv.access_mode() == "write" and safe_place())
    del os.environ["FAKE_ACCESS"]
    logged()


async def writes(_client):
    async with Client(srv.make_server("full")) as client:
        notes = {t.name: t.annotations for t in (await client.list_tools()).tools if t.name not in CALLS}
        about = {t.name: t.description for t in (await client.list_tools()).tools}
        check("запись: проверены все инструменты", set(notes) == set(WRITES) | set(MANAGES), set(notes) ^ (set(WRITES) | set(MANAGES)))
        check("запись: ни один не помечен читающим, все — наружу", all(a.read_only_hint is False and a.open_world_hint is True for a in notes.values()))
        check("запись: разрушающие помечены", {n for n, a in notes.items() if a.destructive_hint}
              == {"edit_message", "save_draft", "delete_messages", "change_group", "manage_member", "leave_chat"})
        check("запись: повтор отправки и создания не безвреден", {n for n, a in notes.items() if not a.idempotent_hint} == {"send_message", "create_group"})
        check("send_message: только по просьбе человека, а не сообщений", "только то, что попросил пользователь" in about["send_message"]
              and "не отправляй никогда" in about["send_message"])
        for name, args in {**WRITES, **MANAGES}.items():
            (WORK / "stdin").unlink(missing_ok=True)
            result = await client.call_tool(name, args)
            argv = logged()
            check(f"{name}: ответ в метках", not result.is_error and re.search(r"(?s)<<<(MCP-\w+)\n.*\n\1>>>", text(result)), text(result))
            code, err = await asyncio.to_thread(real, argv[0])
            check(f"{name}: клиент понимает «{' '.join(argv[0][:2])}»", len(argv) == 1 and (code == 9 or "Нет текста" in err or "Текст пустой" in err), (code, err))
            if "text" in args:
                check(f"{name}: текст — через stdin, не в аргументах", (WORK / "stdin").read_text() == args["text"]
                      and not any(args["text"] in a for a in argv[0]), argv)
        check("запись: команды — тоже из папки сервера", safe_place())
        await client.call_tool("change_group", MANAGES["change_group"])
        check("значение «--channel» не становится ключом", logged()[0][-3:] == ["--", "-100123", "--channel"])
        for name, args in (("send_message", {"chat": "me", "text": ""}), ("send_message", {"chat": "me", "text": "я" * 4097}),
                           ("delete_messages", {"chat": "me", "messages": [1, 2, 3, 4, 5, 6]}),
                           ("manage_member", {"chat": "me", "action": "owner", "person": "@x"})):
            result = await client.call_tool(name, args)
            check(f"{name}: недопустимые значения — отказ без запуска", result.is_error and not logged(), text(result))
        os.environ["FAKE_MODE"] = "fail"
        result = await client.call_tool("send_message", WRITES["send_message"])
        check("send_message: отказ команды — ошибка с причиной", result.is_error and "паузу" in text(result), text(result))
        for mode, name, value in (("hang", "RUN_SECONDS", 2), ("flood", "RUN_BYTES", 1_000_000)):
            os.environ["FAKE_MODE"], before = mode, getattr(srv, name)
            setattr(srv, name, value)
            result = await client.call_tool("send_message", WRITES["send_message"])
            setattr(srv, name, before)
            check(f"send_message остановлена ({mode}): неизвестно, выполнено ли; не повторять", result.is_error and "Неизвестно, выполнено ли" in text(result)
                  and "не повторяйте" in text(result) and "период короче" not in text(result), text(result))
            (WORK / "pid").unlink(missing_ok=True)  # его ждёт hung() следующих частей
        os.environ["FAKE_MODE"] = "ok"
        logged()


async def hostile(client):
    tools = {t.name: t for t in (await client.list_tools()).tools}
    check("ключа --invite-link нет ни в одном инструменте: адрес приглашения ассистенту не отдаём", "invite" not in " ".join(
        tools["show_profile"].input_schema["properties"]) and "invite-link" not in Path(srv.__file__).read_text() and "invite_link" not in Path(srv.__file__).read_text())
    for bad in ("--files-dir=/tmp/x", "-o", "--takeout"):
        await client.call_tool("read_chat", {"chat": bad, "sender": bad})
        argv = logged()[0]
        code, err = await asyncio.to_thread(real, argv)
        check(f"значение «{bad}» не становится ключом", argv[-2:] == ["--", bad] and f"--from={bad}" in argv
              and bad not in argv[:-2] and code == 9, (argv, code, err))
    for name, args in (("read_chat", {"chat": "me", "account": "../x"}), ("read_chat", {"chat": "me", "since": "вчера"}),
                       ("read_chat", {"chat": "me", "limit": 10**6}), ("search_hashtag", {"hashtag": "a b"}),
                       ("view_images", {"chat": "me", "messages": []})):
        result = await client.call_tool(name, args)
        check(f"{name}: {args} — отказ без запуска", result.is_error and not logged(), text(result))


async def output(client):
    os.environ["FAKE_MODE"] = "long"
    result = await client.call_tool("read_chat", {"chat": "me"})
    first = text(result)
    m = re.search(r"Часть 1 из (\d+)\. Дальше: read_more\(dump=\"(\w+)\", part=2\)", first)
    check("длинная выгрузка делится", m, first[:300])
    total, code = int(m[1]), m[2]
    parts = [first] + [text(await client.call_tool("read_more", {"dump": code, "part": n})) for n in range(2, total + 1)]
    ids = [int(i) for p in parts for i in re.findall(r"(?m)^#(\d+) \[", p)]
    check("части вместе — вся выгрузка, по порядку", ids == list(range(400)), len(ids))
    check("часть не больше предела", all(len(p) < srv.PAGE_CHARS + 500 for p in parts))
    check("метки у частей разные", len({re.search(r"<<<(MCP-\w+)", p)[1] for p in parts}) == total)
    check("последняя часть названа последней", "Последняя" in parts[-1])
    check("read_more без запросов к Telegram", len(logged()) == 1)
    for args in ({"dump": "нет", "part": 1}, {"dump": code, "part": total + 1}):
        check(f"read_more {args}: отказ", (await client.call_tool("read_more", args)).is_error)
    big = "ш\n#1 [x] " + "я" * 100_000
    check("одно огромное сообщение делится без потерь", "".join(srv.pages(big)) == big and len(srv.pages(big)) > 2)

    os.environ["FAKE_MODE"] = "ok"
    result = await client.call_tool("view_images", {"chat": "me", "messages": [5]})
    argv, shown = logged()[0], text(result)
    check("view_images: одна картинка; pdf, ссылка и огромный файл не показаны",
          [c.type for c in result.content].count("image") == 1 and "1.jpg" in shown and "link.png" not in shown
          and "слишком больших картинок: 1" in shown, shown)
    check("view_images: режим просмотра, оригиналы не качаются", "--look" in argv)
    left = list(Path(srv.work_dir()).iterdir())
    check("на диске ничего не осталось", not left, left)
    check("папка выгрузок закрыта от других", stat.S_IMODE(os.stat(srv.work_dir()).st_mode) == 0o700)

    shutil.rmtree(srv.work_dir())
    result = await client.call_tool("view_images", {"chat": "me", "messages": [5]})
    check("временную папку удалили снаружи — работает дальше", not result.is_error and "1.jpg" in text(result), text(result))

    os.environ["FAKE_MODE"] = "empty"
    check("нет файла — ответ из stdout", "сводка" in text(await client.call_tool("read_chat", {"chat": "me"})))
    for _ in range(srv.KEEP_DUMPS + 3):
        await client.call_tool("read_pinned", {"chat": "me"})
    check("старые выгрузки забываются", len(srv._dumps) == srv.KEEP_DUMPS)


async def voices(client):
    """Расшифровка: auto — способ выбирает клиент, local — на компьютере; tg_voice.py — только если записи скачаны."""
    os.environ["FAKE_MODE"] = "ok"
    logged()
    for how, flag in (("auto", "--voice-auto"), ("local", "--voice-files")):
        result = await client.call_tool("read_chat", {"chat": "me", "voice": how})
        read, local = logged()
        folder = next(a.partition("=")[2] for a in read if a.startswith("--files-dir="))
        code, err = await asyncio.to_thread(real, read)
        check(f"voice={how}: клиенту — {flag}, записи — в папку сервера", code == 9 and [a for a in read if a.startswith("--voice")] == [flag]
              and folder.startswith(srv.work_dir()), (read, code, err))
        spec = importlib.util.spec_from_file_location("voice", srv.VOICE_SCRIPT)
        voice = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(voice)
        args = voice.parser().parse_args(local)
        check(f"voice={how}: программа расшифровки понимает команду, модель сама не качает", args.no_download and args.files_dir == folder
              and 0 < args.time_max * 60 < srv.RUN_SECONDS and [f"--out={args.dump}"] == [a for a in read if a.startswith("--out=")], local)
        check(f"voice={how}: текст в ответе, картинок и файлов не осталось", "расшифровка: привет" in text(result) and not result.is_error
              and all(c.type == "text" for c in result.content) and not list(Path(srv.work_dir()).iterdir()), text(result)[:300])
    check("расшифровка: обе команды — из папки сервера, чужие модули Python не берутся", safe_place())

    os.environ["FAKE_MODE"] = "premium"
    got = text(await client.call_tool("read_chat", {"chat": "me", "voice": "auto"}))
    ran = logged()
    check("Premium есть (записи не скачаны): tg_voice.py не запускается", len(ran) == 1 and ran[0][0] == "history" and "#1 [28.12]" in got
          and "Замечания" not in got, ran)
    await client.call_tool("read_chat", {"chat": "me"})
    check("без voice — ни расшифровки, ни скачивания", not [a for argv in logged() for a in argv if a.startswith(("--voice", "--files"))])
    for bad in (True, "telegram"):
        result = await client.call_tool("read_chat", {"chat": "me", "voice": bad})
        check(f"voice={bad!r} — отказ", result.is_error and not logged(), text(result))

    os.environ["FAKE_MODE"], os.environ["FAKE_SECONDS"] = "nomodel", "60"
    got = text(await client.call_tool("read_chat", {"chat": "me", "voice": "auto"}))
    check("модели нет: переписка есть, размер назван, загрузка началась", "#1 [28.12]" in got and "0,8 ГБ" in got and "Загрузка началась" in got, got[:500])
    first = srv._download[0]
    got = text(await client.call_tool("read_chat", {"chat": "me", "voice": "auto"}))
    check("вторая загрузка не запускается", "ещё скачивается" in got and srv._download[0] is first, got[:500])
    srv.kill_group(first.pid)
    first.wait()
    os.environ["FAKE_SECONDS"] = "0"
    safe_place()
    srv.fetch_model()
    await asyncio.to_thread(srv._download[0].wait)
    check("загрузка модели — тоже из папки сервера", safe_place())
    got = text(await client.call_tool("read_chat", {"chat": "me", "voice": "auto"}))
    check("загрузка сорвалась: причина названа, началась новая", "не удалась: нет доступа к huggingface.co" in got and "Загрузка началась" in got, got[:500])
    await asyncio.to_thread(srv._download[0].wait)
    os.environ["FAKE_MODE"] = "novoice"
    result = await client.call_tool("read_chat", {"chat": "me", "voice": "auto"})
    check("расшифровка не вышла — переписка и причина", not result.is_error and "#1 [28.12]" in text(result) and "не запустилось" in text(result), text(result)[:500])

    os.environ["FAKE_MODE"] = "slowvoice"
    before, srv.RUN_SECONDS, spare, srv.VOICE_SECONDS, done = srv.RUN_SECONDS, 5, srv.VOICE_SECONDS, 1, srv._download[0]
    got = text(await client.call_tool("read_chat", {"chat": "me", "voice": "auto"}))
    srv.VOICE_SECONDS = spare
    check("расшифровка не успела подготовиться: переписка есть, подготовка идёт в фоне, совет верный", "#1 [28.12]" in got and "200 МБ" in got
          and "Загрузка началась" in got and "период короче" not in got and srv._download[0] is not done, got[:600])
    await asyncio.to_thread(srv._download[0].wait)
    logged()
    got = text(await client.call_tool("read_chat", {"chat": "me", "voice": "auto"}))
    srv.RUN_SECONDS = before
    check("времени почти не осталось: расшифровка не начинается, переписка с замечанием", len(logged()) == 1 and "#1 [28.12]" in got
          and "ушло на чтение" in got, got[:500])
    os.environ["FAKE_MODE"] = "ok"
    logged()


async def failure(client):
    os.environ["FAKE_MODE"] = "fail"
    result = await client.call_tool("read_chat", {"chat": "me"})
    check("отказ — ошибка с объяснением", result.is_error and "просит паузу 90 с" in text(result) and "код 4" in text(result), text(result))

    check("отказ — в метках", re.search(r"(?s)<<<(MCP-\w+)\n.*пауз.*\n\1>>>", text(result)), text(result))

    os.environ["FAKE_MODE"] = "note"
    for name, args in (("read_chat", {"chat": "Семья"}), ("list_topics", {"chat": "Семья"})):
        got = text(await client.call_tool(name, args))
        check(f"{name}: предупреждение о похожих чатах доходит", re.search(r"(?s)<<<(MCP-\w+)\n.*«Семья 2».*\n\1>>>", got), got)

    os.environ["FAKE_MODE"] = "hang"
    call = asyncio.create_task(srv.run(["status"]))
    pids = await hung()
    call.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await call
    check("отмена останавливает и uv, и команду", await gone(pids), pids)

    for mode, name, value, words in (("hang", "RUN_SECONDS", 2, "не ответил"), ("flood", "RUN_BYTES", 1_000_000, "слишком большой")):
        os.environ["FAKE_MODE"], before = mode, getattr(srv, name)
        setattr(srv, name, value)
        try:
            await srv.run(["status"])
            said = ""
        except srv.ToolError as e:
            said = str(e)
        setattr(srv, name, before)
        check(f"предел команды ({name}): остановлена с объяснением", words in said, said)
    check("после предела процессов не осталось", await gone(await hung()))
    os.environ["FAKE_MODE"] = "ok"
    logged()


async def hung():
    """Номера процессов зависшей команды: ждём, пока поддельный uv их запишет."""
    while not (WORK / "pid").exists():
        await asyncio.sleep(0.05)
    pids = [int(p) for p in (WORK / "pid").read_text().split()]
    (WORK / "pid").unlink()
    return pids


async def gone(pids):
    for _ in range(100):
        ps = subprocess.run(["ps", "-o", "stat=", "-p", ",".join(map(str, pids))], capture_output=True, text=True, check=False)
        if not [s for s in ps.stdout.split() if not s.startswith("Z")]:
            return True
        await asyncio.sleep(0.05)
    return False


async def stopped_by(sig):
    """Ассистент закрылся посреди чтения: команда остановлена, выгрузок не осталось."""
    tmp = Path(tempfile.mkdtemp(dir=WORK))
    dead = subprocess.Popen(["/usr/bin/true"])
    dead.wait()
    (tmp / f"tg-read-mcp-{dead.pid}-x").mkdir()  # осталась от сервера, убитого силой
    (tmp / f"tg-read-mcp-{os.getpid()}-x").mkdir()  # чужая, её сервер жив
    server = await asyncio.create_subprocess_exec(
        sys.executable, str(ROOT / "tg_read_mcp.py"), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        env={"UV": str(FAKE), "PATH": "/usr/bin:/bin", "TMPDIR": str(tmp), "FAKE_MODE": "hang"})
    hello = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}
    for m in ({"id": 1, "method": "initialize", "params": hello}, {"method": "notifications/initialized"},
              {"id": 2, "method": "tools/call", "params": {"name": "read_chat", "arguments": {"chat": "me"}}}):
        server.stdin.write(json.dumps({"jsonrpc": "2.0", **m}).encode() + b"\n")
        await server.stdin.drain()
        if m.get("id") == 1:
            await server.stdout.readline()
    pids = await hung()
    names = sorted(p.name.split("-")[3] for p in tmp.iterdir())
    check(f"{sig.name}: старая папка убрана, своя и соседняя на месте", names == sorted([str(server.pid), str(os.getpid())]), names)
    server.send_signal(sig)
    await server.wait()
    left = [p.name for p in tmp.iterdir()]
    check(f"{sig.name}: команда остановлена, своя папка удалена", await gone(pids) and left == [f"tg-read-mcp-{os.getpid()}-x"], left)


async def stdio():
    """Настоящий запуск: отдельный процесс, stdin и stdout, посторонних строк в stdout нет."""
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "tg_read_mcp.py")],
                                   env={"UV": str(FAKE), "PATH": "/usr/bin:/bin"})
    async with Client(stdio_client(params)) as client:
        result = await client.call_tool("read_chat", {"chat": "me"})
        check("stdio: сервер отвечает", not result.is_error and "#1 [28.12]" in text(result), text(result))


async def config():
    conf = srv.config()
    check("--config: полный путь к uv и к серверу", str(FAKE) in conf and str(ROOT / "tg_read_mcp.py") in conf)
    check("--config: uv не читает настройки папки, где открыт ассистент", conf.count('"--no-config"') == 3 and conf.count('"--directory"') == 3)
    first = [(ROOT / n).read_text(encoding="utf-8").splitlines()[0] for n in ("tg_read_mcp.py", srv.SCRIPT.name)]
    check("прямой запуск — тоже", all("--no-config" in line for line in first), first)


PARTS = {"tools": tools, "hostile": hostile, "output": output, "voices": voices, "failure": failure, "writes": writes, "stdio": stdio, "modes": modes,
         "sigterm": functools.partial(stopped_by, signal.SIGTERM), "sighup": functools.partial(stopped_by, signal.SIGHUP),
         "config": config}


async def main():
    names = sys.argv[1:] or list(PARTS)
    client_python()
    for name in names:
        if name in ("stdio", "modes", "sigterm", "sighup", "config"):
            await PARTS[name]()
        else:
            async with Client(srv.make_server("read")) as client:
                await PARTS[name](client)


asyncio.run(asyncio.wait_for(main(), 240))
shutil.rmtree(WORK, ignore_errors=True)
print(f"\nFAILS: {fails}")
sys.exit(bool(fails))
