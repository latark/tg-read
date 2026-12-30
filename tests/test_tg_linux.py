# /// script
# requires-python = ">=3.11"
# dependencies = ["telethon==1.46.0"]
# ///
"""Тесты Linux-части tg-read без сети, root и systemd: tg_readd_linux.py, install/install_linux.py, значок app/linux.

    uv run --locked --script tests/test_tg_linux.py

Идут и на Mac, и на Linux. Печатает OK/FAIL по каждой проверке, код выхода 1 при любом FAIL.
"""

import asyncio
import contextlib
import ctypes
import importlib.util
import io
import json
import os
import re
import signal
import socket
import struct
import sys
import tempfile
import threading
import tomllib
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
fails = 0


def check(name, ok):
    global fails
    print(("OK   " if ok else "FAIL ") + name)
    fails += not ok


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@contextlib.contextmanager
def patched(obj, **new):
    old = {k: getattr(obj, k) for k in new}
    for k, v in new.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


def refused(action):
    try:
        action()
    except SystemExit as e:
        return str(e.code)
    return ""


tmp = tempfile.mkdtemp(prefix="tgl")
lin = load("tg_readd_linux", "tg_readd_linux.py")
d, tray, inst = lin.d, load("tray", "app/linux/tg_read_tray.py"), load("inst", "install/install_linux.py")
me = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_dir=tmp)

# --- Ключ ---
key = os.path.join(tmp, "session")
with patched(lin, KEY_FILE=key), patched(os, geteuid=lambda: 0):
    check("ключ: файла нет — входа не было", lin.kc_read() is None and not lin.kc_exists())
    lin.kc_write("v2:1:abc")
    check("ключ: записан и читается, права 600, временных файлов нет",
          lin.kc_read() == "v2:1:abc" and os.stat(key).st_mode & 0o777 == 0o600 and [f for f in os.listdir(tmp) if f != "session"] == [])
    check("ключ: слишком длинный не записывается, прежний цел", bool(refused(lambda: lin.kc_write("x" * (d.KEY_LIMIT + 1)))) and lin.kc_exists())
    lin.kc_delete("другая запись")
    kept = lin.kc_exists()
    lin.kc_delete()
    check("ключ: удаление оставляет пустой файл; чужое имя записи ничего не удаляет", kept and not lin.kc_exists() and os.path.exists(key))
with patched(lin, KEY_FILE=key), patched(os, geteuid=lambda: 1000):
    check("ключ: без root — ни чтения, ни записи", "sudo" in refused(lin.kc_read) and "sudo" in refused(lambda: lin.kc_write("x")))
check("ключ: служба берёт функции Linux, а не Связки", d.kc_read is lin.kc_read and d.kc_replace is lin.kc_write and d.SYSTEM == "Linux")

# --- Кто подключается ---
with patched(lin, owner=lambda: me):
    check("сокет: пускает владельца и root, чужого и неизвестного — нет",
          lin.peer_ok(1000) and lin.peer_ok(0) and not lin.peer_ok(1001) and not lin.peer_ok(None))

# --- Запуск ---
check("serve: без systemd отказ", "systemd" in refused(lambda: lin.serve_main(SimpleNamespace())))


def serve(text, original=None):
    """serve_main с сокетом в дескрипторе 3, как от systemd; возвращает (итог, причина остановки, закрыт ли ждущий клиент)."""
    path, creds, saved, notes = os.path.join(tmp, "s"), os.path.join(tmp, "creds"), os.dup(3) if fd_open(3) else None, []
    os.makedirs(creds, exist_ok=True)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(creds + "/session")
    if text is not None:
        Path(creds, "session").write_text(text)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(path)
    listener.listen()
    client = socket.socket(socket.AF_UNIX)
    client.connect(path)
    client.settimeout(2)
    moved = listener.detach()
    os.dup2(moved, 3)
    if moved != 3:
        os.close(moved)
    os.environ.update(LISTEN_PID=str(os.getpid()), LISTEN_FDS="1", CREDENTIALS_DIRECTORY=creds)
    try:
        with patched(d, record_stop=notes.append, mark_logged_out=lambda v: notes.append(v)), \
                patched(lin, _original={**lin._original, "serve_main": original or (lambda args: os.read(args.key_fd, 99).decode())}), \
                contextlib.redirect_stderr(io.StringIO()):
            result = lin.serve_main(SimpleNamespace())
        return result, notes, client.recv(1) == b""
    finally:
        client.close()
        os.close(3)
        if saved is not None:
            os.dup2(saved, 3)
            os.close(saved)
        for k in ("LISTEN_PID", "LISTEN_FDS", "CREDENTIALS_DIRECTORY"):
            del os.environ[k]


