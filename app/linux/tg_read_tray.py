#!/usr/bin/python3
"""Значок tg-read в панели Linux: подключена ли служба, что tg-read читает сейчас и что читал недавно, вход и настройка ассистента.

Только наблюдает, как и приложение для Mac: состояние — из state.json и ответа status по сокету (лишь у запущенной службы: подключение
подняло бы остановленную), чтения — из папки activity в кэше клиента. Сам запускает одну команду — kickstart; вход и сброс — в окне
терминала, там их пароль спрашивает sudo.

Нужны системные пакеты: python3-gi, GTK 3 и AyatanaAppIndicator3 (README, «Linux»). Без них импортируется всё, кроме окна и меню.
"""
import fcntl
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time

HOME = os.path.expanduser("~")
HERE = os.path.dirname(os.path.realpath(__file__))
SERVER = os.path.join(os.path.dirname(os.path.dirname(HERE)), "tg_read_mcp.py")
CACHE = os.path.join(HOME, ".cache", "tg-read")
STATE = "/var/lib/tg-read/state.json"
SOCKET = "/run/tg-read/tg-readd.sock"
UNIT = "/etc/systemd/system/tg-readd.service"
TOOL = "/usr/local/opt/tg-readd/bin/tg-readd"
LOG = "/var/log/tg-read/tg-readd.log"
EVERY = 3  # секунд между опросами

# --- Состояние (те же правила и слова, что в app/mac: Service.swift, Words.swift) --------------------------------------------------

TITLES = {
    "not_installed": "Служба не установлена", "never_started": "Вход не выполнен", "logged_out": "Вход не выполнен",
    "stopped": "Служба остановлена", "gave_up": "Служба остановилась после нескольких сбоев", "silent": "Служба не отвечает",
    "connecting": "Подключается к Telegram", "needs_login": "Telegram просит войти заново", "offline": "Нет связи с Telegram",
    "ready": "Подключено к Telegram",
}
# Что предложить: надпись в меню и команда tg-readd
STEPS = {
    "never_started": ("Войти…", ["setup"]), "logged_out": ("Войти по QR-коду…", ["login", "--qr"]),
    "needs_login": ("Войти по QR-коду…", ["login", "--qr"]), "gave_up": ("Запустить снова…", ["reset"]),
    "silent": ("Перезапустить…", ["activate"]),
}
ACTIONS = {
    "history": ("Читает", "Чтение"), "context": ("Читает", "Чтение"), "pinned": ("Читает закреплённые", "Закреплённые"),
    "comments": ("Читает комментарии", "Комментарии"), "search": ("Ищет сообщения", "Поиск сообщений"),
    "unread": ("Читает непрочитанное", "Непрочитанное"), "mentions": ("Смотрит упоминания", "Упоминания"),
    "download": ("Скачивает вложения", "Вложения"), "watch": ("Следит за чатом", "Слежение за чатом"),
    "profile": ("Смотрит профиль", "Профиль"), "who": ("Смотрит реакции", "Реакции"),
    "find": ("Ищет публичные чаты", "Поиск публичных чатов"), "posts": ("Ищет посты каналов", "Поиск постов"),
    "chats": ("Смотрит список чатов", "Список чатов"), "folders": ("Смотрит папки", "Папки"), "topics": ("Смотрит темы", "Темы"),
    "saved": ("Читает Избранное", "Избранное"), "status": ("Проверяет связь", "Проверка связи"),
    "accounts": ("Смотрит аккаунты", "Аккаунты"),
    "drafts": ("Смотрит черновики", "Черновики"), "scheduled": ("Смотрит отложенные", "Отложенные"),
    "contacts": ("Смотрит контакты", "Контакты"), "blocked": ("Смотрит заблокированных", "Заблокированные"),
    "calls": ("Смотрит звонки", "Звонки"), "admin-log": ("Смотрит журнал админов", "Журнал админов"),
    "stats": ("Смотрит статистику", "Статистика"), "privacy": ("Смотрит приватность", "Приватность"),
    "folder-link": ("Смотрит папку по ссылке", "Папка по ссылке"), "quick-replies": ("Смотрит быстрые ответы", "Быстрые ответы"),
    "stickers": ("Смотрит стикеры", "Стикеры"), "stories": ("Смотрит истории", "Истории"),
    "send": ("Отправляет сообщение", "Отправка"), "edit": ("Правит сообщение", "Правка"), "react": ("Ставит реакцию", "Реакция"),
    "mark-read": ("Отмечает прочитанным", "Отметка «прочитано»"), "draft": ("Сохраняет черновик", "Черновик"),
    "delete": ("Удаляет сообщения", "Удаление"), "pin": ("Закрепляет сообщение", "Закрепление"),
    "unpin": ("Открепляет сообщение", "Открепление"), "group": ("Меняет группу", "Изменение группы"),
}
ACCESS = {"read": "только чтение", "write": "чтение и запись", "full": "полный доступ"}


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:  # служба работает от другого пользователя
        return True
    except (OSError, OverflowError):
        return False
    return True


