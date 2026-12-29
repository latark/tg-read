"""Режимы доступа процесса tg-read: что можно сверх чтения, при каких полях и когда нужно «да» человека.

Угроза: чужое сообщение убеждает ассистента что-то отправить или удалить. Ассистент работает от имени того же пользователя, что и
человек, поэтому «человек разрешил» от клиента или MCP-сервера ничего не доказывает: окно показывает сам процесс, а текст окна
он составляет по тому, что сам узнал у Telegram.

  read    только чтение; этот файл тогда ничего не разрешает
  write   ещё и сообщения: отправить, исправить своё, реакция, «прочитано», черновик (WRITE)
  full    ещё и необратимое: удалить, закрепить, участники, создание групп (MANAGE); на каждое действие — окно

Режим лежит в файле root (Mac — /usr/local/opt/tg-readd/etc/access, Linux — /etc/tg-read/access) и меняется только командой человека
tg-readd access. Файла нет или он вызывает сомнение — read. Ставится под root рядом с tg_readd.py.
"""

import asyncio
import contextlib
import hmac
import json
import math
import os
import stat
import time
import unicodedata
from datetime import UTC, datetime

from telethon import utils
from telethon.tl import functions, types

MODES = ("read", "write", "full")
MODE_NAMES = {"read": "только чтение", "write": "чтение и запись", "full": "полный доступ"}
MODE_TEXT = {
    "read": "Ассистент только читает: ничего не отправит, не удалит и не отметит прочитанным.",
    "write": "Ассистент сможет от вашего имени отправлять сообщения, править свои (в каналах, где вы админ, — и чужие\n"
             "посты), ставить реакции, отмечать чаты прочитанными и сохранять черновики.\n"
             "В чат, где вы ещё ничего не писали, — только после вашего «да» в окне системы.\n"
             "Риск: чужое сообщение может уговорить ассистента написать не то или не туда, и собеседник это увидит.",
    "full": "То же, что write, и ещё: удалять сообщения, закреплять, менять название и описание групп, добавлять и удалять\n"
            "участников, назначать админов, создавать группы и каналы, вступать и выходить. На каждое такое действие процесс\n"
            "спросит вас в окне системы. Удалённое у всех вернуть нельзя: читайте окно, прежде чем подтвердить.",
}
TRUSTED_UID = 0  # чей файл режима принимается; тесты подменяют

WRITE = {"messages.SendMessageRequest", "messages.EditMessageRequest", "messages.SendReactionRequest", "messages.ReadHistoryRequest",
         "channels.ReadHistoryRequest", "messages.SaveDraftRequest"}
MANAGE = {"messages.DeleteMessagesRequest", "channels.DeleteMessagesRequest", "messages.UpdatePinnedMessageRequest",
          "messages.EditChatTitleRequest", "channels.EditTitleRequest", "messages.EditChatAboutRequest", "messages.AddChatUserRequest",
          "channels.InviteToChannelRequest", "messages.DeleteChatUserRequest", "channels.EditBannedRequest", "channels.EditAdminRequest",
          "messages.CreateChatRequest", "channels.CreateChannelRequest", "channels.JoinChannelRequest", "channels.LeaveChannelRequest"}
EXTRA = {"read": set(), "write": WRITE, "full": WRITE | MANAGE}

READ_MARKS = {"messages.ReadHistoryRequest", "channels.ReadHistoryRequest"}
VISIBLE = {"messages.SendMessageRequest", "messages.EditMessageRequest", "messages.SendReactionRequest"} | READ_MARKS  # видят другие
FIRST_CONTACT = (VISIBLE - READ_MARKS) | {"messages.SaveDraftRequest"}  # в чат, где владелец ещё не писал, — после его «да»
# «Прочитано» — без вопроса: слов ассистента не несёт, собеседник видит лишь вторую галочку, а отмечают обычно каналы и группы, где
# владелец и не пишет. Окно на каждый такой чат приучило бы нажимать «да» не глядя.
NO_QUESTION = READ_MARKS
LIMITED = VISIBLE - READ_MARKS  # под лимитом отправок
SEND_PAUSE, SEND_HOURLY, SEND_DAILY = 3, 30, 200
SEND_QUEUE = 10  # дольше этого своей очереди отправка не ждёт, с
CONFIRM_TIME = 60  # сколько окно ждёт человека, с
DENIALS, DENIAL_PAUSE = 3, 600  # столько «нет» подряд — и столько секунд окон не будет
# Человек видит в окне всё, что подтверждает: не помещается — отказ, а не обрезка. Поэтому и пределы за раз небольшие
OWN_PAGES = 3  # страниц истории чата (по 100), где ищем сообщение владельца
# Весь текст окна, с именем аккаунта. macOS молча, без «…», обрезает его на 512 знаках (проверено на окне): человек подтвердил бы то, чего
# не видит. 500 — с запасом; на Linux предел тот же. Считаем в единицах UTF-16 (units): так длину считает macOS, эмодзи — две единицы.
WINDOW_MAX = 500
SHOWN_MAX = 300  # из них — на текст, который ассистент хочет записать
NAME_MIN, SAID_MIN = 16, 8  # короче этого названия и выдержки из сообщений не режем: не помещается и так — отказ
DELETE_MAX, PEOPLE_MAX = 5, 5
TEXT_MAX, TITLE_MAX, ABOUT_MAX = 4096, 128, 255
ACCESS_FRESH = 600  # столько секунд после записи режима отсутствие счётчиков — новый старт, а не пропажа
BAN_MIN, BAN_MAX = 120, 366 * 86400  # Telegram считает запрет короче 30 с и длиннее 366 суток вечным; запас — на окно
SERVICE_CHAT = 777000


