"""Установка, обновление и удаление службы tg-read на Linux (systemd). Запускает человек в своём терминале:

  install/get-linux.sh                                первая установка одной строкой (README, «Linux»)
  /usr/local/opt/tg-readd/bin/tg-readd-update         обновить до последнего выпуска на GitHub
  /usr/local/opt/tg-readd/bin/tg-readd-uninstall      удалить службу, ключ и состояние

Модель доверия — как у «--latest» в install.py, и функции оттуда же: root сам берёт у GitHub по HTTPS коммит последнего выпуска и install/SHA256SUMS,
показывает коммит и ждёт «y»; каждый файл коммита, архив Python и пакеты сверяются с хешами; обновление — только потомок
установленного коммита. Файлы пользователя root не читает. Что ставится: /usr/local/opt/tg-readd (код и свой Python),
/etc/systemd/system/tg-readd.{socket,service}, /etc/tg-read (ключ, uid владельца, режим доступа), системный
пользователь tg-read, /usr/share/polkit-1/actions/local.tg-read.confirm.policy (окно подтверждения действий).
"""
import sys

if __name__ == "__main__" and not sys.flags.isolated:
    sys.stderr.write("install: запускайте с ключом -I\n")
    sys.exit(2)

import json
import os
import platform
import pwd
import re
import secrets
import shutil
import signal
import subprocess
import tarfile
import time
import types

INSTALLER = "https://github.com/latark/tg-read/releases/latest/download/install.py"
OPT, ROOT = "/usr/local/opt", "/usr/local/opt/tg-readd"
UNIT_DIR, ETC = "/etc/systemd/system", "/etc/tg-read"
POLICY_DIR, POLICY = "/usr/share/polkit-1/actions", "local.tg-read.confirm.policy"
UNITS = ("tg-readd.socket", "tg-readd.service")
DATA_DIRS = ("/var/lib/tg-read", "/var/log/tg-read")
SERVICE_USER = "tg-read"
PYTHON, SUDO = "/usr/bin/python3", "/usr/bin/sudo"
MIN_SYSTEMD = 247  # LoadCredential
SETTLE = 3  # секунд: упавшая при старте служба за это время успевает выйти
CA_FILES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/ca-bundle.pem", "/etc/ssl/cert.pem")


def tool(name):
    """Программа из системных папок. В новых дистрибутивах /usr/sbin — ссылка на /usr/bin, поэтому путь раскрывается."""
    for folder in ("/usr/bin", "/usr/sbin"):
        path = os.path.realpath(f"{folder}/{name}")
        if os.access(path, os.X_OK):
            return path
    return None


def load_common():
    """Общие функции install.py: у установленной копии он лежит рядом, при первой установке root берёт его с GitHub."""
    here = globals().get("__file__")
    if here:
        with open(os.path.join(os.path.dirname(os.path.realpath(here)), "install.py"), encoding="utf-8") as f:
            text = f.read()
    else:
        r = subprocess.run(["/usr/bin/curl", "-q", "--proto", "=https", "--tlsv1.2", "-fsSL", "--max-time", "60", INSTALLER],
                           env={"PATH": "/usr/bin:/bin"}, capture_output=True, check=False)
        if r.returncode != 0:
            raise SystemExit("install: GitHub не отдал установщик, проверьте сеть.")
        text = r.stdout.decode("utf-8")
    mod = types.ModuleType("tg_install")
    exec(compile(text, "install.py", "exec"), mod.__dict__)  # noqa: S102 — код от root или с GitHub по HTTPS
    mod.ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/root", "LANG": "C.UTF-8", "GIT_NO_REPLACE_OBJECTS": "1",
               "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}
    ca = next((p for p in CA_FILES if os.path.exists(p)), None)
    if ca:
        mod.ENV["SSL_CERT_FILE"] = ca  # свой Python не знает, где сертификаты у этого дистрибутива
    mod.GH_PATHS = ("/usr/bin/gh", "/usr/local/bin/gh")
    return mod


class NoShare:
    """Архив Python без папки share: там справка и описания терминалов со ссылками «../», службе они не нужны."""

    def __init__(self, tar):
        self.tar = tar

    def __iter__(self):
        return (m for m in self.tar if not m.name.startswith("python/share/"))

    def extractall(self, dest, members):
        self.tar.extractall(dest, members=members)