def fd_open(fd):
    try:
        os.fstat(fd)
        return True
    except OSError:
        return False


got = serve("")
check("serve: входа не было — выход 0, причина и отметка записаны, ждущий клиент закрыт", got[0] == 0 and "setup" in got[1][0] and got[1][1] is True and got[2])
check("serve: systemd не передал ключ — выход 1, это не «вход не выполнен»", serve(None) == (1, [], True))
check("serve: ключ приходит дескриптором, после остановки ждущих клиентов нет", serve("KEY") == ("KEY", [], True))

# --- systemctl и команды ---
calls = []
with patched(lin.subprocess, run=lambda a, **k: calls.append(a[1:]) or SimpleNamespace(returncode=0, stdout="", stderr="")), \
        patched(os, geteuid=lambda: 0), patched(d, check_installed=lambda: None), contextlib.redirect_stdout(io.StringIO()):
    lin.cmd_activate(None)
check("activate: сначала stop, потом start — зависшая служба перезапускается", [c[0] for c in calls] == ["stop", "reset-failed", "start"])
ran = []
with patched(os, geteuid=lambda: 1000, execv=lambda p, a: ran.append(a)), patched(lin, _original={**lin._original, "require_terminal": lambda c: None}):
    for cmd in ("login", "status", "kickstart"):
        lin.require_terminal(cmd)
check("sudo — только для команд человека, status и kickstart без него", len(ran) == 1 and ran[0][:3] == ["/usr/bin/sudo", "-k", d.INSTALL_ROOT + "/bin/tg-readd"])

said = io.StringIO()
with patched(os, geteuid=lambda: 1000), patched(d, PLIST_PATH=key), patched(lin, SOCKET=tmp + "/нет"), contextlib.redirect_stdout(said):
    code = lin.cmd_kickstart(None)
check("kickstart при выключенной службе: код 3 и команда для человека", code == 3 and "sudo" in said.getvalue())
Path(tmp, d.STATE_NAME).write_text("{}")
with patched(d, RUN_DIR=tmp), patched(os, geteuid=lambda: 1000):
    lin.state_save({"running": False})
check("state.json: группа пользователя читает (640), иначе значок ничего не узнает", os.stat(f"{tmp}/{d.STATE_NAME}").st_mode & 0o777 == 0o640)


def setup(accounts, kick, login_fails=False):
    did = []

    async def login(args):
        did.append("login")
        if login_fails:
            raise SystemExit("отказ")

    with patched(d, kc_read_ring=lambda: accounts and SimpleNamespace(accounts=accounts[0]), cmd_kickstart=lambda a: did.append("kick") or kick, cmd_login=login,
                 restart_after_key_change=lambda a: did.append("restart") or 0, _STOPPED_FOR_KEY=login_fails), patched(lin, input=lambda q: ""):
        with contextlib.suppress(SystemExit):
            did.append(lin.cmd_setup(None))
    return did


lin.input = input
check("setup: входит без входа, без аккаунтов и с отозванной сессией; рабочую не трогает", [setup(*x) for x in (
    (None, 0), ([[]], 0), ([[1]], 4), ([[1]], 0), ([[1]], 3))] == [
    ["login", "restart", 0], ["login", "restart", 0], ["kick", "login", "restart", 0], ["kick", 0], ["kick", 3]])
check("setup: вход не удался — остановленная служба поднята", setup([[1]], 4, True) == ["kick", "login", "restart"])

# --- Окно подтверждения (polkit) ---
access = d.tg_access


