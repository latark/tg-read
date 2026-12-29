"""Установка, обновление и удаление tg-read под root: хранитель ключа, Python, Telethon, процесс tg_readd.py, LaunchAgent.

ЗАПУСКАЕТ ПОЛЬЗОВАТЕЛЬ в своём терминале командой из README («Первый запуск», шаг 2), скопированной из сообщения ревьюера. В ней два
значения, которые ревьюер называет отдельным каналом: SHA коммита и SUMS — sha256 файла install/SHA256SUMS этого коммита. Команда
в чистой оболочке (env -i, абсолютные пути /usr/bin/git --no-replace-objects, /usr/bin/shasum, /usr/bin/sudo) достаёт из локального
репозитория текст install.py и SHA256SUMS, сверяет sha256 SHA256SUMS с SUMS, а sha256 install.py — с записью в SHA256SUMS, и только
затем отдаёт текст аргументом (-I -c) интерпретатору Command Line Tools: stdin остаётся терминалом. Подмена в локальном репозитории (refs/replace, loose-объект
под настоящим именем) даёт другой текст — хеш не сойдётся и до sudo дело не дойдёт.

Режимы:  install SHA SUMS REPO | install --latest (install/get.sh) | update SHA SUMS [REPO] | update --latest | uninstall (из корневой копии:
/usr/local/opt/tg-readd/bin/tg-readd-uninstall; ни репозиторий, ни хеши не нужны).
update — короткое обновление: строка от ревьюера (`python3 install/make_sums.py --command --update`: `builtin exec /usr/bin/env -i … /usr/bin/sudo
/usr/local/opt/tg-readd/bin/tg-readd-update SHA SUMS`, в /bin/zsh -f) запускает уже установленную root-копию этого файла; репозиторий берётся из
/usr/local/opt/tg-readd/lib/build-info.json (куда его записала первая установка; можно назвать явно
третьим аргументом). Проверки те же, что при первой установке (копия объектов, --no-replace-objects, SUMS, манифест по каждому файлу,
показ коммита и автора (вопроса «y» нет: SHA зашит в команду). update перезапускает процесс сам, если хранитель не изменился (тот же CDHash — запись в
Связке остаётся ему
доверенной); изменился — процесс остаётся остановленным, пока пользователь не выполнит tg-readd lock-key. Если менялся сам install.py,
новую версию ставит старая; следующий update выполняет уже новая.
Что вводите: пароль администратора (sudo). Пароль Связки здесь не нужен (его спросит потом tg-readd setup).

update --latest — то же обновление без хешей в команде: `/usr/local/opt/tg-readd/bin/tg-readd-update --latest` в /bin/zsh -f (файла для
двойного щелчка нет: Терминал открыл бы его в оболочке с профилями). Обёртка сама перезапускается через /usr/bin/env -i … /usr/bin/sudo. SHA и
SUMS root берёт не из локального репозитория (его ссылки, в том числе origin/main, может переписать любой процесс пользователя), а у
GitHub: /usr/bin/curl от root по HTTPS к api.github.com — последний неизменяемый выпуск, SHA его тега и текст install/SHA256SUMS этого коммита. Токен
(если есть gh) — `gh auth token`, запущенный от имени пользователя (не root); он лишь поднимает предел запросов, содержимое подтверждает TLS GitHub.
Историю main root тоже берёт у GitHub сам (fetch_github: git fetch по https в свою копию, токен тот же), а не из локального
репозитория: ни его объекты, ни config и хуки в --latest не участвуют. Отказ, если SHA256SUMS с GitHub не совпал с файлом в коммите или
новый коммит — не потомок установленного (история main переписана). Перед установкой показываются
коммит и изменённые файлы под root — ставится только после «y». Это та же проверка, что сверка SHA глазами с GitHub, но без глаз.
Напоминание (срез 2): LaunchAgent local.tg-read.update-check — от пользователя, не root — раз в 4 часа запускает lib/update_check.py.
Есть новый выпуск (gh api, без git и репозитория) — уведомление; щелчок открывает share/tg-read-update.terminal: окно Терминала
(RunCommandAsShell = true — без профилей оболочки) выполняет ровно tg-readd-update --latest. Это только подсказка. Touch ID для sudo —
вопрос при установке и обновлении (offer_touchid), если на Mac есть отпечатки и sudo_local ещё нет.
Проверка без sudo в пустой папке:  … -I - install SHA SUMS REPO --test-root ПУСТАЯ_ПАПКА

Модель доверия. Root ставит только то, что взято из: (1) содержимого коммита SHA — git archive из копии объектов репозитория, которую
root делает сам (копируются только файлы объектов, git fsck проверяет целостность в копии, замены объектов отключены), причём каждый
нужный файл сверяется с sha256 из SHA256SUMS, а SHA256SUMS — с SUMS от ревьюера; (2) архива Python с sha256, закреплённым в
коммите; (3) пакетов по хешам из lock-файла в коммите. Пользовательские пути (рабочая копия, кэш uv, uv-Python, временные папки) читаются
один раз — при копировании объектов; домашняя папка пользователя не трогается вовсе. Скрипты, которые пользователь запускает после
установки (активация, проверка ACL, удаление), ставятся сюда же, под root, и запускаются оттуда.

Защита от подмены путей. Окружение sudo отбрасывается; все инструменты — по абсолютным путям из /usr/bin, /bin и Command Line Tools,
каждый проверяется (владелец root, нет записи группе и другим, ни одного симлинка в пути). Каталоги назначения (/usr/local/opt,
/Library/LaunchAgents, рабочая папка root) открываются по компонентам через os.open(O_NOFOLLOW|O_DIRECTORY) с проверкой fstat каждого
(root, без записи группе и другим), все дальнейшие операции — через эти дескрипторы (dir_fd), а не по строкам путей. Права ставятся по
списку файлов без разыменования ссылок.
"""
import sys

if __name__ == "__main__" and not sys.flags.isolated:   # до остальных импортов: PYTHON*-переменные и пользовательские пути не должны влиять
    sys.stderr.write("install: запускайте с ключом -I (см. команду в README)\n")
    sys.exit(2)

import base64
import hashlib
import json
import os
import pwd
import re
import secrets
import shutil
import stat
import subprocess
import tarfile
import termios
import time

LABEL = "local.tg-read.daemon"
CHECK_LABEL = "local.tg-read.update-check"   # напоминание о новой версии: LaunchAgent от пользователя, не служба root
CHECK_INTERVAL = 4 * 3600
PROFILE_FILE = "tg-read-update.terminal"   # профиль Терминала: щелчок по уведомлению открывает окно с tg-readd-update --latest
PAM_DIR = "/private/etc/pam.d"   # не /etc: /etc — симлинк
SUDO_LOCAL = "sudo_local"   # Touch ID для sudo: переживает обновления macOS (Sonoma и новее), sudo читает его через include
OPT_NAME, ROOT_NAME = "opt", "tg-readd"
LOCAL = "/usr/local"
PLIST_DIR = "/Library/LaunchAgents"
WORKBASE = "/private/var/root"  # не /var/root: /var — симлинк
CLT = "/Library/Developer/CommandLineTools"
GIT, CLANG = "/usr/bin/git", "/usr/bin/clang"   # системные оболочки; DEVELOPER_DIR в ENV направляет их в Command Line Tools (с SDK)
CLT_TOOLS = (CLT + "/usr/bin/git", CLT + "/usr/bin/clang")
CLT_PY = CLT + "/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3"   # интерпретатор корневых обёрток (update, uninstall)
CODESIGN, CURL, PLUTIL, LAUNCHCTL = "/usr/bin/codesign", "/usr/bin/curl", "/usr/bin/plutil", "/bin/launchctl"
ENV = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": WORKBASE, "LANG": "en_US.UTF-8", "DEVELOPER_DIR": CLT,
       "GIT_NO_REPLACE_OBJECTS": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}