class Refused(RuntimeError):
    """Запрос отклонён проверкой процесса (до отправки в Telegram). Текст попадает в журнал: без названий и сообщений."""


def read_mode(path):
    """(режим, замечание). Всё, кроме обычного файла root без записи другим с одним известным словом, — read."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return "read", ""
    except OSError as e:
        return "read", f"файл режима не прочитан ({e.strerror})"
    try:
        for st, right in ((os.fstat(fd), stat.S_ISREG), (os.lstat(os.path.dirname(path)), stat.S_ISDIR)):
            if not right(st.st_mode) or st.st_uid != TRUSTED_UID or st.st_mode & 0o022:
                return "read", "файл режима не принадлежит root или доступен на запись другим"
        word = os.read(fd, 64).decode("ascii", "replace")
    except OSError as e:
        return "read", f"файл режима не прочитан ({e.strerror})"
    finally:
        os.close(fd)
    mode = word.removesuffix("\n")
    return (mode, "") if mode in MODES else ("read", "файл режима испорчен")


def mode_fresh(path):
    """Человек записал режим только что: счётчиков ещё может не быть."""
    try:
        return 0 <= time.time() - os.lstat(path).st_mtime < ACCESS_FRESH and not read_mode(path)[1]
    except OSError:
        return False


def write_mode(path, mode):
    """Записать режим (только root). Замена неделима: обрыв оставит прежний файл."""
    if mode not in MODES:
        raise ValueError(mode)
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o755, exist_ok=True)
    st = os.lstat(folder)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != TRUSTED_UID or st.st_mode & 0o022:
        raise SystemExit(f"{folder}: папка не принадлежит root или доступна на запись другим — режим не меняю.")
    tmp = f"{path}.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            os.fchmod(f.fileno(), 0o644)
            f.write(mode + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


# --- Счётчики на диске ----------------------------------------------------------------------------------------------
# Файлы лежат там, куда пишет пользователь службы (на Mac это сам владелец, а значит и любая его программа), поэтому каждая запись
# подписана. Правка, порча и пропажа дают паузу и исчерпанный лимит. От возврата прежней подписанной копии подпись не защищает.


def record_key(auth_key):
    """Ключ подписи — HKDF-SHA256 (RFC 5869) от auth_key: по нему сам auth_key не восстановить. Живёт только в памяти процесса."""
    secret = hmac.digest(b"tg-read counters v1", auth_key, "sha256")
    return hmac.digest(secret, b"hmac-sha256\x01", "sha256")


class Record:
    """Подписанный файл. write(данные, имя) — неделимая запись; fresh — человек только что записал режим (mode_fresh)."""

    def __init__(self, path, key, write, fresh=False):
        self.path, self.name, self.key, self.write, self.fresh = path, os.path.basename(path), key, write, fresh

    def _mac(self, text):
        return hmac.new(self.key, f"{self.name}\n{text}".encode(), "sha256").hexdigest()  # имя — чтобы записи не подменяли друг друга

    def load(self):
        """Словарь; None — новый старт; False — записи нет, она испорчена или подписана не нами."""
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
            text, mac = raw["data"], raw["mac"]
            if not hmac.compare_digest(self._mac(text).encode(), mac.encode()):
                return False
            data = json.loads(text)
        except FileNotFoundError:
            return None if self.fresh else False
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            return False
        if self.fresh and data.get("lost"):  # закрыто из-за пропажи, и человек записал режим заново
            return None
        return data

    def save(self, data):
        text = json.dumps(data, sort_keys=True)
        self.write({"data": text, "mac": self._mac(text)}, self.name)

    def drop(self):
        """Новое не записалось, а прежнее уже неверно: без файла следующий старт будет закрытым."""
        with contextlib.suppress(OSError):
            os.unlink(self.path)


# --- Поля запросов --------------------------------------------------------------------------------------------------
# Закрытый список: поле, которого здесь нет, должно быть пустым. Поэтому отложенная отправка, вложения, счета, кнопки, send_as,
# эффекты, оплата и поля будущих слоёв Telegram не проходят, даже если о них никто не вспомнил.


def _flag(v):
    return v is None or isinstance(v, bool)


def _id(v):
    return isinstance(v, int) and not isinstance(v, bool) and 0 < v < 2**63


def _text(limit, empty=False):
    return lambda v: isinstance(v, str) and len(v) <= limit and (empty or bool(v.strip()))


def _peer(v):
    return isinstance(v, (types.InputPeerSelf, types.InputPeerUser, types.InputPeerChat, types.InputPeerChannel))


def _user(v):
    return isinstance(v, types.InputUser)


def _channel(v):
    return isinstance(v, types.InputChannel)


def _list(check, limit):
    return lambda v: isinstance(v, list) and 0 < len(v) <= limit and all(check(x) for x in v)


def _only(v, allowed):
    """У объекта заполнены только поля allowed."""
    return all(k in allowed or x is None or x is False for k, x in vars(v).items() if not k.startswith("_"))


def _reply(v):
    return v is None or (isinstance(v, types.InputReplyToMessage) and _only(v, {"reply_to_msg_id", "top_msg_id"})
                         and _id(v.reply_to_msg_id) and (v.top_msg_id is None or _id(v.top_msg_id)))


def _reaction(v):
    return v is None or v == [] or (isinstance(v, list) and len(v) == 1 and isinstance(v[0], types.ReactionEmoji)
                                    and _text(16)(v[0].emoticon))


def ban_until(v):
    """Срок запрета; None — навсегда. По проводу «навсегда» — нулевое время, и Telethon читает его как 1970 год."""
    return v.until_date if v.until_date is not None and v.until_date.timestamp() > 0 else None


def _ban(v):
    """Ровно два случая: закрыть вход (навсегда или на срок) и снять все запреты."""
    return (isinstance(v, types.ChatBannedRights) and _only(v, {"view_messages", "until_date"})
            and (bool(v.view_messages) or ban_until(v) is None))


ADMIN_RIGHTS = {"change_info": "менять описание", "post_messages": "публиковать", "edit_messages": "править сообщения",
                "delete_messages": "удалять сообщения", "ban_users": "блокировать участников", "invite_users": "приглашать",
                "pin_messages": "закреплять", "manage_call": "вести эфиры", "manage_topics": "управлять темами"}


def _admin(v):
    # add_admins и anonymous не выдаются: через нового админа группу можно увести
    return isinstance(v, types.ChatAdminRights) and _only(v, set(ADMIN_RIGHTS))


_PREVIEW = {"no_webpage": lambda v: v is True}  # предпросмотр заставил бы Telegram открыть ссылку из текста
FIELDS = {
    "messages.SendMessageRequest": {"peer": _peer, "message": _text(TEXT_MAX), "reply_to": _reply,
                                    "random_id": lambda v: isinstance(v, int) and v != 0, **_PREVIEW},
    "messages.EditMessageRequest": {"peer": _peer, "id": _id, "message": _text(TEXT_MAX), **_PREVIEW},
    "messages.SendReactionRequest": {"peer": _peer, "msg_id": _id, "reaction": _reaction},
    "messages.ReadHistoryRequest": {"peer": _peer, "max_id": _id},
    "channels.ReadHistoryRequest": {"channel": _channel, "max_id": _id},
    "messages.SaveDraftRequest": {"peer": _peer, "message": _text(TEXT_MAX), "reply_to": _reply, **_PREVIEW},
    "messages.DeleteMessagesRequest": {"id": _list(_id, DELETE_MAX), "revoke": _flag},
    "channels.DeleteMessagesRequest": {"channel": _channel, "id": _list(_id, DELETE_MAX)},
    "messages.UpdatePinnedMessageRequest": {"peer": _peer, "id": _id, "silent": _flag, "unpin": _flag, "pm_oneside": _flag},
    "messages.EditChatTitleRequest": {"chat_id": _id, "title": _text(TITLE_MAX)},
    "channels.EditTitleRequest": {"channel": _channel, "title": _text(TITLE_MAX)},
    "messages.EditChatAboutRequest": {"peer": _peer, "about": _text(ABOUT_MAX, empty=True)},
    "messages.AddChatUserRequest": {"chat_id": _id, "user_id": _user, "fwd_limit": lambda v: isinstance(v, int) and 0 <= v <= 100},
    "channels.InviteToChannelRequest": {"channel": _channel, "users": _list(_user, PEOPLE_MAX)},
    "messages.DeleteChatUserRequest": {"chat_id": _id, "user_id": _user},
    "channels.EditBannedRequest": {"channel": _channel, "participant": lambda v: isinstance(v, types.InputPeerUser), "banned_rights": _ban},
    "channels.EditAdminRequest": {"channel": _channel, "user_id": _user, "admin_rights": _admin, "rank": lambda v: v in (None, "")},
    "messages.CreateChatRequest": {"users": _list(_user, PEOPLE_MAX), "title": _text(TITLE_MAX)},
    "channels.CreateChannelRequest": {"title": _text(TITLE_MAX), "about": _text(ABOUT_MAX, empty=True), "broadcast": _flag, "megagroup": _flag},
    "channels.JoinChannelRequest": {"channel": _channel},
    "channels.LeaveChannelRequest": {"channel": _channel},
}


def check_fields(name, r):
    """Поля пишущего запроса — по закрытому списку. Бросает Refused."""
    rules = FIELDS[name]
    for key, value in vars(r).items():
        if key.startswith("_"):
            continue
        rule = rules.get(key)
        if rule is None:
            if value is not None and value is not False:
                raise Refused(f"{name}: поле {key} не разрешено")
        elif not rule(value):
            raise Refused(f"{name}: недопустимое значение поля {key}")


# --- Текст окна ------------------------------------------------------------------------------------------------------

_QUOTES = dict.fromkeys(map(ord, "«»„“”‟\"‹›"), "'")
_BLANK = {"\u115f", "\u1160", "\u2800", "\u3164", "\uffa0", "\ufffc"}  # рисуются пустым местом, но к пробелам не относятся
_UNSEEN = {"\u034f", "\u17b4", "\u17b5", "\u180b", "\u180c", "\u180d", "\u180f", "\U00016fe4"}  # не рисуются, но числятся надстрочными
ZWNJ, ZWJ, TEXT_STYLE, EMOJI_STYLE, KEYCAP = "\u200c", "\u200d", "\ufe0e", "\ufe0f", "\u20e3"
FSI, PDI = "\u2068", "\u2069"  # между ними направление письма своё: арабское имя не переставит слова вопроса вокруг себя
MARKUP = False  # окно понимает разметку (polkit): ставит tg_readd_linux
_MARKUP = str.maketrans("<>&", "＜＞＆")


def units(s):
    """Длина в единицах UTF-16."""
    return len(s) + sum(c > "\uffff" for c in s)


def clean(s, limit=60):
    """Чужой текст для окна: одна строка без управляющих, невидимых и меняющих направление знаков. Кавычки заменены: название чата
    не закроет наши «…» и не допишет к вопросу своих слов."""
    kept = []
    for c in str(s or "")[:20_000]:
        kind = unicodedata.category(c)
        if c in _BLANK or kind in ("Zs", "Zl", "Zp") or c in "\t\r\n":
            kept.append(" ")
        elif kind[0] != "C" and not 0xFE00 <= ord(c) <= 0xFE0F and not 0xE0100 <= ord(c) <= 0xE01EF:
            kept.append(c)
    # Не больше двух надстрочных знаков подряд: «zalgo» закрыл бы соседние строки окна
    out, marks = [], 0
    for c in kept:
        marks = marks + 1 if unicodedata.category(c)[0] == "M" else 0
        if marks <= 2:
            out.append(c)
    text = " ".join("".join(out).split()).translate(_QUOTES)
    if MARKUP:
        text = text.translate(_MARKUP)
    if units(text) <= limit:
        return text
    text = text[:limit - 1]
    while units(text) > limit - 1:
        text = text[:-1]
    return text.rstrip() + "…"


def apart(s):
    """Вставка в вопрос с собственным направлением письма. Самих FSI и PDI внутри нет: clean их вырезает, whole отклоняет."""
    return FSI + s + PDI


def plain(s):
    """Текст окна без наших FSI и PDI: то, что человек видит."""
    return s.replace(FSI, "").replace(PDI, "")


def quoted(s, limit=60):
    return f"«{apart(clean(s, limit) or 'без названия')}»"


def _picture(c):
    """Эмодзи или стрелка — то, к чему относятся выбор вида и соединитель."""
    kind = unicodedata.category(c) if c else ""
    return kind == "So" and (ord(c) >= 0x2190 or c in "©®") or kind == "Sm" and (0x2190 <= ord(c) <= 0x21FF or 0x25FB <= ord(c) <= 0x25FE)


def _cursive(c):
    """Буква или огласовка арабского, сирийского письма или нко: там соединители меняют вид соседних букв."""
    return bool(c) and unicodedata.category(c)[0] in "LM" and (0x600 <= ord(c) <= 0x7FF or 0x860 <= ord(c) <= 0x8FF or 0xFB50 <= ord(c) <= 0xFEFC)


def in_place(s, i):
    """Стоит ли невидимый знак s[i] (ZWJ, ZWNJ, FE0E, FE0F) там, где он нужен. Второй подряд места не имеет: его сосед — не буква и не эмодзи."""
    c, before, after = s[i], s[i - 1:i], s[i + 1:i + 2]
    if c in (TEXT_STYLE, EMOJI_STYLE):
        if before and before in "0123456789#*":
            return after == KEYCAP
        return _picture(before) or bool(before) and before in "\u203c\u2049\u2122\u2139\u3030"
    if c == ZWJ and _picture(after):
        base = s[:i].removesuffix(EMOJI_STYLE)
        if base and 0x1F3FB <= ord(base[-1]) <= 0x1F3FF:  # цвет кожи
            base = base[:-1]
        return _picture(base[-1:])
    if _cursive(before) and _cursive(after):
        return True
    letter = lambda x: bool(x) and unicodedata.category(x)[0] == "L"  # noqa: E731
    virama = lambda x: bool(x) and unicodedata.combining(x) == 9  # noqa: E731  # индийские письменности
    return virama(before) and letter(after) or c == ZWJ and letter(before) and virama(after)


def squeeze(s):
    """Текст без пробелов и переносов: только в них показанное может отличаться от отправляемого."""
    return "".join(s.split())


def whole(s, limit=SHOWN_MAX):
    """Текст, который запрос запишет в Telegram, — в окне целиком и дословно, кроме пробелов и переносов. Не помещается или в нём есть то,
    чего человек не увидит, — отказ. Кавычки в нём настоящие, поэтому в окне он идёт последним или с длиной."""
    if units(s) > limit:
        raise Refused(f"это действие подтверждает человек, а окно показывает не больше {limit} знаков (здесь {units(s)}, эмодзи — за два): сократите текст")
    if MARKUP and any(c in "<>&" for c in s):
        raise Refused("это действие подтверждает человек, а окно polkit понимает знаки «<», «>» и «&» как разметку: замените их словами")
    marks = 0
    for i, c in enumerate(s):
        kind = unicodedata.category(c)
        if c in (ZWNJ, ZWJ) or 0xFE00 <= ord(c) <= 0xFE0F:
            hidden = c not in (ZWNJ, ZWJ, TEXT_STYLE, EMOJI_STYLE) or not in_place(s, i)
        else:
            marks = marks + 1 if kind[0] == "M" else 0
            hidden = kind[0] == "C" and c not in "\t\r\n" or c in _BLANK or c in _UNSEEN or 0xE0100 <= ord(c) <= 0xE01EF or marks > 2
        if hidden:
            raise Refused("в тексте есть невидимые знаки: в окне подтверждения человек их не увидит — уберите их")
    text = " ".join(s.split())
    return f"«{apart(text) if any(unicodedata.bidirectional(c) in ('R', 'AL', 'AN') for c in text) else text}»"


def written(r):
    """Слова ассистента, которые запрос запишет в Telegram."""
    texts = [getattr(r, field, None) for field in ("message", "title", "about")]
    return [x for x in [*texts, *(e.emoticon for e in getattr(r, "reaction", None) or [])] if isinstance(x, str)]


def entity_text(e, limit=60):
    """Имя или название и то, что подделать нельзя: @ник либо id."""
    title = getattr(e, "title", None) or " ".join(filter(None, (getattr(e, "first_name", None), getattr(e, "last_name", None))))
    nick = getattr(e, "username", None) or next((u.username for u in getattr(e, "usernames", None) or [] if u.active), None)
    return f"{quoted(title, limit)} ({'@' + clean(nick, 40) if nick else 'id ' + str(e.id)})"


def place_text(e, limit=60):
    """Чат в окне; None — Избранное."""
    if e is None:
        return "Избранное"
    if isinstance(e, types.User):
        return f"личный чат с {entity_text(e, limit)}"
    return ("канал " if getattr(e, "broadcast", False) else "группа ") + entity_text(e, limit)


def fit(make, most, least):
    """make(предел чужих слов) — с наибольшим пределом, при котором текст помещается в окно; не помещается и с least — отказ даст Window.ask."""
    for limit in range(most, least - 1, -1):
        text = make(limit)
        if units(text) <= WINDOW_MAX:
            break
    return text


def messages_word(n):
    if n % 10 == 1 and n % 100 != 11:
        return "сообщение"
    return "сообщения" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "сообщений"


def peer_key(p):
    return type(p).__name__, getattr(p, "user_id", None) or getattr(p, "chat_id", None) or getattr(p, "channel_id", None)


class Facts:
    """Сведения для окна — только из Telegram. ask(запрос) отправляет читающий запрос от имени процесса; service(сообщение) — из служебного
    ли оно чата 777000, переслано из него или отвечает на него (tg_readd.is_service_item)."""

    def __init__(self, ask, service):
        self.ask, self.service = ask, service

    async def entity(self, p):
        if isinstance(p, (types.InputPeerSelf, types.InputUserSelf)):
            return None
        if isinstance(p, (types.InputPeerUser, types.InputUser)):
            found = await self.ask(functions.users.GetUsersRequest([types.InputUser(p.user_id, p.access_hash)]))
            want = p.user_id
        elif isinstance(p, (types.InputPeerChannel, types.InputChannel)):
            found = (await self.ask(functions.channels.GetChannelsRequest([types.InputChannel(p.channel_id, p.access_hash)]))).chats
            want = p.channel_id
        else:
            want = getattr(p, "chat_id", p)
            found = (await self.ask(functions.messages.GetChatsRequest([want]))).chats
        for e in found:
            if getattr(e, "id", None) == want and not isinstance(e, (types.UserEmpty, types.ChatEmpty)):
                return e
        raise Refused("Telegram не нашёл чат или человека из запроса — спросить вас не о чем")

    async def place(self, p):
        return place_text(await self.entity(p))

    async def person(self, p):
        return entity_text(await self.entity(p))

    async def messages(self, ids, channel=None, peer_id=None):
        """Сообщения по id: все должны найтись и быть из одного чата, не служебного (и именно из peer_id, если он назван).
        → (сообщения по порядку id, чат, имена авторов по id)."""
        ids = sorted(set(ids))  # порядок в окне — не от клиента
        want = [types.InputMessageID(i) for i in ids]
        r = await self.ask(functions.channels.GetMessagesRequest(channel, want) if channel is not None
                           else functions.messages.GetMessagesRequest(want))
        by_id = {m.id: m for m in r.messages if isinstance(m, (types.Message, types.MessageService))}
        if any(i not in by_id for i in ids):
            raise Refused("не все сообщения из запроса найдены — ничего не меняю")
        found = [by_id[i] for i in ids]
        peers = {(type(m.peer_id).__name__, *vars(m.peer_id).values()) for m in found}
        if len(peers) != 1:
            raise Refused("сообщения из разных чатов — удаляйте их отдельными командами")
        peer = found[0].peer_id
        if getattr(peer, "user_id", None) == SERVICE_CHAT or any(map(self.service, found)):
            raise Refused("служебный чат Telegram (777000, коды входа) закрыт")
        pid = getattr(peer, "user_id", None) or getattr(peer, "chat_id", None) or getattr(peer, "channel_id", None)
        if peer_id is not None and pid != peer_id:
            raise Refused("сообщение не из того чата, который назван в запросе")
        side = r.users if isinstance(peer, types.PeerUser) else r.chats
        chat = next((e for e in side if getattr(e, "id", None) == pid), None)
        if chat is None:
            raise Refused("Telegram не назвал чат этих сообщений — спросить вас не о чем")
        return found, chat, {utils.get_peer_id(e): entity_text(e, 24) for e in [*r.users, *r.chats]}

    async def first_contact(self, p):
        """Писал ли владелец в этот чат: "" — да, иначе фраза для окна. Сомнение — «нет»: тогда спросим человека."""
        if not isinstance(p, types.InputPeerUser):  # в личном чате Telegram не отбирает по from_id
            r = await self.ask(functions.messages.SearchRequest(
                peer=p, q="", filter=types.InputMessagesFilterEmpty(), min_date=None, max_date=None, offset_id=0, add_offset=0, limit=1,
                max_id=0, min_id=0, hash=0, from_id=types.InputPeerSelf()))
            if any(isinstance(m, types.Message) and m.out for m in getattr(r, "messages", [])):
                return ""
        # Посты в канале и сообщения анонимного админа подписаны самим чатом: from_id их не находит, а пометка «исходящее» есть
        return await self.own_in_history(p)

    async def own_in_history(self, p):
        """Есть ли сообщение владельца среди последних OWN_PAGES страниц: "" — есть, иначе фраза для окна."""
        seen, last = 0, 0
        for _ in range(OWN_PAGES):
            r = await self.ask(functions.messages.GetHistoryRequest(
                peer=p, offset_id=last, offset_date=None, add_offset=0, limit=100, max_id=0, min_id=0, hash=0))
            found = getattr(r, "messages", [])
            if any(isinstance(m, types.Message) and m.out for m in found):
                return ""
            seen += len(found)
            if not found or isinstance(r, types.messages.Messages):  # Messages, а не MessagesSlice — это весь чат
                return "Вы здесь ещё не писали."
            last = min(m.id for m in found)
        return f"Среди последних {seen} сообщений ваших нет."


def author(m):
    return utils.get_peer_id(m.from_id or m.peer_id)


def said(m, names, limit=40, before=None):
    """Сообщение в окне: автор, дата, начало текста; обрезанное — с «…» и длиной. before — предыдущее в списке: имя того же автора не повторяем."""
    who = "вы" if m.out else names.get(author(m), "автор неизвестен")
    if before is not None and not m.out and not before.out and author(m) in names and author(m) == author(before):
        who = "тот же автор"
    text = getattr(m, "message", None) or ""
    shown = clean(text, limit)
    cut = f" ({len(text)} зн.)" if shown.endswith("…") else ""
    return f"{who}, {m.date.astimezone():%d.%m.%Y %H:%M}: " + (f"«{apart(shown)}»{cut}" if shown else "(без текста)")


def channel_of(peer):
    return types.InputChannel(peer.channel_id, peer.access_hash) if isinstance(peer, types.InputPeerChannel) else None


async def describe(name, r, facts, first="", account=""):
    """Что именно сделает запрос — фраза для окна. Начинается с глагола: macOS показывает «Приложение «tg-confirm» пытается <фраза>.»
    Сразу за действием — аккаунт (если их несколько), и лишь потом чужие слова: в «…» и обрезаны. first — почему спрашиваем о сообщении
    (Facts.first_contact)."""
    acc = f" (аккаунт {account})" if account else ""
    method = name.removesuffix("Request")
    if method in ("messages.SendMessage", "messages.EditMessage", "messages.SaveDraft"):
        what = {"messages.SendMessage": "отправить сообщение", "messages.EditMessage": f"изменить сообщение #{getattr(r, 'id', 0)}",
                "messages.SaveDraft": "сохранить черновик"}[method]
        text = whole(r.message)
        reply = f", ответ на #{r.reply_to.reply_to_msg_id}" if getattr(r, "reply_to", None) else ""
        chat = await facts.entity(r.peer)
        return fit(lambda n: f"{what}{acc}{reply}: {place_text(chat, n)}. {first} Текст: {text}", 60, NAME_MIN)
    if method == "messages.SendReaction":
        what, new = ("поставить реакцию", f". Реакция: {whole(r.reaction[0].emoticon, 16)}") if r.reaction else ("снять вашу реакцию", "")
        found, chat, names = await facts.messages([r.msg_id], channel_of(r.peer), peer_key(r.peer)[1])
        return f"{what}{acc}, чат {entity_text(chat)}. {first} Сообщение — {said(found[0], names)}{new}"
    if method.endswith(".DeleteMessages"):
        channel = getattr(r, "channel", None)
        found, chat, names = await facts.messages(r.id, channel)
        whom = "у всех" if channel is not None or r.revoke else "только у вас"
        what = f"удалить {whom} {len(found)} {messages_word(len(found))}{acc}, чат "
        pairs = list(zip([None, *found], found, strict=False))
        # Выдержки короче 15 знаков — укорачивается и название чата
        return fit(lambda limit: f"{what}{entity_text(chat, min(60, 4 * limit))}: "
                   + "; ".join(f"{n}) {said(m, names, limit, before)}" for n, (before, m) in enumerate(pairs, 1)), 40, SAID_MIN)
    if method == "messages.UpdatePinnedMessage":
        found, chat, names = await facts.messages([r.id], channel_of(r.peer), peer_key(r.peer)[1])
        whom = " только у вас" if r.pm_oneside else ""
        return f"{'открепить' if r.unpin else 'закрепить'}{whom} сообщение{acc}, чат {entity_text(chat)}: {said(found[0], names)}"
    if method in ("messages.EditChatTitle", "channels.EditTitle"):
        return f"сменить название{acc}: {await facts.place(getattr(r, 'channel', None) or r.chat_id)}. Новое название: {whole(r.title)}"
    if method == "messages.EditChatAbout":
        return f"сменить описание{acc}: {await facts.place(r.peer)}. " + (f"Новое описание: {whole(r.about)}" if r.about.strip() else "Описание станет пустым")
    if method == "messages.AddChatUser":
        return f"добавить участника{acc} {await facts.person(r.user_id)}: {await facts.place(r.chat_id)}. Увидит последних сообщений: {r.fwd_limit}"
    if method == "channels.InviteToChannel":
        people, chat = [await facts.entity(u) for u in r.users], await facts.entity(r.channel)
        return fit(lambda n: f"добавить участников{acc}, всего {len(people)}: {', '.join(entity_text(e, n) for e in people)} — {place_text(chat, n)}",
                   60, NAME_MIN)
    if method == "messages.DeleteChatUser":
        return f"удалить участника{acc} {await facts.person(r.user_id)}: {await facts.place(r.chat_id)}"
    if method == "channels.EditBanned":
        who, where = await facts.person(r.participant), await facts.place(r.channel)
        until = ban_until(r.banned_rights)
        if not r.banned_rights.view_messages:
            return f"снять запреты{acc} с {who}: {where}"
        if until is None:
            return f"удалить и заблокировать навсегда{acc} {who}: {where}"
        left = (until - datetime.now(UTC)).total_seconds()
        if not BAN_MIN <= left <= BAN_MAX:
            raise Refused(f"срок запрета — от {BAN_MIN} с до 366 суток")
        return f"удалить участника{acc} {who}: {where}. Вернуться сможет после {until.astimezone():%d.%m %H:%M}"
    if method == "channels.EditAdmin":
        rights = [text for key, text in ADMIN_RIGHTS.items() if getattr(r.admin_rights, key, False)]
        who, where = await facts.person(r.user_id), await facts.place(r.channel)
        return f"сделать админом{acc} {who}: {where}. Права: {', '.join(rights)}" if rights else f"снять с админов{acc} {who}: {where}"
    if method == "messages.CreateChat":
        people, title = [await facts.entity(u) for u in r.users], whole(r.title)
        return fit(lambda n: f"создать группу{acc} и добавить: {', '.join(entity_text(e, n) for e in people)}. Название: {title}", 60, NAME_MIN)
    if method == "channels.CreateChannel":
        about = f". Описание: {whole(r.about)}" if r.about.strip() else ""  # длина названия — чтобы оно не выдало свой конец за описание
        return f"создать {'канал' if r.broadcast else 'группу'}{acc}. Название ({len(r.title)} зн.): {whole(r.title)}{about}"
    if method == "channels.JoinChannel":
        return f"вступить{acc}: {await facts.place(r.channel)}"
    if method == "channels.LeaveChannel":
        return f"выйти{acc}: {await facts.place(r.channel)}"
    raise Refused(f"{name}: не знаю, как описать это действие человеку")


# --- Окно подтверждения -----------------------------------------------------------------------------------------------

YES, NO, TIMEOUT, UNAVAILABLE = "да", "нет", "нет ответа", "недоступно"
UNASKED = "не спрошен"  # polkit разрешает без вопроса: человек ничего не видел


async def run_window(argv, text=None, seconds=CONFIRM_TIME + 5):
    """Программа окна: код выхода; None — не запустилась; TIMEOUT — не ответила вовремя (окно закрывается вместе с ней)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL if text is None else asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin"}, cwd="/")
    except OSError:
        return None
    try:
        await asyncio.wait_for(proc.communicate(None if text is None else text.encode()), seconds)
        return proc.returncode
    except TimeoutError:
        return TIMEOUT
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()