def polkit(code, client=(10, 20, 1000)):
    """(ответ, что запущено и что подано на stdin) при таком коде выхода."""
    ran = []

    async def window(argv, text=None, seconds=0):
        ran.append((argv, text))
        return code
    with patched(access, run_window=window):
        return asyncio.run(d.confirm_window()("вопрос", client)), ran


check("окно polkit: «да» — только свой код; обычный конец программы, сбой, сигнал, тайм-аут, нет программы — не «да»", [polkit(c)[0] for c in (
    lin.POLKIT_YES, lin.POLKIT_NO, lin.POLKIT_UNAVAILABLE, 0, 1, 2, -9, None, access.TIMEOUT, lin.POLKIT_UNASKED)]
      == [access.YES, access.NO, *[access.UNAVAILABLE] * 6, access.TIMEOUT, access.UNASKED])
check("окно polkit: служба на Linux считает текст окна разметкой", access.MARKUP is True)
check("окно polkit: клиент неизвестен — «недоступно», ничего не запущено", polkit(lin.POLKIT_YES, None) == (access.UNAVAILABLE, []))
argv, stdin_text = polkit(lin.POLKIT_YES)[1][0]
check("окно polkit: текст — через stdin, в аргументах его нет; Python и файл — из установки, -I", stdin_text == "вопрос" and "вопрос" not in " ".join(argv)
      and argv == [d.INSTALL_ROOT + "/python/bin/python3", "-I", os.path.realpath(lin.__file__), lin.POLKIT_COMMAND, "10,20,1000"])


# Системная шина на Python: проверяет настоящую libsystemd (Linux, CI), а без неё — порядок вызовов на подставной библиотеке
def fake_bus(path, answer, got):
    """Принять одно подключение: вход, Hello, затем CheckAuthorization: без окна — «нужен вопрос», с окном — answer = (is_authorized, is_challenge, детали)."""
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(path)
    listener.listen(1)

    def text(value):
        raw = value.encode()
        return struct.pack("<I", len(raw)) + raw + b"\0"

    def pad(raw, n):
        return raw + b"\0" * (-len(raw) % n)

    def reply(serial, signature, body, own):
        fields = b""
        for code, kind, value in ((5, "u", struct.pack("<I", serial)), (6, "s", text(":1.7")), (7, "s", text("org.freedesktop.DBus")),
                                  (8, "g", bytes([len(signature)]) + signature.encode() + b"\0")):
            fields = pad(fields, 8) + bytes([code, 1]) + kind.encode() + b"\0"
            fields = (pad(fields, 4) if kind != "g" else fields) + value
        return pad(struct.pack("<BBBBIII", ord("l"), 2, 0, 1, len(body), own, len(fields)) + fields, 8) + body

    def serve():
        conn, _ = listener.accept()
        with conn, conn.makefile("rb") as f:
            f.read(1)
            while (line := f.readline().strip()) != b"BEGIN":
                if line == b"AUTH EXTERNAL":
                    conn.sendall(b"DATA\r\n")
                elif line.startswith((b"AUTH EXTERNAL ", b"DATA")):
                    conn.sendall(b"OK " + b"0123456789abcdef" * 2 + b"\r\n")
                elif line == b"NEGOTIATE_UNIX_FD":
                    conn.sendall(b"AGREE_UNIX_FD\r\n")
                elif not line:
                    return
            for own in (1, 2, 3):
                head = f.read(16)
                if len(head) < 16:
                    return
                _, _, _, _, size, serial, fields = struct.unpack("<BBBBIII", head)
                names, body = f.read(fields + -fields % 8), f.read(size)
                if b"Hello" in names:
                    conn.sendall(reply(serial, "s", text(":1.7"), own))
                    continue
                got.extend((names, body))
                asks = struct.unpack("<I", body[-9:-5])[0]  # flags — перед пустой строкой cancellation_id
                allowed, challenge, details = answer if asks else (0, 1, [])
                items = b""
                for key in details:
                    items = pad(items, 8) + text(key)
                    items = pad(items, 4) + text("1")
                conn.sendall(reply(serial, "(bba{ss})", struct.pack("<III", allowed, challenge, len(items)) + b"\0" * 4 + items, own))
            f.read(1)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return listener, thread