GITF = ["--no-replace-objects"]   # refs/replace не применяются ни при каких обстоятельствах
TRUSTED_UID = 0  # владелец проверяемых каталогов; тесты подменяют, боевой запуск — всегда 0
GITHUB_API = "https://api.github.com/repos/latark/tg-read"
GITHUB_URL = "https://github.com/latark/tg-read.git"   # откуда --latest берёт историю main (root, по https)
FETCH_PROTOCOLS = "https"   # транспорт git для fetch_github (тесты добавляют file)
RELEASE_TAG = re.compile(r"v\d{1,4}\.\d{1,4}\.\d{1,4}")
GH_PATHS = ("/opt/homebrew/bin/gh", "/usr/local/bin/gh")   # gh пользователя; запускается только от его имени, не от root
LATEST = "--latest"
# как запускать обновление: печатается в конце каждой установки и обновления, тот же текст — в README
HOW_TO_RUN = "Терминал → Оболочка → Новая команда… → /bin/zsh -f → «Запустить»; в новом окне ⌘V, Return, пароль или палец у sudo."
MANIFEST = "install/SHA256SUMS"
# файлы коммита, которые использует root; каждый сверяется с sha256 из SHA256SUMS
PYTHON_MODULE_FILES = ("install/install.py", "install/fetch_deps.py", "install/python-standalone.txt",
                       "install/local.tg-read.daemon.plist.in", "install/acl-test.sh", "keyguard/tg-keyguard.c",
                       "keyguard/acl-probe.c", "keyguard/tg-confirm.m", "install/local.tg-read.confirm.policy",
                       "tg_readd.py", "tg_access.py", "tg_readd.py.lock", "install/update_check.py",
                       "tg_readd_linux.py", "install/install_linux.py", "install/tg-readd.service.in", "install/tg-readd.socket.in")