def systemctl(*args, check=True):
    r = subprocess.run([tool("systemctl"), *args], capture_output=True, text=True, check=False)
    if check and r.returncode != 0:
        c.die(f"systemctl {args[0]}: {r.stderr.strip()[:300]}")
    return r


def check_system():
    if platform.libc_ver()[0] != "glibc":
        c.die("нужен дистрибутив с glibc (Ubuntu, Debian, Fedora, Arch, openSUSE); Alpine не подходит")
    if not os.path.isdir("/run/systemd/system"):
        c.die("нужна система на systemd")
    m = re.match(r"systemd (\d+)", systemctl("--version").stdout)
    if not m or int(m.group(1)) < MIN_SYSTEMD:
        c.die(f"нужен systemd {MIN_SYSTEMD} или новее (Ubuntu 22.04, Debian 11, Fedora 34 и новее)")
    for name in ("git", "curl", "useradd"):
        path = tool(name)
        if not path:
            c.die(f"нет программы {name}: поставьте её из репозитория дистрибутива и повторите")
        c.check_tool(path)
    c.GIT, c.CURL = tool("git"), tool("curl")


def current_owner():
    try:
        with open(ETC + "/owner", encoding="ascii") as f:
            return int(f.read())
    except (OSError, ValueError):
        return None


def write_new(folder, name, data, mode):
    """Файл root в папке root: новое имя, права, затем замена."""
    tmp = f"{folder}/{name}.{secrets.token_hex(4)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        os.fchmod(f.fileno(), mode)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, f"{folder}/{name}")


def install(user):
    check_system()
    was = current_owner()
    if was is not None and was != user.pw_uid:
        c.die(f"tg-read уже поставлен для другого пользователя (uid {was}): сначала удалите его (tg-readd-uninstall)")
    os.close(c.open_trusted_dir("/usr/local"))
    os.close(c.open_trusted_dir(UNIT_DIR))
    os.close(c.open_trusted_dir(OPT, create_last=True))
    work = f"{OPT}/.tg-readd-build.{secrets.token_hex(8)}"  # рядом с местом установки: замена — переименованием
    os.mkdir(work, 0o700)
    try:
        sha, sums = c.resolve_latest(user, False)
        units, policy = build(work, user, sha, sums)
        place(work, user, units, policy)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print(f"== Готово: служба tg-read из коммита {sha[:12]}")