def over_bus(answer, ask):
    """Ответ ask() с такой шиной и то, что шина получила."""
    folder, got = tempfile.mkdtemp(), []
    path = os.path.join(folder, "bus")
    listener, thread = fake_bus(path, answer, got)
    old = os.environ.get("DBUS_SYSTEM_BUS_ADDRESS")
    os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = "unix:path=" + path
    try:
        return ask(), got
    finally:
        if old is None:
            del os.environ["DBUS_SYSTEM_BUS_ADDRESS"]
        else:
            os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = old
        listener.close()
        thread.join(2)


class FakeSystemd:
    """libsystemd без Linux: записывает вызовы в порядке сборки сообщения и отдаёт ответ."""

    def __init__(self, answer, broken="", silent=(0, 1, [])):
        self.calls, self.broken = [], broken
        self.answers = [silent, answer]  # на вопрос без окна и с окном

    def take(self):
        allowed, challenge, details = self.answers.pop(0)
        self.read = [allowed, challenge, *(x for key in details for x in (key, "1"))]
        self.left = len(details)

    def __getattr__(self, name):
        def call(*args):
            what = name.removeprefix("sd_bus_").removeprefix("message_")
            if what == self.broken:
                return -13
            kind = args[1] if len(args) > 1 and isinstance(args[1], bytes) else None
            if what == "call":
                self.take()
            if what == "append_basic":
                p = args[2]
                value = ctypes.cast(p, ctypes.c_char_p).value.decode() if kind == b"s" else p._obj.value
                self.calls.append((kind.decode(), value))
            elif what in ("open_container", "new_method_call"):
                self.calls.append((what, *args[1 if what == "open_container" else 2:]))
            elif what == "close_container":
                self.calls.append(what)
            elif what == "enter_container" and kind == b"e":
                self.left -= 1
                return int(self.left >= 0)
            elif what == "read_basic":
                value = self.read.pop(0)
                args[2]._obj.value = value.encode() if isinstance(value, str) else value
            return 1
        self.__dict__[name] = call
        return call


CLIENT, QUESTION = (4321, 987654321012, 1000), "TG: «привет» 👍"
ANSWERS = [((1, 0, []), lin.POLKIT_YES), ((0, 0, []), lin.POLKIT_NO), ((0, 1, []), lin.POLKIT_UNAVAILABLE), ((0, 1, ["polkit.dismissed"]), lin.POLKIT_NO),
           ((0, 0, ["polkit.result", "polkit.dismissed"]), lin.POLKIT_NO)]
check("polkit: ответы «можно», «нельзя», «спросить некому», «окно закрыто»", [lin.polkit_ask(QUESTION, CLIENT, FakeSystemd(a)) for a, _ in ANSWERS]
      == [want for _, want in ANSWERS])
fake = FakeSystemd((1, 0, []))
lin.polkit_ask(QUESTION, CLIENT, fake)
values = [c for c in fake.calls if c[0] in ("s", "u", "t", "i")]
check("polkit: процесс клиента, действие, текст в details, сначала без окна, потом с окном; все контейнеры закрыты", values == [x for flags in (0, 1) for x in [
    ("s", "unix-process"), ("s", "pid"), ("u", 4321), ("s", "start-time"), ("t", 987654321012), ("s", "uid"), ("i", 1000), ("s", lin.ACTION),
    ("s", "text"), ("s", QUESTION), ("u", flags), ("s", "")]] and fake.calls.count("close_container") == sum(c[0] == "open_container" for c in fake.calls))


for label, silent, want in (("разрешает без вопроса", (1, 0, []), lin.POLKIT_UNASKED), ("запрещает без вопроса", (0, 0, []), lin.POLKIT_UNAVAILABLE)):
    fake = FakeSystemd((1, 0, []), silent=silent)
    check(f"polkit: правило {label} — не «да», окна нет", lin.polkit_ask(QUESTION, CLIENT, fake) == want and ("u", 1) not in fake.calls)