def ask_status(path=SOCKET, timeout=3):
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(timeout)
            s.connect(path)
            s.sendall(b'{"op":"status","id":0}\n')
            with s.makefile("rb") as f:
                status = json.loads(f.readline(4_000_000)).get("status")
        return status if isinstance(status, dict) else None
    except (OSError, ValueError, AttributeError, RecursionError):
        return None


def probe(ask=ask_status):
    """(состояние, подробность, режим): подробность — имена аккаунтов для needs_login, время начала для offline; режим — None, если
    служба не ответила."""
    status = None

    def remember():
        nonlocal status
        status = ask()
        return status

    state, extra = observe(remember)
    mode = status.get("access") if status else None
    return state, extra, None if status is None else mode if mode in ACCESS else "read"


def observe(ask):
    if not os.path.exists(UNIT):
        return "not_installed", None
    state = read_json(STATE)
    if not state:
        return "never_started", None
    out = state.get("logged_out") is True
    if state.get("gave_up") is True and not out:
        return "gave_up", None
    if state.get("running") is not True or not alive(state.get("pid")):
        if out:
            return "logged_out", None
        lost = state.get("auth_lost_by")
        return ("needs_login", sorted(lost)) if lost and isinstance(lost, dict) else ("stopped", None)
    status = ask()
    return health(status) if status is not None else ("silent", None)


def health(s):
    accounts = [a for a in s.get("accounts") or [] if isinstance(a, dict)]
    lost = [str(a.get("name", "")) for a in accounts if a.get("auth_lost")]
    if lost or s.get("auth_lost"):
        return "needs_login", lost
    online = s.get("online")
    if online if online is not None else s.get("ready_at") is not None:
        return "ready", None
    if s.get("ready_at") is None and s.get("last_ok") is None:
        return "connecting", None
    return "offline", s.get("offline_since")


def readings(folder=None, at=None):
    """Чтения из папки activity: (идущие, недавние — сначала новые)."""
    folder = folder or os.path.join(CACHE, "activity")
    good = lambda r: isinstance(r, dict) and isinstance(r.get("cmd"), str) and isinstance(r.get("started"), (int, float))  # noqa: E731
    now = []
    try:
        names = os.listdir(folder)
    except OSError:
        names = []
    for name in names:
        if name.endswith(".json") and name != "recent.json":
            r = read_json(os.path.join(folder, name))
            if good(r) and alive(r.get("pid")):
                now.append(r)
    recent = read_json(os.path.join(folder, "recent.json")).get("recent")
    recent = [r for r in recent if good(r) and not (r["cmd"] in ("status", "accounts") and r.get("ok") is True)] if isinstance(recent, list) else []
    at = at or time.time()
    fresh = lambda t: not isinstance(t, (int, float)) or at - 7 * 86400 < t <= at + 86400  # noqa: E731 — позже — часы переводили
    recent = [r for r in recent if fresh(r.get("ended"))]
    return sorted(now, key=lambda r: r["started"]), folded(recent[::-1])


SAME = ("cmd", "chat", "by", "session", "folder", "why", "account", "ok")


def folded(recent):
    """Одинаковые чтения подряд — одной строкой: остаётся последнее, times — сколько их было."""
    out = []
    for r in recent:
        if out and all(out[-1].get(k) == r.get(k) for k in SAME):
            out[-1]["times"] += 1
        else:
            out.append({**r, "times": 1})
    return out


# --- Слова -------------------------------------------------------------------------------------------------------------------------


def age(t, now=None):
    try:
        s = int(min(max(0, (now or time.time()) - t), 1e11))
    except (TypeError, ValueError):
        s = 0
    if s < 60:
        return "меньше минуты"
    return f"{s // 60} мин" if s < 3600 else f"{s // 3600} ч" if s < 86400 else f"{s // 86400} дн"


def title(state, extra, _mode=None):
    if state == "needs_login" and extra and len(extra) > 1:
        return f"{TITLES[state]}: {', '.join(extra)}"
    if state == "offline" and extra:
        return f"{TITLES[state]}, {age(extra)}"
    return TITLES[state]