def build(work, user, sha, sums):
    print("== 1/4. Код tg-read с GitHub")
    git = [c.GIT, *c.GITF, "-C", work + "/repo.git"]
    c.fetch_github(work + "/repo.git", c.gh_token(user, False))
    if subprocess.run([*git, "cat-file", "-t", sha], env=c.ENV, capture_output=True, text=True, check=False).stdout.strip() != "commit":
        c.die("выпуск собран не из ветки main")
    shown = c.run([*git, "log", "-1", "--format=   коммит %H%n   автор  %an, %ad%n   тема   %s", sha], capture_output=True).stdout
    print(c.safe_text(shown.decode("utf-8", errors="replace").rstrip()))
    if os.path.lexists(ROOT):
        c.check_descends(work, ROOT, sha)
        print(c.safe_text(f"   Изменилось в коде службы: {', '.join(c.root_changes(work, ROOT, sha)) or 'ничего'}"))
    if not c.confirm("   Ставить эту версию? [y/N] "):
        c.die("отменено")
    os.mkdir(work + "/src", 0o755)
    c.run([*git, "archive", "-o", work + "/src.tar", sha])
    with tarfile.open(work + "/src.tar", "r:") as tar:
        c.safe_extract(tar, work + "/src", allow_symlinks=False)
    c.verify_manifest(work + "/src", sums)

    print("== 2/4. Python и Telethon")
    arch = platform.machine() + "-linux"
    with open(work + "/src/install/python-standalone.txt", encoding="utf-8") as f:
        entry = next((p for p in map(str.split, f) if len(p) == 3 and p[0] == arch), None)
    if not entry:
        c.die(f"нет сборки Python для {arch}")
    _, url, want = entry
    c.run([c.CURL, "-q", "--proto", "=https", "--tlsv1.2", "-fsSL", "-o", work + "/python.tgz", url])
    if c.sha256_file(work + "/python.tgz") != want:
        c.die("sha256 архива Python не совпал с закреплённым")
    tree = work + "/tree"
    os.mkdir(tree, 0o755)
    with tarfile.open(work + "/python.tgz", "r:gz") as tar:
        c.safe_extract(NoShare(tar), tree, allow_symlinks=True)
    py, lib = c.settle_python(tree + "/python", url)
    c.run([py, "-I", work + "/src/install/fetch_deps.py", work + "/src/tg_readd.py.lock", lib + "/site-packages"])
    c.run([py, "-I", "-c", "import ssl, asyncio, sqlite3, telethon"])

    for sub in ("lib", "bin"):
        os.mkdir(f"{tree}/{sub}", 0o755)
    for rel in ("tg_readd.py", "tg_access.py", "tg_readd_linux.py", "install/install.py", "install/install_linux.py"):
        shutil.copyfile(f"{work}/src/{rel}", f"{tree}/lib/{os.path.basename(rel)}")
    release = re.search(r"/download/(\d{8})/", url)
    with open(tree + "/lib/build-info.json", "w", encoding="utf-8") as f:
        json.dump({"python_release": release.group(1) if release else "", "commit": sha}, f)
    for name, command in {"tg-readd": f'{ROOT}/python/bin/python3 -I {ROOT}/lib/tg_readd_linux.py "$@"',
                          "tg-readd-update": f"{PYTHON} -I {ROOT}/lib/install_linux.py update",
                          "tg-readd-uninstall": f"{PYTHON} -I {ROOT}/lib/install_linux.py uninstall"}.items():
        with open(f"{tree}/bin/{name}", "w", encoding="utf-8") as f:
            f.write(f"#!/bin/sh\nexec {command}\n")
        os.chmod(f"{tree}/bin/{name}", 0o755)
    c.finalize_tree(tree, chown=True)
    units = {}
    for name in UNITS:
        with open(f"{work}/src/install/{name}.in", encoding="utf-8") as f:
            units[name] = (f.read().replace("@INSTALL_ROOT@", ROOT).replace("@OWNER_UID@", str(user.pw_uid))
                           .replace("@OWNER_GID@", str(user.pw_gid)))
    with open(f"{work}/src/install/{POLICY}", "rb") as f:
        policy = f.read()
    return units, policy


def read_policy():
    try:
        with open(f"{POLICY_DIR}/{POLICY}", "rb") as f:
            return f.read()
    except OSError:
        return None


def place_policy(data):
    """Действие polkit на место; None — убрать. Нет polkit или /usr только для чтения — не ошибка установки: чтение работает, а
    действия, которым нужно окно, служба отклонит. → получилось ли."""
    try:
        if data is None:
            if os.path.lexists(f"{POLICY_DIR}/{POLICY}"):
                os.unlink(f"{POLICY_DIR}/{POLICY}")
        else:
            os.close(c.open_trusted_dir(POLICY_DIR))
            write_new(POLICY_DIR, POLICY, data, 0o644)
        return True
    except (OSError, c.Stop):
        return False


def place(work, user, units, policy):
    print("== 3/4. Пользователь службы и ключ")
    try:
        pwd.getpwnam(SERVICE_USER)
    except KeyError:
        c.run([tool("useradd"), "--system", "--user-group", "--no-create-home", "--home-dir", "/nonexistent",
               "--shell", tool("nologin") or "/bin/false", SERVICE_USER])
    if pwd.getpwnam(SERVICE_USER).pw_uid in (0, user.pw_uid):
        c.die(f"пользователь {SERVICE_USER} уже есть и занят другим")
    os.close(c.open_trusted_dir(ETC, create_last=True))
    write_new(ETC, "owner", str(user.pw_uid).encode(), 0o644)
    if not os.path.lexists(ETC + "/session"):
        write_new(ETC, "session", b"", 0o600)

    print("== 4/4. Служба")
    old, had = f"{work}/old", os.path.lexists(ROOT)
    old_units, old_policy = {}, read_policy()
    for name in UNITS:
        if os.path.lexists(f"{UNIT_DIR}/{name}"):
            with open(f"{UNIT_DIR}/{name}", encoding="utf-8") as f:
                old_units[name] = f.read()
    try:
        systemctl("stop", *UNITS, check=False)
        if had:
            os.rename(ROOT, old)
        os.rename(work + "/tree", ROOT)
        if not place_policy(policy):
            print("   polkit не найден: действия, которые подтверждает человек (режимы write и full), работать не будут")
        start(units)
    except BaseException:
        signal.signal(signal.SIGINT, signal.SIG_IGN)  # второй Ctrl+C оборвал бы возврат, и прежняя версия пропала бы
        place_policy(old_policy)
        if had:
            print("   Новая версия не запустилась, возвращаю прежнюю")
            systemctl("stop", *UNITS, check=False)
            if os.path.lexists(old):
                if os.path.lexists(ROOT):
                    os.rename(ROOT, work + "/failed")
                os.rename(old, ROOT)
            start(old_units, check=False)
        raise