def main_code(ask):
    with patched(lin, polkit_ask=ask), patched(sys, stdin=SimpleNamespace(buffer=io.BytesIO(QUESTION.encode()))), contextlib.redirect_stderr(io.StringIO()) as err:
        return lin.polkit_main("1,2,3"), err.getvalue()


def broken_ask(text, client):
    return lin.Bus(FakeSystemd((1, 0, []), "open_system"))


check("polkit: шина недоступна — «недоступно», текста вопроса в ошибке нет", main_code(broken_ask) == (lin.POLKIT_UNAVAILABLE, "polkit: PermissionError\n"))
check("polkit: текст и клиент доходят до вопроса", main_code(lambda text, client: (text, client))[0] == (QUESTION, (1, 2, 3)))
if sys.platform == "linux":
    try:
        ctypes.CDLL("libsystemd.so.0")
        real_bus = True
    except OSError:
        real_bus = False
    if real_bus:
        results = [over_bus(a, lambda: lin.polkit_ask(QUESTION, CLIENT)) for a, _ in ANSWERS]
        names, body = results[0][1][-2:]
        check("polkit: настоящая libsystemd — запрос собран по описанию D-Bus, ответы разобраны", [r for r, _ in results] == [want for _, want in ANSWERS]
              and b"(sa{sv})sa{ss}us" in names and b"CheckAuthorization" in names and QUESTION.encode() in body and lin.ACTION.encode() in body)
    else:
        print("SKIP polkit: нет libsystemd.so.0")


class PeerSocket:
    def __init__(self, uid):
        self.uid = uid

    def getsockopt(self, *_):
        return struct.pack("3i", os.getpid(), self.uid, 0)


with patched(lin, owner=lambda: SimpleNamespace(pw_uid=os.getuid())):
    peer_socket = getattr(socket, "SO_PEERCRED", None)
    if peer_socket is None:
        socket.SO_PEERCRED = 17
    found = lin.peer_process(PeerSocket(os.getuid()))
    check("окно polkit: свой процесс опознан (Linux); root и чужой пользователь — нет", (found is None or found[0] == os.getpid() and found[2] == os.getuid())
          and (found is not None or not os.path.exists("/proc/self/stat")) and lin.peer_process(PeerSocket(0)) is None
          and lin.peer_process(PeerSocket(os.getuid() + 1)) is None)
    if peer_socket is None:
        del socket.SO_PEERCRED
policy_text = (ROOT / "install" / inst.POLICY).read_text(encoding="utf-8")
check("действие polkit: пароль каждый раз (без _keep), текст показан, спрашивать может только служба", policy_text.count(">auth_self<") == 3 and "auth_self_keep" not in policy_text
      and "$(text)" in policy_text and "unix-user:tg-read<" in policy_text and f'id="{lin.ACTION}"' in policy_text and inst.POLICY == lin.ACTION + ".policy")
check("режим: файл в /etc/tg-read, перезапускает root", lin.ETC + "/access" == d.ACCESS_FILE and d.ACCESS_AS_ROOT)

# --- Установщик ---
service, sock = ((ROOT / "install" / f"tg-readd.{x}.in").read_text(encoding="utf-8") for x in ("service", "socket"))
need = ("User=tg-read", "LoadCredential=session:/etc/tg-read/session", "NoNewPrivileges=yes", "ProtectSystem=strict", "ProtectHome=yes",
        "CapabilityBoundingSet=\n", "LimitCORE=0")
check("служба: отдельный пользователь, ключ через LoadCredential, ограничения на месте", all(x in service for x in need))
check("сокет: права 600, владелец — пользователь", "SocketMode=0600" in sock and "SocketUser=@OWNER_UID@" in sock)
check("пути установщика и службы совпадают", inst.ROOT == d.INSTALL_ROOT and inst.ETC == lin.ETC and inst.UNITS == lin.UNITS
      and inst.DATA_DIRS == (d.RUN_DIR, d.LOG_DIR) and tray.TOOL == inst.ROOT + "/bin/tg-readd" and tray.SOCKET == lin.SOCKET)
