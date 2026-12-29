"""tg-read на Linux: та же служба tg_readd.py, но ключ, запуск и пути — средствами systemd. Проверки «только чтение» не меняются.

  - Ключ — файл /etc/tg-read/session (root, 600). Программы пользователя прочитать его не могут: нужен пароль sudo.
  - Служба tg-readd.service работает от отдельного системного пользователя tg-read; копию ключа ей даёт systemd (LoadCredential),
    сам файл она ни прочитать, ни изменить не может.
  - Сокет /run/tg-read/tg-readd.sock открывает systemd (tg-readd.socket): владелец — пользователь, для которого ставили, права 600.
    Подключение поднимает остановленную службу, поэтому kickstart работает без sudo.
  - Режим доступа — файл /etc/tg-read/access (root); подтверждение действий — окно polkit в сеансе того, чей клиент прислал запрос.
  - Состояние /var/lib/tg-read и журнал /var/log/tg-read пишет служба, читает группа пользователя: в них нет ни ключа, ни переписки.

Файл подменяет в модуле tg_readd только то, что в macOS делают Связка ключей, хранитель и launchd.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))  # -I убирает папку скрипта из путей

import argparse
import asyncio
import contextlib
import ctypes
import pwd
import secrets
import socket
import struct
import subprocess

import tg_readd as d

ETC = "/etc/tg-read"
KEY_FILE = ETC + "/session"
ACTION = "local.tg-read.confirm"  # действие polkit: /usr/share/polkit-1/actions/local.tg-read.confirm.policy
PYTHON = d.INSTALL_ROOT + "/python/bin/python3"
OWNER_FILE = ETC + "/owner"  # uid пользователя, для которого поставлена служба
SOCKET = "/run/tg-read/tg-readd.sock"
UNITS = ("tg-readd.socket", "tg-readd.service")
SERVICE_USER = "tg-read"
SYSTEMCTL, SUDO = "/usr/bin/systemctl", "/usr/bin/sudo"
NEEDS_ROOT = ("login", "logout", "setup", "stop", "reset", "activate")
_original = {name: getattr(d, name) for name in ("state_save", "setup_logging", "serve_main", "forget_client_cache", "require_terminal",
                                                 "cmd_kickstart")}


def owner():
    try:
        with open(OWNER_FILE, encoding="ascii") as f:
            return pwd.getpwuid(int(f.read()))
    except (OSError, ValueError, KeyError):
        raise SystemExit("Не найден пользователь, для которого поставлен tg-read: переустановите (README, «Linux»).") from None


def as_user(uid, gid, action):
    """Выполнить action от имени пользователя, а не root: в его папках ссылку могли подставить, и root испортил бы чужой файл."""
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            os.setgroups([])
            os.setgid(gid)
            os.setuid(uid)
            action()
            code = 0
        finally:
            os._exit(code)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 0


# --- Ключ ----------------------------------------------------------------------------------------------------------------------
# Пустой файл — входа не было. Запасной записи нет: замена файла неделима.


def need_root():
    if os.geteuid() != 0:
        raise SystemExit("Ключ tg-read доступен только через sudo.")


def kc_read(service=d.SERVICE):
    if service != d.SERVICE:
        return None
    need_root()
    try:
        with open(KEY_FILE, encoding="ascii") as f:
            return f.read().strip() or None
    except FileNotFoundError:
        return None


def kc_exists(service=d.SERVICE):
    return kc_read(service) is not None


def kc_write(value):
    need_root()
    if isinstance(value, d.Keyring):
        value = d.format_key(value)
    if len(value) > d.KEY_LIMIT:
        raise SystemExit(f"запись длиннее {d.KEY_LIMIT} знаков — не сохраняю (уберите аккаунт: tg-readd logout --account ИМЯ)")
    tmp = f"{KEY_FILE}.{secrets.token_hex(8)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(value)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, KEY_FILE)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def kc_delete(service=d.SERVICE):
    if service == d.SERVICE:
        kc_write("")


# --- Состояние и журнал ---------------------------------------------------------------------------------------------------------


def state_save(data, name=d.STATE_NAME):
    def save():
        _original["state_save"](data, name)
        os.chmod(d.run_path(name), 0o640)

    if os.geteuid() != 0:
        return save()
    if not as_user(pwd.getpwnam(SERVICE_USER).pw_uid, owner().pw_gid, save):
        raise SystemExit(f"Не удалось записать состояние службы в {d.RUN_DIR}.")


def setup_logging():
    _original["setup_logging"]()
    os.umask(0o027)  # новый файл журнала после ротации пользователь тоже должен прочитать
    os.chmod(os.path.join(d.LOG_DIR, d.LOG_NAME), 0o640)


def forget_client_cache(name=d.DEFAULT_NAME):
    who = owner()

    def forget():
        d.CACHE_DIR = os.path.join(who.pw_dir, ".cache", "tg-read")
        d.forget_auth_lost = lambda _: None  # это состояние службы, ниже
        _original["forget_client_cache"](name)

    as_user(who.pw_uid, who.pw_gid, forget)
    d.forget_auth_lost(name)


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except PermissionError:  # служба работает от другого пользователя
        return True
    except (OSError, TypeError, ValueError):
        return False
    return True


def peer_ok(uid):
    return uid is not None and uid in (0, owner().pw_uid)


# --- systemd --------------------------------------------------------------------------------------------------------------------


def launchctl(action, *_):
    """Те же действия, что у launchd: bootout — выключить службу с сокетом, bootstrap и kickstart — включить."""
    if os.geteuid() != 0:  # сокет уже открыт, и служба поднимается от подключения (cmd_kickstart это проверил)
        asyncio.run(d.request_socket("hello", timeout=1))
        return subprocess.CompletedProcess(action, 0, "", "")
    if action == "print":
        return subprocess.run([SYSTEMCTL, "is-active", "--quiet", UNITS[0]], capture_output=True, text=True, check=False)
    if action != "bootout":
        subprocess.run([SYSTEMCTL, "reset-failed", *UNITS], capture_output=True, check=False)
    return subprocess.run([SYSTEMCTL, "stop" if action == "bootout" else "start", *UNITS], capture_output=True, text=True, check=False)


def serve_main(args):
    """Ключ — из LoadCredential, сокет — от systemd. Отказ при старте (нет входа, серия сбоев) не должен оставить в сокете ждущих
    клиентов: из-за них systemd тут же поднял бы службу снова."""
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        raise SystemExit("serve запускает только systemd (tg-readd.service)")
    args.listen_fd = 3
    waiting = socket.socket(fileno=os.dup(3))
    try:
        try:
            args.key_fd = os.open(os.path.join(os.environ["CREDENTIALS_DIRECTORY"], "session"), os.O_RDONLY | os.O_CLOEXEC)
        except (KeyError, FileNotFoundError):
            print("systemd не передал службе ключ (LoadCredential): проверьте journalctl -b.", file=sys.stderr)
            return 1
        if os.fstat(args.key_fd).st_size == 0:
            d.record_stop("входа в Telegram ещё не было, войти — tg-readd setup")
            d.mark_logged_out(True)
            return 0
        return _original["serve_main"](args)
    finally:
        waiting.setblocking(False)
        with contextlib.suppress(OSError):
            while True:
                waiting.accept()[0].close()


# --- Команды --------------------------------------------------------------------------------------------------------------------


def require_terminal(cmd):
    _original["require_terminal"](cmd)
    if cmd in NEEDS_ROOT and os.geteuid() != 0:
        os.execv(SUDO, [SUDO, "-k", d.INSTALL_ROOT + "/bin/tg-readd", *sys.argv[1:]])


def cmd_kickstart(args):
    if os.geteuid() != 0 and os.path.exists(d.PLIST_PATH) and not os.path.exists(SOCKET):
        print("Служба tg-read выключена. Включить (делает пользователь): sudo /usr/local/opt/tg-readd/bin/tg-readd kickstart")
        return 3
    return _original["cmd_kickstart"](args)


def cmd_activate(args):
    d.check_installed()
    launchctl("bootout")  # зависшую службу это перезапускает
    r = launchctl("bootstrap")
    if r.returncode != 0:
        raise SystemExit("systemctl start не удался: " + (r.stderr.strip()[:200] or str(r.returncode)))
    print("Служба tg-read включена.")
    return 0


def run_lock_key(args):
    print("На Linux это не нужно: ключ лежит в файле root.")
    return 0


def cmd_setup(args):
    """Войти, если входа нет или Telegram его больше не принимает; иначе только проверить, что служба работает."""
    ring = d.kc_read_ring()
    if ring and ring.accounts:
        code = d.cmd_kickstart(args)
        if code != 4:  # 4 — Telegram не принимает сессию
            return code
    qr = input("Телефон, где открыт Telegram, под рукой? Enter — войти по QR-коду, н — по номеру и коду: ").strip().lower()
    try:
        asyncio.run(d.cmd_login(argparse.Namespace(account=None, qr=qr not in ("н", "нет", "n", "no"))))
    except BaseException:
        if d._STOPPED_FOR_KEY:  # вход остановил службу, а сам не удался
            d.restart_after_key_change(args)
        raise
    return d.restart_after_key_change(args)


# --- Окно подтверждения ----------------------------------------------------------------------------------------------------------


def peer_process(sock):
    """(pid, время старта, uid) клиента: polkit покажет окно в его сеансе. Время старта — чтобы вопрос не достался другому процессу
    с тем же pid. Только для владельца: на действия root polkit отвечает «можно» без окна."""
    try:
        pid, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid == 0 or uid != owner().pw_uid or os.stat(f"/proc/{pid}").st_uid != uid:
            return None
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
            started = int(f.read().rpartition(")")[2].split()[19])  # поле 22; имя программы в скобках может содержать что угодно
        return pid, started, uid
    except (OSError, ValueError, IndexError, AttributeError, struct.error, SystemExit):
        return None


POLKIT_COMMAND = "polkit-ask"  # внутренняя: polkit_main
POLKIT_YES, POLKIT_NO, POLKIT_UNAVAILABLE, POLKIT_UNASKED = 10, 11, 12, 13  # не 0 и 1: так Python кончает и без ответа


class Bus:
    """Вызов D-Bus через libsystemd (sd-bus): она есть везде, где есть systemd, и новой зависимости не нужно. Только функции с постоянным
    числом аргументов: переменное число ctypes передаёт не на всякой архитектуре. Ошибка — OSError."""

    TYPES = {"s": ctypes.c_char_p, "u": ctypes.c_uint32, "t": ctypes.c_uint64, "i": ctypes.c_int32, "b": ctypes.c_int}

    def __init__(self, lib=None):
        self.lib = lib or ctypes.CDLL("libsystemd.so.0")
        ptr, text, where = ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)
        for name, args in {"sd_bus_open_system": [where], "sd_bus_message_new_method_call": [ptr, where, text, text, text, text],
                           "sd_bus_message_append_basic": [ptr, ctypes.c_char, ptr], "sd_bus_message_open_container": [ptr, ctypes.c_char, text],
                           "sd_bus_message_close_container": [ptr], "sd_bus_call": [ptr, ptr, ctypes.c_uint64, ptr, where],
                           "sd_bus_message_enter_container": [ptr, ctypes.c_char, text], "sd_bus_message_exit_container": [ptr],
                           "sd_bus_message_read_basic": [ptr, ctypes.c_char, ptr]}.items():
            f = getattr(self.lib, name)
            f.argtypes, f.restype = args, ctypes.c_int
        self.bus = self.do("open_system", new=True)

    def do(self, name, *args, new=False):
        """Вызвать sd_bus_<name>; new — последний аргумент принимает указатель, его и вернуть."""
        made = ctypes.c_void_p()
        code = getattr(self.lib, "sd_bus_" + name)(*args, *([ctypes.byref(made)] if new else []))
        if code < 0:
            raise OSError(-code, f"sd_bus_{name}: {os.strerror(-code)}")
        return made if new else code

    def put(self, m, kind, value):
        if kind == "s":  # строка передаётся сама, остальное — указателем на значение
            return self.do("message_append_basic", m, b"s", ctypes.cast(ctypes.c_char_p(value.encode()), ctypes.c_void_p))
        return self.do("message_append_basic", m, kind.encode(), ctypes.byref(self.TYPES[kind](value)))

    @contextlib.contextmanager
    def inside(self, m, kind, contents):
        self.do("message_open_container", m, kind, contents)
        yield
        self.do("message_close_container", m)

    def get(self, m, kind):
        value = self.TYPES[kind]()
        self.do("message_read_basic", m, kind.encode(), ctypes.byref(value))
        return value.value


def polkit_ask(text, client, lib=None):
    """Спросить человека. Сначала — без окна: правило polkit может разрешать действие само, и такое «да» человек не давал."""
    bus = Bus(lib)
    allowed, challenge, _ = check_authorization(bus, text, client, 0, 10)
    if allowed:
        return POLKIT_UNASKED
    if not challenge:  # правило запрещает: окна не будет
        return POLKIT_UNAVAILABLE
    allowed, challenge, details = check_authorization(bus, text, client, 1, d.tg_access.CONFIRM_TIME + 30)
    if allowed:
        return POLKIT_YES
    # Окно закрыли — это «нет»; иначе challenge значит, что спросить было некому (нет агента)
    return POLKIT_UNAVAILABLE if challenge and b"polkit.dismissed" not in details else POLKIT_NO


def check_authorization(bus, text, client, flags, seconds):
    """CheckAuthorization у polkit: (можно, нужен вопрос, подробности); flags 1 — показать окно. Текст идёт прямо службе polkit по системной
    шине: в аргументах программ его нет."""
    pid, started, uid = client
    m = ctypes.c_void_p()
    bus.do("message_new_method_call", bus.bus, ctypes.byref(m), b"org.freedesktop.PolicyKit1", b"/org/freedesktop/PolicyKit1/Authority",
           b"org.freedesktop.PolicyKit1.Authority", b"CheckAuthorization")
    with bus.inside(m, b"r", b"sa{sv}"):
        bus.put(m, "s", "unix-process")
        with bus.inside(m, b"a", b"{sv}"):
            for key, kind, value in (("pid", "u", pid), ("start-time", "t", started), ("uid", "i", uid)):
                with bus.inside(m, b"e", b"sv"):
                    bus.put(m, "s", key)
                    with bus.inside(m, b"v", kind.encode()):
                        bus.put(m, kind, value)
    bus.put(m, "s", ACTION)
    with bus.inside(m, b"a", b"{ss}"), bus.inside(m, b"e", b"ss"):
        bus.put(m, "s", "text")
        bus.put(m, "s", text)
    bus.put(m, "u", flags)  # 1 — AllowUserInteraction
    bus.put(m, "s", "")  # отмена не нужна: окно закрывается, когда эта программа отключается от шины
    reply = bus.do("call", bus.bus, m, seconds * 1_000_000, None, new=True)
    bus.do("message_enter_container", reply, b"r", b"bba{ss}")
    allowed, challenge = bus.get(reply, "b"), bus.get(reply, "b")
    details = {}
    bus.do("message_enter_container", reply, b"a", b"{ss}")
    while bus.do("message_enter_container", reply, b"e", b"ss") > 0:
        key, value = bus.get(reply, "s"), bus.get(reply, "s")
        details[key] = value
        bus.do("message_exit_container", reply)
    return allowed, challenge, details


def polkit_main(client):
    """Отдельная программа на один вопрос: её можно остановить вместе с окном, а сбой в чужой библиотеке не уронит службу с ключом. Текст —
    из stdin; ответ — код выхода, любой другой — «недоступно»."""
    try:
        return polkit_ask(sys.stdin.buffer.read().decode(), tuple(map(int, client.split(","))))
    except (OSError, ValueError, AttributeError) as e:  # нет шины, polkit или библиотеки; в тексте ошибки вопроса нет
        print(f"polkit: {type(e).__name__}", file=sys.stderr)
        return POLKIT_UNAVAILABLE


async def confirm(text, client):
    access = d.tg_access
    if client is None:
        return access.UNAVAILABLE
    code = await access.run_window([PYTHON, "-I", os.path.realpath(__file__), POLKIT_COMMAND, ",".join(map(str, client))], text)
    return {POLKIT_YES: access.YES, POLKIT_NO: access.NO, POLKIT_UNASKED: access.UNASKED, access.TIMEOUT: access.TIMEOUT}.get(code, access.UNAVAILABLE)


d.SYSTEM = "Linux"
d.KEY_SAVED = f"в {KEY_FILE}, прочитать его можно только через sudo"
d.RUN_DIR, d.LOG_DIR = "/var/lib/tg-read", "/var/log/tg-read"
d.SOCK_NAME = SOCKET  # абсолютный путь: os.path.join с папкой состояния даёт его же
d.PLIST_PATH = "/etc/systemd/system/" + UNITS[1]
d.ensure_dir = lambda path: path  # папки с их правами создаёт systemd
d.notify = lambda text: None  # у службы нет рабочего стола; о состоянии говорит значок
d.ACCESS_FILE = ETC + "/access"
d.ACCESS_AS_ROOT = True  # служба системная: перезапускает её тот же sudo, что записал режим
d.confirm_window = lambda: confirm
if d.tg_access:
    d.tg_access.MARKUP = True  # часть окон polkit рисует текст с разметкой: «<b>» и «&amp;» человек увидел бы не так
d.guardian_instances = lambda: []
d.expect_window = lambda cmd: None
d.kc_replace = kc_write
for _name in ("kc_read", "kc_exists", "kc_write", "kc_delete", "state_save", "setup_logging", "forget_client_cache", "pid_alive", "peer_ok",
              "peer_process", "launchctl", "serve_main", "require_terminal", "cmd_kickstart", "cmd_activate", "run_lock_key", "cmd_setup"):
    setattr(d, _name, globals()[_name])


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == POLKIT_COMMAND:
        sys.exit(polkit_main(sys.argv[2]))
    d.main()