def confirm_mac(program):
    """Окно macOS (Touch ID или пароль входа): keyguard/tg-confirm.m. Текст — через stdin: аргументы видны всем в ps."""
    async def confirm(text, client):
        code = await run_window([program], text)
        return {0: YES, 1: NO, TIMEOUT: TIMEOUT}.get(code, UNAVAILABLE)
    return confirm


class Window:
    """Одно окно на весь процесс, сколько бы аккаунтов в нём ни было. confirm(текст, клиент) → YES, NO, TIMEOUT, UNAVAILABLE или UNASKED.
    record — счёт отказов между перезапусками (Record): иначе остановка процесса снимала бы паузу. Запись пропала или испорчена — пауза."""

    def __init__(self, confirm, record):
        self.confirm, self.record = confirm, record
        self.open = False
        saved = record.load()
        try:
            self.denied, self.closed_until = saved["denied"], saved["closed_until"]
            good = (type(self.denied) is int and 0 <= self.denied < DENIALS and type(self.closed_until) in (int, float)
                    and 0 <= self.closed_until <= time.time() + CONFIRM_TIME + DENIAL_PAUSE)
        except (TypeError, KeyError):
            good = False
        if not good:
            self.denied, self.closed_until = 0, 0.0 if saved is None else time.time() + DENIAL_PAUSE
            with contextlib.suppress(OSError):  # не записалось — окна не будет и так: _set
                record.save({"denied": self.denied, "closed_until": self.closed_until})

    def _set(self, denied, closed_until):
        """Сначала на диск: не записалось — окна не будет."""
        try:
            self.record.save({"denied": denied, "closed_until": closed_until})
        except OSError as e:
            raise Refused(f"счёт отказов не записан ({e.strerror}): окно не показываю") from None
        self.denied, self.closed_until = denied, closed_until

    def check(self):
        now = time.time()
        self.closed_until = min(self.closed_until, now + DENIAL_PAUSE)  # часы перевели назад: пауза не дольше обычной
        left = self.closed_until - now
        if left > 0:
            raise Refused(f"{DENIALS} отказа подряд: окон с вопросами не будет ещё {round(left / 60) or 1} мин — спросите человека словами")
        if self.open:
            raise Refused("уже открыто другое окно подтверждения: дождитесь ответа человека")

    async def ask(self, prepare, client):
        """Показать окно; prepare() готовит текст. Всё, кроме YES, — Refused."""
        self.check()
        self.open = True
        try:
            text = await prepare()
            if units(text) > WINDOW_MAX:
                raise Refused("действие не помещается в окно подтверждения целиком: разделите его или сократите текст")
            before = self.denied, self.closed_until
            # Отказ записан до ответа: остановить процесс с открытым окном — тоже «нет»
            full = self.denied + 1 >= DENIALS
            self._set(0 if full else self.denied + 1, time.time() + CONFIRM_TIME + DENIAL_PAUSE if full else 0.0)
            answer = await self.confirm(text, client)
            if answer in (YES, UNAVAILABLE, UNASKED):
                self._set(*((0, 0.0) if answer == YES else before))
            elif full:
                self._set(0, time.time() + DENIAL_PAUSE)
        finally:
            self.open = False
        if answer == YES:
            return
        if answer == UNAVAILABLE:
            raise Refused("спросить человека не удалось (нет окна подтверждения: экран заблокирован, вход по SSH или нет polkit) — не выполняю")
        if answer == UNASKED:
            raise Refused("правило polkit на этом компьютере разрешает действие без вопроса, и человека никто не спросил — не выполняю. "
                          "Уберите из правил polkit разрешение для tg-read")
        raise Refused("человек не подтвердил действие" + (" (окно закрылось без ответа)" if answer == TIMEOUT else "")
                      + " — не повторяйте, спросите его словами")