common = inst.load_common()
rows = {r[0]: r for r in map(str.split, (ROOT / "install/python-standalone.txt").read_text().splitlines()) if len(r) == 3}
check("Python для Linux: x86_64 и arm64, HTTPS GitHub и sha256", all(
    rows[a][1].startswith("https://github.com/") and re.fullmatch(r"[0-9a-f]{64}", rows[a][2]) for a in ("x86_64-linux", "aarch64-linux")))
check("файлы Linux под root входят в SHA256SUMS", {"tg_readd_linux.py", "install/install_linux.py", "install/tg-readd.service.in",
                                                    "install/tg-readd.socket.in",
                                                    "install/local.tg-read.confirm.policy"} <= set(common.PYTHON_MODULE_FILES))
inst.write_new(tmp, "unit", b"x", 0o644)
check("запись файла: права и содержимое", Path(tmp, "unit").read_bytes() == b"x" and os.stat(tmp + "/unit").st_mode & 0o777 == 0o644)
with patched(inst, current_owner=lambda: 1001, check_system=lambda: None):
    inst.c = common
    try:
        inst.install(me)
        said = ""
    except common.Stop as e:
        said = str(e)
check("установка поверх чужой — отказ", "другого пользователя" in said)


def place(broken=False, installed=True, polkit=True):
    """place() во временных папках: (сообщение, версия на месте, юнит на месте, права ключа, вызовы systemctl)."""
    base = tempfile.mkdtemp(dir=tmp)
    root, units, etc, work = (f"{base}/{x}" for x in ("opt", "units", "etc", "work"))
    policies = base + "/polkit"
    for folder in (units, etc, work, work + "/tree", *([policies] if polkit else [])):
        os.mkdir(folder)
    Path(work, "tree/version").write_text("new")
    if installed:
        os.mkdir(root)
        Path(root, "version").write_text("old")
        for u in inst.UNITS:
            Path(units, u).write_text("old")
        if polkit:
            Path(policies, inst.POLICY).write_text("old")
    log = []

    def systemctl(*args, check=True):
        log.append(args[0])
        if broken == "ctrl-c" and len(log) == 1:
            raise KeyboardInterrupt
        bad = broken and args[0] == "show"
        return SimpleNamespace(stdout="Result=exit-code\nActiveState=activating\n" if bad else "Result=success\nActiveState=inactive\n")

    said = ""
    with patched(inst, ROOT=root, UNIT_DIR=units, ETC=etc, POLICY_DIR=policies, SETTLE=0, systemctl=systemctl, tool=lambda n: None), \
            patched(common, open_trusted_dir=lambda p, create_last=False: os.open(p, os.O_RDONLY)), \
            patched(inst.pwd, getpwnam=lambda n: SimpleNamespace(pw_uid=990)), contextlib.redirect_stdout(io.StringIO()):
        try:
            inst.place(work, me, dict.fromkeys(inst.UNITS, "new"), b"new")
        except (common.Stop, KeyboardInterrupt) as e:
            said = str(e)
            log.append("SIGINT" if signal.getsignal(signal.SIGINT) == signal.SIG_IGN else "")
        finally:
            signal.signal(signal.SIGINT, signal.default_int_handler)
    policy.append(Path(policies, inst.POLICY).read_text() if os.path.exists(f"{policies}/{inst.POLICY}") else None)
    return said, Path(root, "version").read_text(), Path(units, inst.UNITS[1]).read_text(), os.stat(etc + "/session").st_mode & 0o777, log


policy = []  # действие polkit после каждой установки
got = place()
check("установщик: новая версия на месте, пустой ключ — права 600", got[:4] == ("", "new", "new", 0o600))
got = place(broken=True)
check("установщик: служба упала при старте — прежняя версия и юниты возвращены и запущены, отказ понятен",
      "journalctl" in got[0] and got[1:3] == ("old", "old") and got[4][-2:] == ["start", "SIGINT"])
