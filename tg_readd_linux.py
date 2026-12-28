"""tg-read на Linux: та же служба tg_readd.py, но ключ, запуск и пути — средствами systemd. Проверки «только чтение» не меняются.

  - Ключ — файл /etc/tg-read/session (root, 600). Программы пользователя прочитать его не могут: нужен пароль sudo.
  - Служба tg-readd.service работает от отдельного системного пользователя tg-read; копию ключа ей даёт systemd (LoadCredential),
    сам файл она ни прочитать, ни изменить не может.
  - Сокет /run/tg-read/tg-readd.sock открывает systemd (tg-readd.socket): владелец — пользователь, для которого ставили, права 600.
    Подключение поднимает остановленную службу, поэтому kickstart работает без sudo.
  - Состояние /var/lib/tg-read и журнал /var/log/tg-read пишет служба, читает группа пользователя: в них нет ни ключа, ни переписки.

Файл подменяет в модуле tg_readd только то, что в macOS делают Связка ключей, хранитель и launchd.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))  # -I убирает папку скрипта из путей

import argparse
import asyncio
import contextlib
import pwd
import secrets
import socket
import subprocess

import tg_readd as d

ETC = "/etc/tg-read"
KEY_FILE = ETC + "/session"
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


d.SYSTEM = "Linux"
d.KEY_SAVED = f"в {KEY_FILE}, прочитать его можно только через sudo"
d.RUN_DIR, d.LOG_DIR = "/var/lib/tg-read", "/var/log/tg-read"
d.SOCK_NAME = SOCKET  # абсолютный путь: os.path.join с папкой состояния даёт его же
d.PLIST_PATH = "/etc/systemd/system/" + UNITS[1]
d.ensure_dir = lambda path: path  # папки с их правами создаёт systemd
d.notify = lambda text: None  # у службы нет рабочего стола; о состоянии говорит значок
d.guardian_instances = lambda: []
d.expect_window = lambda cmd: None
d.kc_replace = kc_write
for _name in ("kc_read", "kc_exists", "kc_write", "kc_delete", "state_save", "setup_logging", "forget_client_cache", "pid_alive", "peer_ok",
              "launchctl", "serve_main", "require_terminal", "cmd_kickstart", "cmd_activate", "run_lock_key", "cmd_setup"):
    setattr(d, _name, globals()[_name])


if __name__ == "__main__":
    d.main()