def phrase(r, done, now=None):
    what = ACTIONS.get(r["cmd"], ("Читает", "Чтение"))[done]
    chat, by = r.get("chat"), r.get("by")
    parts = [f"{what}: «{chat}»" if chat else what, *([str(r["why"])] if r.get("why") else [])]
    if by or "why" in r:  # в записях прежних версий программы может не быть: кто запускал, неизвестно
        parts.append(str(by) if by else "запуск из терминала")
    if done and r.get("times", 1) > 1:
        parts.append(f"подряд: {r['times']}")
    if done:
        ended = r.get("ended", 0)
        old = age(ended, now)
        parts.append("только что" if old == "меньше минуты" else f"{old} назад")
        if r.get("ok") is False:
            parts.append("не удалось")
    return " · ".join(parts)


def icon(state, working):
    if state not in ("ready", "connecting"):
        return "problem"
    return "reading" if working else "idle"


# --- Подключение ассистента --------------------------------------------------------------------------------------------------------

ASSISTANTS = (
    ("Claude Desktop", "Настройки → Для разработчиков → Изменить конфигурацию"),
    ("Codex и ChatGPT", "Файл ~/.codex/config.toml"),
)


def find_uv():
    places = (f"{HOME}/.local/bin/uv", "/usr/local/bin/uv", "/usr/bin/uv", f"{HOME}/.cargo/bin/uv")
    return next((p for p in places if os.access(p, os.X_OK)), None) or shutil.which("uv")


def config(name, uv, server=SERVER):
    # Без настроек uv из папки, где открыт ассистент: чужой проект подставил бы через uv.toml свой адрес загрузки
    args = ["run", "--quiet", "--no-config", "--directory", os.path.dirname(server), "--locked", "--script", server]
    entry = {"command": uv, "args": args}
    if name == "Codex и ChatGPT":  # строка JSON — годная строка TOML
        quoted = [json.dumps(v, ensure_ascii=False) for v in (uv, args)]
        return f"[mcp_servers.tg-read]\ncommand = {quoted[0]}\nargs = {quoted[1]}\ntool_timeout_sec = 300\n"
    return json.dumps({"mcpServers": {"tg-read": entry}}, ensure_ascii=False, indent=2) + "\n"


# --- Окно терминала ----------------------------------------------------------------------------------------------------------------

TERMINALS = (("ptyxis", "--"), ("kgx", "--"), ("gnome-terminal", "--"), ("konsole", "-e"), ("xfce4-terminal", "-x"), ("mate-terminal", "-x"),
             ("tilix", "-e"), ("kitty", None), ("alacritty", "-e"), ("foot", None), ("x-terminal-emulator", "-e"), ("xterm", "-e"))


def terminal_command(args, which=shutil.which):
    """Команда tg-readd в окне терминала. После неё окно ждёт Enter: иначе итог и ошибку не успеть прочитать."""
    found = next(((which(name), flag) for name, flag in TERMINALS if which(name)), None)
    if not found:
        return None
    run = ["/bin/sh", "-c", '"$@"; printf "\\nГотово. Enter — закрыть окно. "; read -r _', "sh", TOOL, *args]
    return [found[0], *([found[1]] if found[1] else []), *run]


# --- Меню --------------------------------------------------------------------------------------------------------------------------