def start(units, check=True):
    """Юниты на место, службу запустить и убедиться, что она не упала сразу: для systemd «start» удачен и тогда."""
    for name, text in units.items():
        write_new(UNIT_DIR, name, text.encode(), 0o644)
    if tool("restorecon"):  # SELinux (Fedora): метки по новому месту файлов
        subprocess.run([tool("restorecon"), "-R", ROOT, ETC, *(f"{UNIT_DIR}/{u}" for u in UNITS)], capture_output=True, check=False)
    systemctl("daemon-reload", check=check)
    systemctl("reset-failed", *UNITS, check=False)
    systemctl("enable", *UNITS, check=check)
    systemctl("start", *UNITS, check=check)
    if check:
        time.sleep(SETTLE)
        show = systemctl("show", "-p", "ActiveState", "-p", "Result", UNITS[1]).stdout.split()
        # Без входа в Telegram служба сразу выходит сама (inactive, success), это не ошибка
        if "Result=success" not in show or not {"ActiveState=active", "ActiveState=inactive"} & set(show):
            c.die(f"служба не запустилась ({', '.join(show)}): причина — sudo journalctl -u tg-readd")


def uninstall():
    if not c.confirm("   Удалить службу tg-read вместе с ключом входа? [y/N] "):
        c.die("отменено")
    try:
        with open(ETC + "/session", "rb") as f:
            had_key = bool(f.read().strip())
    except OSError:
        had_key = False
    systemctl("disable", "--now", *UNITS, check=False)
    for name in UNITS:
        if os.path.lexists(f"{UNIT_DIR}/{name}"):
            os.unlink(f"{UNIT_DIR}/{name}")
    place_policy(None)
    systemctl("daemon-reload")
    for folder in (ROOT, ETC, *DATA_DIRS):
        if os.path.lexists(folder):
            shutil.rmtree(folder)
    if tool("userdel"):
        subprocess.run([tool("userdel"), SERVICE_USER], capture_output=True, check=False)
    print("Служба tg-read удалена.")
    if had_key:
        print("Вход в Telegram остался: завершите сеанс «tg-read» в Telegram → Настройки → Устройства.")


def main(argv):
    mode = argv[1] if len(argv) > 1 else ""
    if mode not in ("install", "update", "uninstall") or len(argv) != 2:
        print("install: режим: install | update | uninstall", file=sys.stderr)
        return 2
    if sys.version_info < (3, 8):
        print("install: нужен Python 3.8 или новее в /usr/bin/python3", file=sys.stderr)
        return 1
    if os.geteuid() != 0:
        if not globals().get("__file__"):
            print("install: запускается через sudo", file=sys.stderr)
            return 2
        env = {"PATH": "/usr/bin:/bin", "TERM": os.environ.get("TERM", "xterm"), "LANG": os.environ.get("LANG", "C.UTF-8")}
        os.execve(SUDO, [SUDO, "-k", PYTHON, "-I", os.path.realpath(__file__), mode], env)
    sudo_user = os.environ.get("SUDO_USER", "")
    global c
    c = load_common()
    os.environ.clear()
    os.environ.update(c.ENV)
    os.umask(0o077)
    try:
        c.require_terminal()
        if mode == "uninstall":
            uninstall()
            return 0
        if sudo_user in ("", "root"):
            c.die("нужен sudo от обычного пользователя: tg-read ставится для него")
        install(pwd.getpwnam(sudo_user))
        return 0
    except (c.Stop, OSError, subprocess.CalledProcessError, KeyError) as e:
        print(f"install: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