ENTITLEMENTS = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>com.apple.security.cs.disable-library-validation</key><true/>
</dict></plist>
"""


class Stop(Exception):
    pass


def die(msg):
    raise Stop(msg)


# --- Проверка путей -------------------------------------------------------------------------------------------------------------


def _check_stat(st, what, want_dir):
    if stat.S_ISLNK(st.st_mode):
        die(f"{what}: символьная ссылка")
    if want_dir and not stat.S_ISDIR(st.st_mode):
        die(f"{what}: не каталог")
    if st.st_uid != TRUSTED_UID:
        die(f"{what}: владелец не root (uid {st.st_uid})")
    if st.st_mode & 0o022:
        die(f"{what}: доступен на запись группе или другим ({oct(st.st_mode & 0o7777)})")


def open_trusted_dir(path, create_last=False):
    """fd каталога path. Каждый компонент открывается O_NOFOLLOW|O_DIRECTORY и проверяется fstat (root, без записи другим);
    возвращённый fd — именно тот каталог, который проверен. create_last: последнего компонента может не быть — создаётся 0755."""
    if not path.startswith("/") or "//" in path or path.endswith("/") and path != "/":
        die(f"путь не нормализован: {path}")
    parts = [p for p in path.split("/") if p]
    if ".." in parts or "." in parts:
        die(f"путь с . или ..: {path}")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    _check_stat(os.fstat(fd), "/", True)
    walked = ""
    for i, comp in enumerate(parts):
        walked += "/" + comp
        try:
            nfd = os.open(comp, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        except FileNotFoundError:
            if create_last and i == len(parts) - 1:
                os.mkdir(comp, 0o755, dir_fd=fd)
                nfd = os.open(comp, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.fchown(nfd, TRUSTED_UID, 0)
                os.fchmod(nfd, 0o755)
            else:
                os.close(fd)
                raise
        except OSError as e:
            os.close(fd)
            die(f"{walked}: не открыть как каталог без ссылок ({e.strerror})")
        os.close(fd)
        fd = nfd
        try:
            _check_stat(os.fstat(fd), walked, True)
        except Stop:
            os.close(fd)
            raise
    return fd


def check_tool(path):
    """Инструмент: обычный файл root без записи другим, каталог над ним — проверенная цепочка до /."""
    open_trusted_dir(os.path.dirname(path))
    st = os.lstat(path)
    _check_stat(st, path, False)
    if not stat.S_ISREG(st.st_mode) or not st.st_mode & 0o111:
        die(f"{path}: не исполняемый обычный файл")


def run(cmd, **kw):
    """Запуск только по абсолютному пути, без оболочки, с фиксированным окружением."""
    if not cmd[0].startswith("/"):
        die(f"инструмент не по абсолютному пути: {cmd[0]}")
    return subprocess.run(cmd, env=ENV, check=True, **kw)


# --- Архивы ------------------------------------------------------------------------------------------------------------------------


def safe_extract(tar, dest, allow_symlinks):
    """Распаковка с проверкой каждого члена: относительные имена без «..», только файлы, каталоги и (по желанию) относительные
    символьные ссылки внутри дерева; жёстких ссылок, устройств и fifo нет."""
    members = []
    for m in tar:
        name = m.name
        if name.startswith("/") or ".." in name.split("/"):
            die(f"в архиве опасный путь: {name}")
        if m.isdir() or m.isreg():
            pass
        elif m.issym() and allow_symlinks:
            tgt = m.linkname
            # только простые относительные цели без «..» и без «/» в начале: цепочки через «.» и промежуточные ссылки не обходят проверку
            if not tgt or tgt.startswith("/") or ".." in tgt.split("/"):
                die(f"в архиве символьная ссылка за пределы дерева: {name} -> {tgt}")
        else:
            die(f"в архиве недопустимый тип члена: {name}")
        members.append(m)
    for m in members:
        m.uid = m.gid = 0
        m.uname = m.gname = ""
    tar.extractall(dest, members=members)


def is_macho(path):
    try:
        with open(path, "rb") as f:
            magic = f.read(4)
    except OSError:
        return False
    return magic in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa\xcf", b"\xbe\xba\xfe\xca", b"\xce\xfa\xed\xfe")


# управляющие C0/C1 (кроме перевода строки), DEL, bidi, нулевой ширины, BOM, мягкий перенос, заполнители: из текста коммита на экран не идут
_UNSAFE = re.compile("[\x00-\x09\x0b-\x1f\x7f-\x9f\u00ad\u061c\u115f\u1160\u180e\u200b-\u200f\u2028-\u202e\u2060-\u2069"
                     "\u3164\ufeff\uffa0\ufff9-\ufffb]")


def safe_text(text):
    """Текст из коммита (автор, тема, имена файлов) перед показом человеку: ESC-последовательности и bidi могли бы стереть или спрятать
    строки над вопросом «y» и нарисовать подложные. Каждый опасный знак — «?»."""
    return _UNSAFE.sub("?", text)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --- Права: по списку, без хождения по ссылкам -----------------------------------------------------------------------------------------


def import_objects(repo, dest):
    """Копия объектов репозитория в чистый bare-репозиторий root: читаются только обычные файлы каталога .git/objects (ссылки и
    прочее пропускаются), конфигурация и хуки репозитория пользователя не читаются и не исполняются; целостность проверяет
    git fsck уже в копии. git от имени root над репозиторием пользователя (upload-pack и его конфиг) не запускается."""
    src = repo + "/.git/objects"
    st = os.lstat(repo + "/.git")
    if not stat.S_ISDIR(st.st_mode):
        die("укажите основной репозиторий (в нём .git — каталог, а не файл рабочего дерева)")
    st = os.lstat(src)
    if not stat.S_ISDIR(st.st_mode):
        die(f"{src}: не каталог")
    run([GIT, *GITF, "init", "--bare", "--quiet", dest])
    copied = 0
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        rel = os.path.relpath(dirpath, src)
        if rel.split("/")[0] == "info":
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
        target_dir = os.path.join(dest, "objects", rel) if rel != "." else os.path.join(dest, "objects")
        os.makedirs(target_dir, exist_ok=True)
        for name in filenames:
            sp = os.path.join(dirpath, name)
            try:
                fd = os.open(sp, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)   # FIFO не должен повесить установку
            except OSError:
                continue
            with os.fdopen(fd, "rb") as fsrc:
                if not stat.S_ISREG(os.fstat(fsrc.fileno()).st_mode):
                    continue
                with open(os.path.join(target_dir, name), "wb") as fdst:
                    shutil.copyfileobj(fsrc, fdst)
            copied += 1
    if copied == 0:
        die("в .git/objects нет объектов")
    r = subprocess.run([GIT, *GITF, "-C", dest, "fsck", "--full", "--no-dangling", "--no-progress"], env=ENV, capture_output=True, text=True)
    if r.returncode != 0:
        die("git fsck копии объектов не прошёл: " + (r.stderr.strip() or r.stdout.strip())[:300])


def verify_manifest(src, sums):
    """SHA256SUMS коммита сверяется с SUMS от ревьюера, каждый нужный файл — с записью в нём. Ни одного байта из коммита, не
    подтверждённого хешем, не используется."""
    for rel in (MANIFEST, *PYTHON_MODULE_FILES):
        if not os.path.lexists(src + "/" + rel):
            die(f"в коммите нет {rel}: этот коммит старше установщика; ставьте его полным блоком установки (make_sums.py --command)")
    path = src + "/" + MANIFEST
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        die(f"в коммите {MANIFEST} — не обычный файл")
    if sha256_file(path) != sums:
        die(f"sha256 {MANIFEST} в коммите не совпал с названным ревьюером: коммит не тот или репозиторий подменён")
    entries = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = re.fullmatch(r"([0-9a-f]{64})  (\S+)\n?", line)
            if m:
                entries[m.group(2)] = m.group(1)
    for rel in PYTHON_MODULE_FILES:
        fp = src + "/" + rel
        st = os.lstat(fp)
        if not stat.S_ISREG(st.st_mode):
            die(f"в коммите {rel} — не обычный файл")
        if rel not in entries:
            die(f"в {MANIFEST} нет записи для {rel}")
        if sha256_file(fp) != entries[rel]:
            die(f"sha256 {rel} не совпал с {MANIFEST}")


def finalize_tree(root, chown):
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            st = os.lstat(p)
            if chown:
                os.lchown(p, 0, 0)
            if stat.S_ISLNK(st.st_mode):
                continue
            mode = 0o755 if (stat.S_ISDIR(st.st_mode) or st.st_mode & 0o111) else 0o644
            os.chmod(p, mode)
    if chown:
        os.lchown(root, 0, 0)
    os.chmod(root, 0o755)


# --- update --latest: SHA и SUMS с GitHub -----------------------------------------------------------------------------------------


def gh_token(user, test):
    """Токен GitHub пользователя: `gh auth token` от его имени (setuid/setgid в дочернем процессе, без групп root, чистое окружение).
    Программа gh — файл пользователя, поэтому от root она не запускается; её вывод — только строка токена (формат проверяется).
    Нет gh или входа в нём — пустая строка: открытый репозиторий читается без токена."""
    GH = next((p for p in GH_PATHS if os.path.isfile(p)), None)
    if not GH:
        return ""
    who = {} if test else {"user": user.pw_uid, "group": user.pw_gid, "extra_groups": []}
    env = {"HOME": user.pw_dir, "USER": user.pw_name, "LOGNAME": user.pw_name, "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"}
    try:
        # start_new_session: gh (файл пользователя) — без управляющего терминала, не может вписать ответ во ввод перед вопросом «y»
        r = subprocess.run([GH, "auth", "token", "--hostname", "github.com"], env=env, capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL, start_new_session=True, **who)
    except (OSError, subprocess.TimeoutExpired) as e:
        die(f"gh auth token не выполнился ({type(e).__name__}): проверьте gh auth status")
    token = r.stdout.strip()
    if r.returncode != 0:
        return ""
    if not re.fullmatch(r"(gh[pousr]_[A-Za-z0-9_]{20,250}|github_pat_[A-Za-z0-9_]{20,250})", token):
        die("gh не дал токен GitHub (gh auth status; вход — gh auth login, делаете вы)")
    return token


def github_get(path, accept, token):
    """Ответ api.github.com по HTTPS: /usr/bin/curl от root, без ~/.curlrc (-q), токен и заголовки — конфигом через stdin (не в ps)."""
    auth = f'header = "Authorization: Bearer {token}"\n' if token else ""
    cfg = (auth + f'header = "Accept: {accept}"\n'
           'header = "X-GitHub-Api-Version: 2022-11-28"\nuser-agent = "tg-read-install"\n')
    try:
        return subprocess.run([CURL, "-q", "--proto", "=https", "--tlsv1.2", "-fsS", "--max-time", "30", "-K", "-", GITHUB_API + path],
                              env=ENV, input=cfg.encode(), capture_output=True, check=True).stdout
    except subprocess.CalledProcessError as e:
        if token and b"401" in e.stderr:   # вход gh устарел: открытый репозиторий отдаётся и без него
            return github_get(path, accept, "")
        die(f"GitHub не ответил на {path.split('?')[0]} (curl {e.returncode}: {e.stderr.decode(errors='replace').strip()[:160]})"
            + ("" if token else ". Если репозиторий закрытый, сначала войдите: gh auth login"))


def github_json(path, token):
    raw = github_get(path, "application/vnd.github+json", token)
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        die(f"GitHub вернул не JSON на {path.split('?')[0]}")


def resolve_latest(user, test):
    """(SHA, SUMS) для update --latest: оба — с GitHub. Локальный репозиторий пользователя в --latest не участвует: объекты коммита
    root берёт с GitHub сам (fetch_github)."""
    token = gh_token(user, test)
    # Неизменяемый выпуск: GitHub не даёт сдвинуть его тег и подменить файлы, поэтому случайный или чужой push в main никому не ставится
    release = github_json("/releases/latest", token)
    tag = release.get("tag_name") if isinstance(release, dict) else None
    if not isinstance(tag, str) or not RELEASE_TAG.fullmatch(tag):
        die("GitHub не назвал последний выпуск tg-read")
    if release.get("immutable") is not True or release.get("draft") is not False or release.get("prerelease") is not False:
        die(f"выпуск {tag} на GitHub можно изменить задним числом: не ставлю")
    ref = github_json(f"/git/ref/tags/{tag}", token)
    obj = ref.get("object") if isinstance(ref, dict) else None
    sha = obj.get("sha", "") if isinstance(obj, dict) else ""
    if not (isinstance(ref, dict) and ref.get("ref") == f"refs/tags/{tag}" and isinstance(obj, dict) and obj.get("type") == "commit"
            and isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha)):
        die(f"GitHub вернул не коммит выпуска {tag}")
    manifest = github_get(f"/contents/{MANIFEST}?ref={sha}", "application/vnd.github.raw", token)
    sums = hashlib.sha256(manifest).hexdigest()
    print(f"   Выпуск {tag}: коммит {sha}, sha256 {MANIFEST}: {sums}")
    return sha, sums


# --- Уведомление о новой версии и окно обновления ---------------------------------------------------------------------------------


def terminal_profiles(root_dir):
    """Окна Терминала: файл в share → содержимое. Обновление открывает щелчок по уведомлению, остальные — приложение tg-read в строке меню.
    Лежат под root: подменить команду от имени пользователя нельзя. Пароли, api_id и QR человек видит и вводит в этом окне."""
    tool = f"{root_dir}/bin/tg-readd"
    return {PROFILE_FILE: terminal_profile("tg-read: обновление", f"{tool}-update {LATEST}"),
            "tg-read-setup.terminal": terminal_profile("tg-read: первый вход", f"{tool} setup"),
            "tg-read-login.terminal": terminal_profile("tg-read: вход", f"{tool} login --qr"),
            "tg-read-reset.terminal": terminal_profile("tg-read: запуск после сбоев", f"{tool} reset"),
            "tg-read-restart.terminal": terminal_profile("tg-read: перезапуск", f"{tool} activate"),
            "tg-read-access.terminal": terminal_profile("tg-read: режим доступа", f"{tool} access")}


def terminal_profile(title, command):
    """Профиль Терминала (.terminal), например для щелчка по уведомлению: окно сразу выполняет tg-readd-update --latest и ничего
    больше (git и репозиторий пользователя не участвуют: историю main root берёт с GitHub сам).
    RunCommandAsShell = true — команда идёт вместо оболочки (в настройках Терминала флажок «Run inside shell» — это NOT RunCommandAsShell):
    ни ~/.zshrc, ни ~/.zprofile не читаются, как у «Оболочка → Новая команда… → /bin/zsh -f». Обёртка tg-readd-update — #!/bin/zsh -f.
    Окно не закрывается после команды (shellExitAction 2), чтобы был виден итог."""
    import plistlib
    return plistlib.dumps({"name": title, "type": "Window Settings", "ProfileCurrentVersion": 2.07,
                           "CommandString": command, "RunCommandAsShell": True,
                           "shellExitAction": 2, "columnCount": 110, "rowCount": 32})


def check_plist(root_dir):
    """LaunchAgent напоминания: от пользователя (gui-домен, сеанс Aqua), при входе и раз в CHECK_INTERVAL; файл ставит root."""
    import plistlib
    return plistlib.dumps({"Label": CHECK_LABEL, "ProgramArguments": [CLT_PY, "-I", f"{root_dir}/lib/update_check.py"],
                           "RunAtLoad": True, "StartInterval": CHECK_INTERVAL, "LimitLoadToSessionType": "Aqua",
                           "ProcessType": "Background", "LowPriorityIO": True,
                           "StandardOutPath": "/dev/null", "StandardErrorPath": "/dev/null"})


# --- Touch ID для sudo -----------------------------------------------------------------------------------------------------------


def touchid_fingers(user, test):
    """Число отпечатков пользователя (bioutil -c от его имени, без групп root); 0 — нет датчика, отпечатков или bioutil не ответил."""
    if test:
        return 0   # проверка в пустой папке: вопроса нет (тесты подменяют функцию)
    who = {"user": user.pw_uid, "group": user.pw_gid, "extra_groups": []}
    try:
        r = subprocess.run(["/usr/bin/bioutil", "-c"], env=ENV, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
                           start_new_session=True, **who)
    except (OSError, subprocess.TimeoutExpired):
        return 0
    m = re.search(r"(\d+) biometric template", r.stdout)
    return int(m.group(1)) if r.returncode == 0 and m else 0


def sudo_local_text(template):
    """Текст sudo_local: шаблон Apple с раскомментированной строкой pam_tid (больше ничего не меняется); None — строки в шаблоне нет."""
    new, n = re.subn(r"(?m)^#(auth[ \t]+sufficient[ \t]+pam_tid\.so)[ \t]*$", r"\1", template, count=1)
    return new if n == 1 else None


def offer_touchid(pam_fd, previous, fingers, ask):
    """Предложить Touch ID для sudo. Только если sudo_local ещё нет, есть отпечатки и раньше не ответили «нет». «y» — sudo_local из
    sudo_local.template (O_CREAT|O_EXCL|O_NOFOLLOW через fd проверенного каталога, root:wheel 0444). Итог — в build-info.json и вывод."""
    try:
        os.lstat(SUDO_LOCAL, dir_fd=pam_fd)
        return "exists", f"   Touch ID для sudo: {PAM_DIR}/{SUDO_LOCAL} уже есть — не трогаю."
    except FileNotFoundError:
        pass
    if previous == "declined":
        return "declined", ""
    if fingers <= 0:
        return previous or "", "   Touch ID для sudo: отпечатков на этом Mac нет — вопрос пропущен."
    print("   Touch ID для sudo снимает пароль со ВСЕХ команд sudo на этом Mac, а окно с пальцем не показывает, какая команда его просит.")
    print("   Палец — только в окне Терминала, которое вы открыли сами; любое неожиданное окно Touch ID для sudo — «Отменить».")
    if not ask("   Включить Touch ID для sudo на этом Mac? Пароль останется запасным. [y/N] "):
        return "declined", "   Touch ID для sudo не включён (ответ не «y»); больше не спрашиваю."
    try:
        tfd = os.open(SUDO_LOCAL + ".template", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=pam_fd)
        with os.fdopen(tfd, encoding="utf-8") as f:
            text = sudo_local_text(f.read(4096))
    except OSError:
        text = None
    if text is None:
        return "", f"   Touch ID для sudo не включён: в {PAM_DIR}/{SUDO_LOCAL}.template нет строки pam_tid."
    fd = os.open(SUDO_LOCAL, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444, dir_fd=pam_fd)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        if os.geteuid() == 0:
            os.fchown(f.fileno(), 0, 0)
        os.fchmod(f.fileno(), 0o444)
    return "enabled", f"   Touch ID для sudo включён: создан {PAM_DIR}/{SUDO_LOCAL} (строка pam_tid из шаблона Apple)."


def old_build_info(root_dir):
    """build-info.json текущей установки (файл root, не симлинк) или {}."""
    try:
        path = root_dir + "/lib/build-info.json"
        _check_stat(os.lstat(path), path, False)
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, Stop):
        return {}


def place_plist(plistfd, name, src, test):
    """Файл LaunchAgent в проверенный каталог: временное имя O_EXCL через dir_fd, root:wheel 644, затем переименование."""
    tmp = f"{name}.new.{secrets.token_hex(4)}"
    src_fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW)
    dst_fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=plistfd)
    with os.fdopen(src_fd, "rb") as s, os.fdopen(dst_fd, "wb") as d:
        d.write(s.read())
        d.flush()
        if not test:
            os.fchown(d.fileno(), 0, 0)
        os.fchmod(d.fileno(), 0o644)
    os.rename(tmp, name, src_dir_fd=plistfd, dst_dir_fd=plistfd)


def fetch_github(dest, token):
    """update --latest: история main с GitHub в чистый bare-репозиторий root (git от root, ENV: без глобального и системного config,
    без хуков; транспорт — только https). Токен gh пользователя — заголовком через GIT_CONFIG_* в окружении (не в ps), только для
    github.com. Репозиторий пользователя, его config и хуки не участвуют. Целостность — git fsck в копии, как у import_objects."""
    run([GIT, *GITF, "init", "--bare", "--quiet", dest])
    plain = env = {**ENV, "GIT_ALLOW_PROTOCOL": FETCH_PROTOCOLS, "GIT_TERMINAL_PROMPT": "0"}
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env = {**plain, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraHeader",
               "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}"}
    cmd = [GIT, *GITF, "-C", dest, "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=", "fetch", "--quiet",
           "--no-tags", GITHUB_URL, "+refs/heads/main:refs/heads/main"]
    r = subprocess.run(cmd, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)
    if r.returncode != 0 and token:   # вход gh устарел: открытый репозиторий отдаётся и без него
        why = r.stderr
        r = subprocess.run(cmd, env=plain, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)
        r.stderr = why
    if r.returncode != 0:
        die("git fetch с GitHub не удался: " + safe_text(r.stderr.strip()[:200]))
    r = subprocess.run([GIT, *GITF, "-C", dest, "fsck", "--full", "--no-dangling", "--no-progress"], env=ENV, capture_output=True, text=True)
    if r.returncode != 0:
        die("git fsck копии с GitHub не прошёл: " + (r.stderr.strip() or r.stdout.strip())[:300])


# --- Основной ход -----------------------------------------------------------------------------------------------------------------


TTY = "/dev/tty"


def confirm(question):
    # Отдельные дескрипторы на чтение и запись: open(TTY, "r+") в текстовом режиме требует перемотки и на терминале всегда падает
    # (io.UnsupportedOperation) — подтвердить было бы невозможно. Нет терминала или он закрылся — это «нет».
    # Ввод, набранный до вопроса (в том числе вписанный в терминал чужим процессом через TIOCSTI), сбрасывается tcflush: ответ — только
    # после показа вопроса.
    try:
        with open(TTY, "w", encoding="utf-8") as out, open(TTY, encoding="utf-8") as inp:
            out.write(question)
            out.flush()
            try:
                termios.tcflush(inp.fileno(), termios.TCIFLUSH)
            except termios.error:
                return False
            return inp.readline().strip() == "y"
    except OSError:
        return False


def require_terminal():
    """Установку, обновление и удаление запускает человек в Терминале: stdin — tty и открывается /dev/tty. Без вопроса — только проверка.
    Bash-инструмент ассистента (каналы, нет управляющего терминала) получает отказ, даже если sudo когда-нибудь перестанет спрашивать пароль.
    Не граница (псевдотерминал создать можно), а защита от молчаливого вызова; граница — пароль администратора."""
    try:
        os.close(os.open(TTY, os.O_RDWR | os.O_NOCTTY))
        ok = os.isatty(0)
    except OSError:
        ok = False
    if not ok:
        die("запускается только из Терминала человеком (stdin не терминал или нет /dev/tty)")


def update_wrapper(root_dir):
    """Текст корневой обёртки tg-readd-update: «--latest» или ровно SHA SUMS и необязательный путь репозитория; другие флаги (--test-root)
    не проходят. Аргументы проверяются до sudo. Не от root — сама перезапускается: /usr/bin/env -i (окружение отброшено, PATH=/usr/bin:/bin)
    /usr/bin/sudo и абсолютный путь обёртки (не $0). Оболочка — zsh -f, а не sh (bash): bash исполняет код из SHELLOPTS+PS4, BASH_ENV и
    функций окружения ещё до env -i, а на этом терминале сейчас введут пароль sudo; zsh -f профилей не читает и функций из окружения не берёт."""
    use = 'echo "tg-readd-update: нужно --latest или SHA SUMS [РЕПОЗИТОРИЙ]" >&2; exit 2'
    return ('#!/bin/zsh -f\n'
            f'case $#:${{1-}} in\n1:{LATEST}) ;;\n'
            '2:*|3:*) for a in "$@"; do case $a in -*) echo "tg-readd-update: флаги не принимаются" >&2; exit 2;; esac; done;;\n'
            f'*) {use};;\nesac\n'
            'case $(/usr/bin/id -u) in 0) ;; *)\n'
            f'  exec /usr/bin/env -i HOME="$HOME" TERM="$TERM" PATH=/usr/bin:/bin /usr/bin/sudo {root_dir}/bin/tg-readd-update "$@";;\nesac\n'
            f'case $# in 1) exec {CLT_PY} -I {root_dir}/lib/install.py update {LATEST};; esac\n'
            f'exec {CLT_PY} -I {root_dir}/lib/install.py update "$1" "$2" ${{3+"$3"}}\n')


def recorded_repo(root_dir):
    """Репозиторий, из которого ставили в прошлый раз (build-info.json в корневой установке; файл root, не симлинк, без записи другим)."""
    path = root_dir + "/lib/build-info.json"
    try:
        _check_stat(os.lstat(path), path, False)
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        repo = data.get("repo", "") if isinstance(data, dict) else ""
    except (OSError, ValueError):
        repo = ""
    if not isinstance(repo, str) or not repo.startswith("/") or re.search(r"[^A-Za-z0-9._/-]", repo):
        die("путь репозитория неизвестен (нет установки или в ней он не записан): назовите его третьим аргументом")
    return repo


def install(mode, sha, sums, repo, test_root, sudo_user):
    test = test_root is not None
    if test:
        base = os.path.realpath(test_root)
        if not os.path.isdir(base) or os.listdir(base):
            die("--test-root: нужна существующая пустая папка")
        opt_dir, plist_dir, workbase, pam_dir = base + "/opt", base + "/LaunchAgents", base + "/work", base + "/pam.d"
        for d in (opt_dir, plist_dir, workbase, pam_dir):
            os.mkdir(d, 0o755)
        user = pwd.getpwuid(os.getuid())
    else:
        if os.geteuid() != 0:
            die("запускается через sudo (см. команду в начале файла)")
        if not sudo_user or sudo_user == "root":
            die("нужен sudo от обычного пользователя (SUDO_USER пуст)")
        require_terminal()
        try:
            user = pwd.getpwnam(sudo_user)
        except KeyError:
            die(f"нет пользователя {sudo_user}")
        opt_dir, plist_dir, workbase, pam_dir = LOCAL + "/" + OPT_NAME, PLIST_DIR, WORKBASE, PAM_DIR
    uhome = user.pw_dir
    if re.search(r"[^A-Za-z0-9._/-]", user.pw_name + uhome):
        die("имя пользователя или домашняя папка содержат необычные символы")
    root_dir = opt_dir + "/" + ROOT_NAME
    plist_path = plist_dir + "/" + LABEL + ".plist"

    # инструменты и каталоги назначения проверены до любых действий; удалению нужны только launchctl и каталоги (Command Line Tools не нужны)
    if mode == "uninstall":
        if not test:
            check_tool(LAUNCHCTL)
            os.close(open_trusted_dir(LOCAL))
            os.close(open_trusted_dir(plist_dir))
        return uninstall(opt_dir, plist_dir, test, user)
    if not test:
        for t in (GIT, CLANG, CODESIGN, CURL, PLUTIL, LAUNCHCTL) + CLT_TOOLS:
            check_tool(t)
        os.close(open_trusted_dir(LOCAL))
        os.close(open_trusted_dir(workbase))
        os.close(open_trusted_dir(plist_dir))
        os.close(open_trusted_dir(pam_dir))

    latest = sha == LATEST
    if latest and (sums or repo):
        die(f"{LATEST} — без других аргументов: SHA и SUMS берутся с GitHub")
    if latest:
        # репозиторий пользователя не нужен: история — с GitHub; путь прошлой установки только переносится в build-info.json
        repo = old_build_info(root_dir).get("repo", "")
        if not isinstance(repo, str) or not repo.startswith("/") or re.search(r"[^A-Za-z0-9._/-]", repo):
            repo = ""
        sha, sums = resolve_latest(user, test)
    elif mode == "update" and not repo:
        repo = recorded_repo(root_dir)
    if not re.fullmatch(r"[0-9a-f]{40}", sha or ""):
        die("второй аргумент — полный хеш коммита (40 шестнадцатеричных знаков)")
    if not re.fullmatch(r"[0-9a-f]{64}", sums or ""):
        die("третий аргумент — sha256 файла install/SHA256SUMS (64 шестнадцатеричных знака), его называет ревьюер")
    if not latest and (not repo or not repo.startswith("/") or re.search(r"[^A-Za-z0-9._/-]", repo)):
        die("четвёртый аргумент — абсолютный путь к репозиторию без необычных символов")

    work = workbase + "/tg-readd-build." + secrets.token_hex(8)
    os.mkdir(work, 0o700)
    try:
        return _install_in(mode, sha, sums, repo, test, user, uhome, work, opt_dir, plist_dir, root_dir, plist_path, latest, pam_dir)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def installed_commit(root_dir):
    """Коммит, из которого поставлена текущая установка (build-info.json: файл root, не симлинк), или ""."""
    old = ""
    try:
        path = root_dir + "/lib/build-info.json"
        _check_stat(os.lstat(path), path, False)
        with open(path, encoding="utf-8") as f:
            old = json.load(f).get("commit", "")
    except (OSError, ValueError, AttributeError, Stop):
        pass
    return old if isinstance(old, str) and re.fullmatch(r"[0-9a-f]{40}", old) else ""


def check_descends(work, root_dir, sha):
    """update --latest: новый коммит — потомок установленного (или он сам). Так ловятся переписанная история main и возврат к
    прежнему выпуску, даже если защиту на GitHub сняли."""
    old = installed_commit(root_dir)
    if not old:
        die("коммит текущей установки неизвестен: обновите командой по SHA и SUMS (сверка глазами), дальше --latest заработает")
    r = subprocess.run([GIT, *GITF, "-C", work + "/repo.git", "merge-base", "--is-ancestor", old, sha], env=ENV, capture_output=True)
    if r.returncode == 1:
        back = subprocess.run([GIT, *GITF, "-C", work + "/repo.git", "merge-base", "--is-ancestor", sha, old], env=ENV, capture_output=True)
        if back.returncode == 0:
            die(f"установленный коммит {old[:12]} новее последнего выпуска ({sha[:12]}): обновлять нечего")
        die(f"история main переписана: установленный коммит {old[:12]} — не предок {sha[:12]} (force push или подмена ветки). "
            "Не ставлю. Если историю переписали вы сами — обновите командой по SHA и SUMS после проверки")
    if r.returncode != 0:
        die(f"установленного коммита {old[:12]} нет в истории main на GitHub: история могла быть переписана. "
            "Не ставлю. Обновите командой по SHA и SUMS после проверки")


def root_changes(work, root_dir, sha):
    """Файлы под root (PYTHON_MODULE_FILES), изменившиеся с коммита прошлой установки; ['(прошлый коммит неизвестен)'], если сравнить не с чем."""
    old = installed_commit(root_dir)
    if not old:
        return ["(прошлый коммит неизвестен)"]
    r = subprocess.run([GIT, *GITF, "-C", work + "/repo.git", "diff", "--name-only", old, sha, "--", *PYTHON_MODULE_FILES],
                       env=ENV, capture_output=True, text=True)
    return r.stdout.split() if r.returncode == 0 else ["(прошлого коммита нет в репозитории)"]


def settle_python(tree, url):
    """Распакованный Python: сам интерпретатор — обычным файлом bin/python3 (в архиве это ссылка на python3.X), лишнее убрано.
    Имя не зависит от версии: оно вшито в хранителя, а его пересборка с другим путём потребовала бы заново вводить пароль Связки.
    Возвращает (интерпретатор, папка библиотеки)."""
    m = re.search(r"/cpython-(3\.\d+)\.\d+%2B", url)
    if not m:
        die("неожиданная запись python-standalone.txt")
    name = "python" + m.group(1)
    py, lib = tree + "/bin/python3", tree + "/lib/" + name
    if os.path.islink(f"{tree}/bin/{name}") or not os.access(f"{tree}/bin/{name}", os.X_OK):
        die(f"в архиве нет python/bin/{name}")
    os.replace(f"{tree}/bin/{name}", py)
    for sub in (lib + "/test", lib + "/idlelib", lib + "/tkinter", tree + "/include"):
        shutil.rmtree(sub, ignore_errors=True)
    return py, lib


def keep_access(root_dir, tree):
    """Режим доступа (tg-readd access) переживает обновление: папка установки заменяется целиком, поэтому файл переносится в новую.
    Берётся только обычный файл root с известным словом; иначе файла не будет, а это «только чтение»."""
    try:
        for path, folder in ((root_dir, True), (root_dir + "/etc", True)):
            _check_stat(os.lstat(path), path, folder)
        fd = os.open(root_dir + "/etc/access", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            _check_stat(os.fstat(fd), "access", False)
            word = os.read(fd, 64) if stat.S_ISREG(os.fstat(fd).st_mode) else b""
            written = os.fstat(fd).st_mtime_ns
        finally:
            os.close(fd)
    except (OSError, Stop):
        return ""
    if word not in (b"read\n", b"write\n", b"full\n"):
        return ""
    with open(tree + "/etc/access", "wb") as f:
        f.write(word)
    os.utime(tree + "/etc/access", ns=(written, written))  # обновление — не новая запись режима: пропажа счётчиков остаётся пропажей (mode_fresh)
    return word.decode().strip()


def _install_in(mode, sha, sums, repo, test, user, uhome, work, opt_dir, plist_dir, root_dir, plist_path, latest=False, pam_dir=PAM_DIR):
    first = latest and mode == "install" and not os.path.lexists(root_dir) and not installed_commit(root_dir)
    print("== 1/6. Копия репозитория и коммит " + sha)
    if latest:
        fetch_github(work + "/repo.git", gh_token(user, test))
    else:
        import_objects(repo, work + "/repo.git")
    kind = subprocess.run([GIT, *GITF, "-C", work + "/repo.git", "cat-file", "-t", sha], env=ENV, capture_output=True, text=True)
    if kind.stdout.strip() != "commit":
        die(f"в репозитории нет коммита {sha}" + (": выпуск собран не из ветки main" if latest else ""))
    # байты, а не text=True: универсальные переводы строк превратили бы \r в теме в новую строку (подложную) до очистки
    print(safe_text(run([GIT, *GITF, "-C", work + "/repo.git", "log", "-1", "--format=   коммит %H%n   автор  %an, %ad%n   тема   %s", sha],
                        capture_output=True).stdout.decode("utf-8", errors="replace").rstrip()))
    # Вопроса «y» нет: SHA уже зашит в команду, которую вы вставили из сообщения ревьюера, а сам коммит проверен цепочкой
    # SUMS → SHA256SUMS → sha256 каждого файла. Ввод «y» человеком ничего не добавлял: сверить хеш глазами он мог бы только с тем же
    # сообщением, из которого команда и пришла (в README это названо: «не независимая проверка»). Показ выше — для информации.
    if latest:
        if mode == "update" or installed_commit(root_dir):   # первой установке сравнивать не с чем
            check_descends(work, root_dir, sha)
        # SHA пришёл не из вставленной команды, а с GitHub: при обновлении человек видит, что меняется, и решает сам. Первая установка —
        # без вопроса: сравнивать не с чем, а согласие — сама строка и пароль. Папка установки есть — уже не первая
        if first:
            print("   Первая установка: ставится последний выпуск.")
        else:
            print(safe_text(f"   Изменилось в коде под root с прошлой установки: {', '.join(root_changes(work, root_dir, sha)) or 'ничего'}"))
        # вопрос и в --test-root: тест подменяет confirm и проверяет, что без «y» ничего не ставится
        if not first and not confirm("   Ставить этот выпуск? [y/N] "):
            die("отменено")
    else:
        print("   Ставится ровно этот коммит (SHA — из вставленной вами команды).")
    os.mkdir(work + "/src", 0o755)
    run([GIT, *GITF, "-C", work + "/repo.git", "archive", "-o", work + "/src.tar", sha])
    with tarfile.open(work + "/src.tar", "r:") as tar:
        safe_extract(tar, work + "/src", allow_symlinks=False)
    verify_manifest(work + "/src", sums)

    print("== 2/6. Python (python-build-standalone, sha256 закреплён в коммите)")
    arch = os.uname().machine
    arch = "aarch64" if arch == "arm64" else arch
    entry = None
    with open(work + "/src/install/python-standalone.txt", encoding="utf-8") as f:
        for line in f:
            parts = line.split()
            if len(parts) == 3 and parts[0] == arch:
                entry = parts
    if not entry:
        die(f"нет записи Python для архитектуры {arch}")
    _, url, want = entry
    if not url.startswith("https://github.com/astral-sh/python-build-standalone/releases/download/") or not re.fullmatch(r"[0-9a-f]{64}", want):
        die("неожиданная запись python-standalone.txt")
    run([CURL, "--proto", "=https", "--tlsv1.2", "-fsSL", "-o", work + "/python.tgz", url])
    if sha256_file(work + "/python.tgz") != want:
        die("sha256 архива Python не совпал с закреплённым")
    os.mkdir(work + "/tree", 0o755)
    with tarfile.open(work + "/python.tgz", "r:gz") as tar:
        safe_extract(tar, work + "/tree", allow_symlinks=True)
    py, lib = settle_python(work + "/tree/python", url)
    shutil.rmtree(work + "/tree/python/share", ignore_errors=True)

    print("== 3/6. Telethon и зависимости (по хешам из tg_readd.py.lock)")
    run([py, "-I", work + "/src/install/fetch_deps.py", work + "/src/tg_readd.py.lock",
         lib + "/site-packages"])

    print("== 4/6. Подпись Python и сборка хранителя ключа")
    with open(work + "/python.entitlements", "w", encoding="utf-8") as f:
        f.write(ENTITLEMENTS)
    signed = 0
    for dirpath, _, filenames in os.walk(work + "/tree/python", followlinks=False):
        for name in filenames:
            p = os.path.join(dirpath, name)
            if os.path.islink(p) or not is_macho(p):
                continue
            cmd = [CODESIGN, "--force", "-s", "-", "-o", "runtime", "-i", "local.tg-read.python"]
            if p == py:
                cmd += ["--entitlements", work + "/python.entitlements"]
            run(cmd + [p], stderr=subprocess.DEVNULL)
            signed += 1
    print(f"   Mach-O подписано: {signed}")
    out = run([py, "-I", "-c", "import ssl, asyncio, sqlite3, ctypes, telethon; print(telethon.__version__)"],
              capture_output=True, text=True).stdout.strip()
    print(f"   Python и Telethon работают под hardened runtime: {out}")
    ents = subprocess.run([CODESIGN, "-d", "--entitlements", "-", py], env=ENV, capture_output=True, text=True)
    if "get-task-allow" in ents.stdout + ents.stderr:
        die("get-task-allow в подписи Python")
    for d in ("lib", "libexec", "bin", "etc"):
        os.mkdir(work + "/tree/" + d, 0o755)
    # скрипты, которые пользователь запускает после установки, — отсюда (root), а не из рабочей копии
    shutil.copyfile(work + "/src/install/install.py", work + "/tree/lib/install.py")
    shutil.copyfile(work + "/src/install/update_check.py", work + "/tree/lib/update_check.py")
    os.mkdir(work + "/tree/share", 0o755)
    profiles = terminal_profiles(root_dir)
    for name, data in profiles.items():
        with open(work + "/tree/share/" + name, "wb") as f:
            f.write(data)
    with open(work + "/" + CHECK_LABEL + ".plist", "wb") as f:
        f.write(check_plist(root_dir))
    shutil.copyfile(work + "/src/install/acl-test.sh", work + "/tree/bin/tg-readd-acl-test")
    shutil.copyfile(work + "/src/keyguard/acl-probe.c", work + "/tree/libexec/acl-probe.c")
    with open(work + "/tree/bin/tg-readd-uninstall", "w", encoding="utf-8") as f:
        f.write(f'#!/bin/zsh -f\nexec /Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3 -I '
                f'{root_dir}/lib/install.py uninstall\n')
    os.chmod(work + "/tree/bin/tg-readd-uninstall", 0o755)
    with open(work + "/tree/bin/tg-readd-update", "w", encoding="utf-8") as f:
        f.write(update_wrapper(root_dir))
    os.chmod(work + "/tree/bin/tg-readd-update", 0o755)
    os.chmod(work + "/tree/bin/tg-readd-acl-test", 0o755)
    keyguard = work + "/tree/libexec/tg-keyguard"
    run([CLANG, "-O2", "-Wall", "-framework", "Security", "-framework", "CoreFoundation", "-o", keyguard,
         work + "/src/keyguard/tg-keyguard.c"])
    run([CODESIGN, "--force", "-s", "-", "-o", "runtime", "-i", "local.tg-read.keyguard", keyguard], stderr=subprocess.DEVNULL)

    window = work + "/tree/libexec/tg-confirm"  # окно «подтвердите действие»: ключа не видит
    run([CLANG, "-O2", "-Wall", "-fobjc-arc", "-framework", "Foundation", "-framework", "LocalAuthentication", "-o", window,
         work + "/src/keyguard/tg-confirm.m"])
    run([CODESIGN, "--force", "-s", "-", "-o", "runtime", "-i", "local.tg-read.confirm", window], stderr=subprocess.DEVNULL)

    def cdhash(path):
        r = subprocess.run([CODESIGN, "-d", "-vvv", path], env=ENV, capture_output=True, text=True)
        m = re.search(r"^CDHash=([0-9a-f]+)$", r.stderr, re.M)
        return m.group(1) if m else ""

    new_cd = cdhash(keyguard)
    old_cd = cdhash(root_dir + "/libexec/tg-keyguard") if os.path.exists(root_dir + "/libexec/tg-keyguard") else ""
    for name in ("tg_readd.py", "tg_access.py"):
        shutil.copyfile(f"{work}/src/{name}", f"{work}/tree/lib/{name}")
    # дата выпуска Python (из URL закреплённого архива) и коммит — для напоминания об обновлении в status
    rel = re.search(r"/download/(\d{8})/", url)
    # Touch ID для sudo: вопрос — здесь, пока идёт установка; итог пишется в build-info.json (журнал установки) и в вывод
    pam_fd = open_trusted_dir(pam_dir) if not test else os.open(pam_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # первая установка строкой лишнего не спрашивает: предложение — при первом обновлении
        touchid, line = ("", "") if first else offer_touchid(
            pam_fd, old_build_info(root_dir).get("touchid_sudo", ""), touchid_fingers(user, test), confirm)
    finally:
        os.close(pam_fd)
    if line:
        print(line)
    with open(work + "/tree/lib/build-info.json", "w", encoding="utf-8") as f:
        json.dump({"python_release": rel.group(1) if rel else "", "commit": sha, "repo": repo, "touchid_sudo": touchid}, f)
    with open(work + "/tree/bin/tg-readd", "w", encoding="utf-8") as f:
        f.write(f'#!/bin/zsh -f\nexec {root_dir}/python/bin/python3 -I {root_dir}/lib/tg_readd.py "$@"\n')
    os.chmod(work + "/tree/bin/tg-readd", 0o755)
    socket_path = uhome + "/Library/Application Support/tg-read/tg-readd.sock"
    log_path = uhome + "/Library/Logs/tg-read/tg-readd.log"
    if len(socket_path) >= 100:
        die(f"путь сокета длиннее 100 знаков: {socket_path}")
    with open(work + "/src/install/local.tg-read.daemon.plist.in", encoding="utf-8") as f:
        plist = f.read().replace("@INSTALL_ROOT@", root_dir).replace("@SOCKET@", socket_path).replace("@LOG@", log_path)
    with open(work + "/" + LABEL + ".plist", "w", encoding="utf-8") as f:
        f.write(plist)
    run([PLUTIL, "-lint", work + "/" + LABEL + ".plist", work + "/" + CHECK_LABEL + ".plist", *(work + "/tree/share/" + n for n in profiles)],
        stdout=subprocess.DEVNULL)

    print("== 5/6. Установка в " + root_dir)
    kept = keep_access(root_dir, work + "/tree")
    if kept:
        print(f"   Режим доступа прежний: {kept}")
    finalize_tree(work + "/tree", chown=not test)
    was_loaded = False
    if not test:
        was_loaded = subprocess.run([LAUNCHCTL, "print", f"gui/{user.pw_uid}/{LABEL}"], env=ENV, capture_output=True).returncode == 0
        for lb in (LABEL, CHECK_LABEL):
            subprocess.run([LAUNCHCTL, "bootout", f"gui/{user.pw_uid}/{lb}"], env=ENV, capture_output=True)
        os.close(open_trusted_dir(opt_dir, create_last=True))
    optfd = open_trusted_dir(opt_dir) if not test else os.open(opt_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    plistfd = open_trusted_dir(plist_dir) if not test else os.open(plist_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    workfd = os.open(work, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    tag = secrets.token_hex(4)
    new_name, old_name = f"{ROOT_NAME}.new.{tag}", f"{ROOT_NAME}.old.{tag}"
    os.rename("tree", new_name, src_dir_fd=workfd, dst_dir_fd=optfd)   # переименование между проверенными каталогами
    try:
        os.lstat(ROOT_NAME, dir_fd=optfd)
        had_old = True
    except FileNotFoundError:
        had_old = False
    if had_old:
        os.rename(ROOT_NAME, old_name, src_dir_fd=optfd, dst_dir_fd=optfd)   # если это симлинк, переименуется сама ссылка
    os.rename(new_name, ROOT_NAME, src_dir_fd=optfd, dst_dir_fd=optfd)
    if had_old:
        shutil.rmtree(opt_dir + "/" + old_name, ignore_errors=True)
    place_plist(plistfd, LABEL + ".plist", work + "/" + LABEL + ".plist", test)
    place_plist(plistfd, CHECK_LABEL + ".plist", work + "/" + CHECK_LABEL + ".plist", test)
    for fd in (optfd, plistfd, workfd):
        os.close(fd)
    for name, what in (("tg-keyguard", "хранителя"), ("tg-confirm", "окна подтверждения")):
        if subprocess.run([CODESIGN, "--verify", "--strict", f"{root_dir}/libexec/{name}"], env=ENV, capture_output=True).returncode != 0:
            die(f"подпись {what} не проходит проверку")

    print("== 6/6. Готово")
    print(f"   Установлено из коммита {sha}. CDHash хранителя: {new_cd}")
    by_line = latest and mode == "install"   # get.sh сам продолжает: setup и приложение, советы ему не нужны
    if by_line:
        pass
    elif mode != "update":
        print(f"   Дальше (вы, без sudo): {root_dir}/bin/tg-readd setup — агент, привязка записи или вход, проверка (в команде из сообщения это уже есть)")
    if by_line:
        pass
    elif mode == "update" and new_cd and old_cd and old_cd == new_cd:   # пустой CDHash (сбой codesign) у любой стороны = «изменился»
        print("   Хранитель не менялся (тот же CDHash): запись в Связке остаётся доверенной ему, lock-key не нужен.")
        if was_loaded:
            r = bootstrap_agent(f"gui/{user.pw_uid}", LABEL, plist_path)
            print("   Процесс tg-read перезапущен новой версией." if r.returncode == 0 else
                  f"   Перезапуск не удался ({r.stderr.strip()[:120]}): {root_dir}/bin/tg-readd activate")
        else:
            print(f"   Процесс до обновления не работал и не запущен: {root_dir}/bin/tg-readd activate")
    else:
        what = "не менялся" if new_cd and new_cd == old_cd else "новый"
        print(f"   Хранитель {what}: {root_dir}/bin/tg-readd setup — привяжет запись в Связке к нему (или войдёт, если записи нет) и поднимет процесс.")
        print("   Окон про ключ в нормальной работе нет; любое окно, кроме запроса пароля «Вход» от самой команды setup, — «Отказать».")
    if not test:
        r = bootstrap_agent(f"gui/{user.pw_uid}", CHECK_LABEL, plist_dir + "/" + CHECK_LABEL + ".plist")
        print("   Новую версию система проверяет раз в 4 часа; о ней скажет приложение TG-Read в строке меню (есть terminal-notifier — ещё и уведомление)."
              if r.returncode == 0 else f"   Напоминание о новой версии не запустилось ({r.stderr.strip()[:120]}); заработает после входа.")
    if by_line:
        return 0
    print(f"   Проверка: {root_dir}/bin/tg-readd status")
    print("   Следующее обновление — по уведомлению «Обновление tg-read готово» или одной строкой:")
    print(f"   {root_dir}/bin/tg-readd-update {LATEST}")
    print(f"   {HOW_TO_RUN}")
    return 0


BOOT_WAIT, BOOT_TRIES, BOOT_PAUSE = 20, 10, 0.5   # до 10 с ждать выгрузки, затем до 10 попыток bootstrap через 0,5 с


def bootstrap_agent(domain, label, plist, launchctl=None, sleep=time.sleep):
    """launchctl bootstrap агента после bootout. bootout возвращается раньше, чем старый процесс вышел и launchd забыл службу:
    bootstrap в этот момент отвечает «Bootstrap failed: 5: Input/output error» (14.11.2026: обновление остановило процесс и
    не подняло новый). Поэтому сначала ждём, пока служба пропадёт из домена (launchctl print — не 0), затем повторяем bootstrap.
    Возвращает итог последнего bootstrap (CompletedProcess)."""
    lc = launchctl or (lambda *a: subprocess.run([LAUNCHCTL, *a], env=ENV, capture_output=True, text=True))
    for _ in range(BOOT_WAIT):
        if lc("print", f"{domain}/{label}").returncode != 0:
            break
        sleep(BOOT_PAUSE)
    r = None
    for attempt in range(BOOT_TRIES):
        if attempt:
            sleep(BOOT_PAUSE)
        r = lc("bootstrap", domain, plist)
        if r.returncode == 0:
            break
    return r


def uninstall(opt_dir, plist_dir, test, user):
    if not test and not confirm("   Удалить установку tg-read (/usr/local/opt/tg-readd и LaunchAgent)? [y/N] "):
        die("отменено")
    if not test:
        for lb in (LABEL, CHECK_LABEL):
            subprocess.run([LAUNCHCTL, "bootout", f"gui/{user.pw_uid}/{lb}"], env=ENV, capture_output=True)
    if os.path.isdir(opt_dir) or not test:
        try:
            optfd = open_trusted_dir(opt_dir) if not test else os.open(opt_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            optfd = None
        if optfd is not None:
            tag = secrets.token_hex(4)
            try:
                os.rename(ROOT_NAME, f"{ROOT_NAME}.old.{tag}", src_dir_fd=optfd, dst_dir_fd=optfd)
                shutil.rmtree(f"{opt_dir}/{ROOT_NAME}.old.{tag}", ignore_errors=True)
            except FileNotFoundError:
                pass
            os.close(optfd)
    plistfd = open_trusted_dir(plist_dir) if not test else os.open(plist_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    for name in (LABEL + ".plist", CHECK_LABEL + ".plist"):
        try:
            os.unlink(name, dir_fd=plistfd)
        except FileNotFoundError:
            pass
    os.close(plistfd)
    print("Удалено: установка в /usr/local/opt/tg-readd и LaunchAgent. Запись tg-read в Связке и сессия Telegram остались: "
          "завершите «tg-read» в Telegram → Настройки → Устройства и удалите запись в приложении «Связка ключей» (спросит пароль).")
    return 0


def main(argv):
    sudo_user = os.environ.get("SUDO_USER")   # единственное, что берётся из окружения; остальное отбрасывается
    os.environ.clear()
    os.environ.update(ENV)
    os.umask(0o077)
    args = list(argv[1:])
    test_root = None
    if "--test-root" in args:
        i = args.index("--test-root")
        test_root = args[i + 1] if i + 1 < len(args) else ""
        del args[i:i + 2]
        if not test_root.startswith("/"):
            print("install: --test-root: абсолютный путь", file=sys.stderr)
            return 2
        if os.geteuid() == 0:   # проверка в пустой папке — без sudo: root не пишет в каталог, выбранный вызывающим
            print("install: --test-root запускается без sudo", file=sys.stderr)
            return 2
    if not args or args[0] not in ("install", "update", "uninstall"):
        print("install: режим: install | update | uninstall", file=sys.stderr)
        return 2
    try:
        return install(args[0], args[1] if len(args) > 1 else "", args[2] if len(args) > 2 else "",
                       args[3] if len(args) > 3 else "", test_root, sudo_user)
    except Stop as e:
        print(f"install: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