class Gate:
    """Пишущие запросы одного аккаунта: лимит отправок и подтверждения. ask — читающий запрос процесса; record — счётчики между
    перезапусками (Record): иначе лимит сбрасывался бы командой stop. Запись пропала или испорчена — лимит исчерпан на сутки."""

    def __init__(self, window, ask, record, service, account=""):
        self.window, self.facts, self.record = window, Facts(ask, service), record
        self.account = account  # имя для окна; пустое, когда аккаунт один
        self.known = set()  # чаты, где у владельца уже есть своё сообщение
        saved = record.load()
        try:
            self.sent, self.flood_day, self.lost = saved["sent"], saved["peer_flood"], saved.get("lost", False)
            good = (isinstance(self.sent, list) and len(self.sent) <= SEND_DAILY and all(type(t) in (int, float) and math.isfinite(t) for t in self.sent)
                    and isinstance(self.flood_day, str))
        except (TypeError, KeyError):
            good = False
        if not good:
            self.lost = saved is not None
            self.sent, self.flood_day = [time.time()] * SEND_DAILY if self.lost else [], ""
            with contextlib.suppress(OSError):  # не записалось — отправок не будет и так: _take
                self._store(self.sent)

    @staticmethod
    def today(now):
        return datetime.fromtimestamp(now).strftime("%Y-%m-%d")

    def _limits(self, now):
        if self.flood_day == self.today(now):
            raise Refused("Telegram счёл отправки рассылкой (PEER_FLOOD): до завтра ничего не отправляю")
        self.sent = [t for t in self.sent if 0 <= now + SEND_QUEUE - t < 86400]
        self.lost = self.lost and bool(self.sent)
        if self.lost and len(self.sent) >= SEND_DAILY:
            raise Refused("счёт отправок пропал или испорчен: сутки ничего не отправляю; раньше — если человек сам заново запишет режим (tg-readd access)")
        if len(self.sent) >= SEND_DAILY:
            raise Refused(f"отправок — не больше {SEND_DAILY} в сутки на аккаунт")
        if sum(now - t < 3600 for t in self.sent) >= SEND_HOURLY:
            raise Refused(f"отправок — не больше {SEND_HOURLY} в час на аккаунт")

    def _take(self, now):
        """Списать отправку до неё самой; вернуть, сколько подождать своей очереди."""
        self._limits(now)
        at = max(now, self.sent[-1] + SEND_PAUSE) if self.sent else now
        if at - now > SEND_QUEUE:
            raise Refused(f"отправок — не чаще раза в {SEND_PAUSE} с: слишком много сразу")
        sent = [*self.sent, at]
        try:
            self._store(sent)
        except OSError as e:
            raise Refused(f"счёт отправок не записан ({e.strerror}): не отправляю") from None
        self.sent = sent
        return at - now

    def _store(self, sent):
        self.record.save({"sent": sent, "peer_flood": self.flood_day, "lost": self.lost})

    async def permit(self, name, r, client):
        """Можно ли отправить этот запрос сейчас; ждёт человека, если нужно его «да». Бросает Refused."""
        if name in LIMITED:
            self._limits(time.time())
        ask, first = name in MANAGE, ""
        if name in FIRST_CONTACT and not isinstance(r.peer, types.InputPeerSelf):
            key = peer_key(r.peer)
            if key not in self.known:
                first = await self.facts.first_contact(r.peer)
                if first:
                    ask = True
                else:
                    self.known.add(key)
        if ask:
            await self.window.ask(lambda: self._question(name, r, first), client)
        if name in LIMITED:
            await asyncio.sleep(self._take(time.time()))

    async def _question(self, name, r, first):
        text = await describe(name, r, self.facts, first, self.account)
        shown = squeeze(plain(text))
        if any(squeeze(x) not in shown for x in written(r)):
            raise Refused("текст в окне не совпадает с тем, что уйдёт в Telegram: не выполняю")
        return text

    def peer_flood(self):
        """Ответ PEER_FLOOD уже пришёл. Не записалось — прежняя запись, где отправлять ещё можно, удаляется: перезапуск не снимет запрет."""
        self.flood_day = self.today(time.time())
        try:
            self._store(self.sent)
        except OSError:
            self.record.drop()