class Tray:
    def __init__(self, gtk, glib, indicator):
        self.gtk, self.glib = gtk, glib
        self.shown, self.notice, self.starting, self.window = None, "", False, None
        self.app = indicator.Indicator.new("tg-read", self.picture("idle"), indicator.IndicatorCategory.APPLICATION_STATUS)
        self.app.set_title("TG-Read")
        self.app.set_status(indicator.IndicatorStatus.ACTIVE)
        self.show(("connecting", None, None), [], [])
        threading.Thread(target=self.watch, daemon=True).start()

    @staticmethod
    def picture(name):
        return os.path.join(HERE, "icons", f"tg-read-{name}.svg")

    def watch(self):
        while True:
            self.glib.idle_add(self.show, probe(), *readings())
            time.sleep(EVERY)

    def show(self, state, now, recent):
        """Меню пересобирается, только когда изменились слова: открытое меню от замены закрылось бы."""
        rows = [title(*state), self.notice, *(phrase(r, 0) for r in now), *(phrase(r, 1) for r in recent[:8])]
        shown = (rows, self.starting, state[0], state[2])
        if shown == self.shown:
            return
        self.shown = shown
        gtk, menu = self.gtk, self.gtk.Menu()

        def add(text, action=None, to=menu):
            item = gtk.MenuItem(label=text)
            item.set_sensitive(action is not None)
            if action:
                item.connect("activate", lambda _: action())
            to.append(item)
            return item

        add(title(*state))
        if self.notice:
            add(self.notice)
        for r in now:
            add(phrase(r, 0))
        menu.append(gtk.SeparatorMenuItem())
        if state[0] == "stopped":
            add("Запускается…" if self.starting else "Запустить службу", None if self.starting else self.start)
        elif state[0] in STEPS:
            label, args = STEPS[state[0]]
            add(label, lambda: self.terminal(args))
        if state[0] in ("gave_up", "silent"):
            add("Открыть журнал", lambda: subprocess.Popen(["xdg-open", LOG]))
        past = gtk.Menu()
        for r in recent[:8]:
            add(phrase(r, 1), to=past)
        if not recent:
            add("Чтений не было", to=past)
        add("Недавно", lambda: None).set_submenu(past)
        if state[2]:
            add(f"Доступ: {ACCESS[state[2]]}. Изменить…", lambda: self.terminal(["access"]))
        add("Подключить ассистента…", self.connect)
        menu.append(gtk.SeparatorMenuItem())
        add("Выйти", gtk.main_quit)
        menu.show_all()
        self.app.set_menu(menu)
        self.app.set_icon_full(self.picture(icon(state[0], bool(now))), title(*state))

    def start(self):
        self.starting, self.notice = True, ""

        def run():
            try:
                ok = subprocess.run([TOOL, "kickstart"], stdin=subprocess.DEVNULL, capture_output=True, check=False).returncode == 0
            except OSError:
                ok = False
            self.starting, self.notice = False, "" if ok else "Запустить не удалось, причина — в журнале"

        threading.Thread(target=run, daemon=True).start()

    def terminal(self, args):
        command = terminal_command(args)
        try:
            if not command:
                raise OSError
            subprocess.Popen(command, start_new_session=True)
            self.notice = ""
        except OSError:
            self.notice = f"Выполните в терминале: {TOOL} {' '.join(args)}"

    def connect(self):
        """Окно, а не пункт «Скопировать»: в Wayland буфер обмена доступен только программе, в окне которой нажали кнопку."""
        gtk = self.gtk
        if self.window:
            return self.window.present()
        win = self.window = gtk.Window(title="Подключить ассистента — TG-Read", default_width=560, border_width=18)
        win.connect("destroy", lambda _: setattr(self, "window", None))
        box = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=12)
        choice, place, text = gtk.ComboBoxText(), gtk.Label(xalign=0, wrap=True), gtk.TextView(editable=False, monospace=True)
        copy, uv = gtk.Button(label="Скопировать"), find_uv()
        for name, _ in ASSISTANTS:
            choice.append_text(name)

        def change(_=None):
            name, where = ASSISTANTS[choice.get_active()]
            place.set_text(f"Куда вставить: {where}")
            text.get_buffer().set_text(config(name, uv) if uv else "Сначала установите uv: https://docs.astral.sh/uv")
            copy.set_label("Скопировать")
            copy.set_sensitive(bool(uv))

        def put(_):
            board = gtk.Clipboard.get_default(win.get_display())
            board.set_text(config(ASSISTANTS[choice.get_active()][0], uv), -1)
            board.store()
            copy.set_label("Скопировано")

        choice.connect("changed", change)
        copy.connect("clicked", put)
        choice.set_active(0)
        note = gtk.Label(label="Прочитанные сообщения попадут в этого ассистента и в его модель.", xalign=0, wrap=True)
        note.get_style_context().add_class("dim-label")
        for w in (choice, place, text, copy, note):
            box.pack_start(w, w is text, w is text, 0)
        win.add(box)
        win.show_all()
        win.present()


def main():
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        try:
            gi.require_version("AyatanaAppIndicator3", "0.1")
            from gi.repository import AyatanaAppIndicator3 as Indicator
        except (ValueError, ImportError):
            gi.require_version("AppIndicator3", "0.1")
            from gi.repository import AppIndicator3 as Indicator
        from gi.repository import GLib, Gtk
    except (ValueError, ImportError):
        return "Для значка нужны системные пакеты GTK 3 и AyatanaAppIndicator3: README tg-read, «Linux»."
    if sys.argv[1:] == ["--check"]:
        return 0
    if not Gtk.init_check(None)[0]:
        return "Нет графического сеанса."
    os.makedirs(CACHE, mode=0o700, exist_ok=True)
    lock = os.open(os.path.join(CACHE, "tray.lock"), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0  # значок уже есть
    GLib.set_prgname("tg-read")
    tray = Tray(Gtk, GLib, Indicator)
    Gtk.main()
    del tray
    return 0


if __name__ == "__main__":
    sys.exit(main())