got = place(broken="ctrl-c")
check("установщик: Ctrl+C при остановке службы — прежняя версия снова запущена", got[1:3] == ("old", "old") and got[4][-2:] == ["start", "SIGINT"])
got = place(broken=True, installed=False)
check("установщик: первая установка с упавшей службой — отказ, а не «Готово»", "не запустилась" in got[0])
check("установщик: действие polkit поставлено; при откате возвращено прежнее, после неудачной первой установки убрано", policy == ["new", "old", "old", None])
check("установщик: polkit нет — чтение всё равно ставится", place(polkit=False)[:3] == ("", "new", "new") and policy[-1] is None)

work = tempfile.mkdtemp(dir=tmp)
os.mkdir(work + "/repo.git")


def fake_run(args, **kwargs):
    if "archive" in args:
        import tarfile as t
        with t.open(work + "/src.tar", "w") as tar:
            tar.add(ROOT / "install/python-standalone.txt", "install/python-standalone.txt")
    elif "-o" in args:
        Path(work, "python.tgz").write_bytes(b"not python")
    return SimpleNamespace(stdout=b"", returncode=0)


with patched(common, run=fake_run, fetch_github=lambda *a: None, gh_token=lambda *a: "", confirm=lambda q: True, verify_manifest=lambda *a: None), \
        patched(inst, ROOT=tmp + "/нет"), patched(inst.platform, machine=lambda: "x86_64"), contextlib.redirect_stdout(io.StringIO()), \
        patched(inst.subprocess, run=lambda *a, **k: SimpleNamespace(stdout="commit\n", returncode=0)):
    try:
        inst.build(work, me, "a" * 40, "")
        said = ""
    except common.Stop as e:
        said = str(e)
check("установщик: архив Python с другим sha256 — отказ до распаковки", "sha256 архива Python" in said and not os.path.exists(work + "/tree"))

old_work = tempfile.mkdtemp(dir=tmp)
os.mkdir(old_work + "/repo.git")


def old_commit(args, **kwargs):
    if "archive" in args:
        import tarfile as t
        with t.open(old_work + "/src.tar", "w") as tar:
            for rel in (common.MANIFEST, *common.PYTHON_MODULE_FILES):
                if rel != "tg_access.py":
                    tar.add(ROOT / rel, rel)
    return SimpleNamespace(stdout=b"", returncode=0)


with patched(common, run=old_commit, fetch_github=lambda *a: None, gh_token=lambda *a: "", confirm=lambda q: True), \
        patched(inst, ROOT=tmp + "/нет"), contextlib.redirect_stdout(io.StringIO()), \
        patched(inst.subprocess, run=lambda *a, **k: SimpleNamespace(stdout="commit\n", returncode=0)):
    try:
        inst.build(old_work, me, "a" * 40, "")
        said = ""
    except common.Stop as e:
        said = str(e)
check("установщик: коммит старше установщика — понятный отказ до сборки", "нет tg_access.py" in said and "старше установщика" in said
      and not os.path.exists(old_work + "/tree"))

script = (ROOT / "install/get-linux.sh").read_text(encoding="utf-8")
line = next(x[1:].strip() for x in script.splitlines() if x.startswith("#   /usr/bin/env"))
check("строка установки в README и get-linux.sh одна", line in (ROOT / "README.md").read_text(encoding="utf-8"))

# --- Значок ---
state, unit = os.path.join(tmp, "state.json"), os.path.join(tmp, "unit")


def probe(data, status=None, installed=True):
    Path(state).write_text(json.dumps(data))
    asked = []
    with patched(tray, STATE=state, UNIT=unit if installed else unit + "-нет"):
        return tray.probe(lambda: asked.append(1) or status), len(asked)


run = {"running": True, "pid": os.getpid()}
check("значок: остановленную службу не спрашивает — подключение подняло бы её", [probe(x) for x in (
    {}, {"running": False}, {"gave_up": True}, {"logged_out": True, "gave_up": True}, {"running": True, "pid": 0}, {"auth_lost_by": {"b": {}, "a": {}}})] == [
    (("never_started", None, None), 0), (("stopped", None, None), 0), (("gave_up", None, None), 0), (("logged_out", None, None), 0),
    (("stopped", None, None), 0), (("needs_login", ["a", "b"], None), 0)] and probe(run, installed=False) == (("not_installed", None, None), 0))
