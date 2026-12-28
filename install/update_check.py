"""Напоминание о новой версии tg-read: запись для приложения в строке меню и, если стоит terminal-notifier, одно уведомление
macOS на каждый новый выпуск на GitHub. Ничего не ставит.

Запускает LaunchAgent local.tg-read.update-check (файл в /Library/LaunchAgents ставит install.py) от имени пользователя, не от root:
при входе и раз в 4 часа. Интерпретатор — python3 Command Line Tools с -I; сам файл лежит в /usr/local/opt/tg-readd/lib (root).

Ход: запросы к API GitHub через `gh api` (нет gh или входа в нём — через curl без токена) от имени пользователя — последний неизменяемый
выпуск, коммит его тега и сравнение установленного коммита с ним (compare: ahead — новый коммит продолжает установленный). Ни git, ни репозиторий
пользователя здесь не участвуют: в фоне, без человека,
не исполняется ничего из .git (хуки, фильтры, config, который может дописать любой процесс от имени пользователя).
Новее и продолжает установленный — «Обновление tg-read готово»: щелчок открывает Терминал с профилем tg-read-update.terminal, окно
выполняет ровно /usr/local/opt/tg-readd/bin/tg-readd-update --latest (историю main root берёт с GitHub сам, git pull не нужен).
Не продолжает — уведомление «история переписана», без щелчка. Установлено новее выпуска — молчит.

Это подсказка, а не проверка: подделать уведомление может любой процесс пользователя, но поставить что-то оно не может — tg-readd-update
--latest под root сам берёт SHA и SUMS у GitHub, сверяет потомка, показывает коммит и ждёт «y». Тексты коммитов в уведомление не идут.
"""
import json
import os
import re
import subprocess
import sys

ROOT_DIR = "/usr/local/opt/tg-readd"
REPO_API = "repos/latark/tg-read"   # тот же репозиторий, что GITHUB_API в install.py
GH_PATHS = ("/opt/homebrew/bin/gh", "/usr/local/bin/gh")
CURL = "/usr/bin/curl"
NOTIFIERS = ("/opt/homebrew/bin/terminal-notifier", "/usr/local/bin/terminal-notifier")
PROFILE = ROOT_DIR + "/share/tg-read-update.terminal"
GROUP = "local.tg-read.update-check"
SHA = re.compile(r"[0-9a-f]{40}")
TAG = re.compile(r"v\d{1,4}\.\d{1,4}\.\d{1,4}")

# вид уведомления → (текст, открывать ли Терминал по щелчку)
MESSAGES = {
    "ready": ("Обновление tg-read готово. Щелчок — Терминал с tg-readd-update --latest: палец или пароль, коммит, «y».", True),
    "rewritten": ("Новый выпуск tg-read на GitHub не продолжает установленную версию (история переписана). Ничего не ставьте, проверьте.", False),
}


def decide(installed, remote, status, notified):
    """Что показать: None или вид из MESSAGES. status — поле status сравнения GitHub (installed...remote). Одно уведомление на коммит."""
    if not SHA.fullmatch(installed or "") or not SHA.fullmatch(remote or "") or remote in (installed, notified):
        return None
    if status == "ahead":
        return "ready"
    if status == "diverged":
        return "rewritten"
    return None   # behind — установлено новее выпуска; неизвестный ответ — проверим в следующий раз


def gh_api(path):
    """Ответ `gh api` (JSON) или None; нет gh или он отказал (вход устарел) — curl без токена (открытый репозиторий). Окружение собрано заново: GH_*,
    GIT_* и прочее из окружения launchd не проходят."""
    gh = next((p for p in GH_PATHS if os.access(p, os.X_OK)), None)
    env = {"HOME": os.path.expanduser("~"), "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "GH_PROMPT_DISABLED": "1",
           "GH_NO_UPDATE_NOTIFIER": "1"}
    accept = "Accept: application/vnd.github+json"
    curl = [CURL, "-q", "--proto", "=https", "--tlsv1.2", "-fsS", "--max-time", "30", "-H", accept, "https://api.github.com/" + path]
    for cmd in ([[gh, "api", "-H", accept, path]] if gh else []) + [curl]:
        try:
            r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL, cwd="/")
            if r.returncode == 0:
                return json.loads(r.stdout)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            pass
    return None


def remote_release():
    """Коммит последнего неизменяемого выпуска (как resolve_latest в install.py) или ""."""
    release = gh_api(f"{REPO_API}/releases/latest")
    tag = release.get("tag_name") if isinstance(release, dict) and release.get("immutable") is True else None
    if not isinstance(tag, str) or not TAG.fullmatch(tag):
        return ""
    ref = gh_api(f"{REPO_API}/git/ref/tags/{tag}")
    if not isinstance(ref, dict) or ref.get("ref") != f"refs/tags/{tag}":
        return ""
    obj = ref.get("object")
    sha = obj.get("sha", "") if isinstance(obj, dict) and obj.get("type") == "commit" else ""
    return sha if isinstance(sha, str) and SHA.fullmatch(sha) else ""


def compare(installed, remote):
    c = gh_api(f"{REPO_API}/compare/{installed}...{remote}?per_page=1")
    status = c.get("status") if isinstance(c, dict) else None
    return status if isinstance(status, str) else ""


def state_path():
    d = os.path.expanduser("~/Library/Caches/tg-read")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d + "/update-check.json"


def read_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(path, state):
    tmp = path + ".new"
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, path)


def notify_cmd(kind, notifier):
    text, clickable = MESSAGES[kind]
    cmd = [notifier, "-title", "tg-read", "-message", text, "-group", GROUP]
    if clickable:
        cmd += ["-open", "file://" + PROFILE]
    return cmd


def main():
    try:
        with open(ROOT_DIR + "/lib/build-info.json", encoding="utf-8") as f:
            installed = json.load(f).get("commit", "")
    except (OSError, ValueError, AttributeError):
        return 0   # нет установки — нечего сравнивать
    if not isinstance(installed, str) or not SHA.fullmatch(installed):
        return 0
    remote = remote_release()
    if not remote:
        print("update-check: GitHub не ответил (сеть или gh auth) — повторю в следующий раз", file=sys.stderr)
        return 0
    path = state_path()
    old = read_state(path)
    notified = old.get("notified") if isinstance(old.get("notified"), str) else ""
    status = "identical" if remote == installed else compare(installed, remote)
    if not status:
        return 0
    kind = decide(installed, remote, status, "")
    notifier = next((p for p in NOTIFIERS if os.access(p, os.X_OK)), None)
    if kind and notifier and remote != notified:
        try:
            if subprocess.run(notify_cmd(kind, notifier), capture_output=True, timeout=30, stdin=subprocess.DEVNULL).returncode == 0:
                notified = remote
        except (OSError, subprocess.TimeoutExpired):
            pass
    # installed: после обновления приложение видит, что запись о прежней версии
    state = {"notified": notified, "installed": installed, "ready": remote if kind == "ready" else ""}
    if state != old:
        write_state(path, state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