check("значок: состояния запущенной службы", [probe(run, s)[0] for s in (
    None, {"online": True}, {"ready_at": 5, "access": "full"}, {"access": "write"}, {"online": False, "last_ok": 1, "offline_since": 7, "access": "admin"},
    {"online": True, "accounts": [{"name": "x", "auth_lost": {}}, {"name": "y", "auth_lost": {"at": 1}}]})] == [
    ("silent", None, None), ("ready", None, "read"), ("ready", None, "full"), ("connecting", None, "write"), ("offline", 7, "read"), ("needs_login", ["y"], "read")])
check("значок: у каждого режима есть слова", set(tray.ACCESS) == set(d.tg_access.MODES))
check("значок: у каждого состояния есть слова и картинка", all(
    os.path.exists(tray.Tray.picture(tray.icon(s, w))) and tray.title(s, None) for s in tray.TITLES for w in (True, False)))
folder = os.path.join(tmp, "activity")
os.mkdir(folder)
for name, data in {"1.json": {"cmd": "history", "started": 5, "pid": os.getpid(), "chat": "Чат", "by": "Codex"}, "2.json": {"cmd": "chats", "started": 1, "pid": 0},
                   "3.json": [1], "recent.json": {"recent": [
                       {"cmd": "search", "started": 0, "ended": 30, "ok": False, "why": ""}, {"cmd": "search", "started": 1, "ended": 40, "ok": False, "why": ""},
                       {"cmd": 1}, {"cmd": "status", "started": 1, "ended": 2, "ok": True}, {"cmd": "новая", "started": 2, "ended": 9}]}}.items():
    Path(folder, name).write_text(json.dumps(data))
now, recent = tray.readings(folder, 100)
check("значок: чтения старше 7 дней не показаны", tray.readings(folder, 7 * 86400 + 20)[1] == recent[1:] and tray.readings(folder)[1] == [])
check("значок: чтения из будущего не показаны", tray.readings(folder, 20 - 86400)[1] == recent[:1])
check("значок: идёт только живое чтение, недавние — новые сверху, мусор пропущен", [r["started"] for r in now] == [5] and [r["cmd"] for r in recent] == ["новая", "search"])
check("значок: фразы", tray.phrase(now[0], 0) == "Читает: «Чат» · Codex" and tray.phrase(recent[1], 1, 100) == "Поиск сообщений · запуск из терминала · подряд: 2 · 1 мин назад · не удалось"
      and tray.phrase({**now[0], "why": "Сверяю время встречи"}, 0) == "Читает: «Чат» · Сверяю время встречи · Codex"
      and tray.phrase(recent[0], 1, 100) == "Чтение · 1 мин назад")
check("значок: нет папки activity — пусто", tray.readings(folder + "-нет") == ([], []))
odd = '/home/a "b"/tg_read_mcp.py'
toml = tomllib.loads(tray.config("Codex и ChatGPT", "/u v", odd))["mcp_servers"]["tg-read"]
check("настройка ассистента: годные JSON и TOML, путь с кавычками цел", toml["command"] == "/u v" and toml["args"][-1] == odd
      and json.loads(tray.config("Claude Desktop", "/uv", odd))["mcpServers"]["tg-read"]["args"][-1] == odd)
check("настройка ассистента: uv не читает настройки чужой папки", "--no-config" in toml["args"]
      and toml["args"][toml["args"].index("--directory") + 1] == os.path.dirname(odd))
have = lambda *names: (lambda n: "/usr/bin/" + n if n in names else None)  # noqa: E731
check("терминал: подходящий из установленных, без него — подсказка", tray.terminal_command(["reset"], have("xterm", "konsole"))[:2] == ["/usr/bin/konsole", "-e"]
      and tray.terminal_command(["reset"], have("foot"))[1] == "/bin/sh" and tray.terminal_command(["reset"], have()) is None
      and tray.terminal_command(["login", "--qr"], have("xterm"))[-3:] == [tray.TOOL, "login", "--qr"])

print("\nFAILS:", fails)
sys.exit(1 if fails else 0)
