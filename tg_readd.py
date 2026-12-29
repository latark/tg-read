#!/usr/bin/env -S uv run --quiet --locked --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["telethon==1.46.0"]
# ///
"""Процесс tg-read: единственное место, где живёт ключ сессии Telegram. По умолчанию — только чтение.

Устройство (подробно — README, «Безопасность»):

  - ключ в Связке читает только хранитель tg-keyguard (маленькая программа, ad-hoc подпись с hardened runtime): он один в ACL и
    в partition list записи, поэтому читает без окна; для любой другой программы чтение даёт окно macOS с запросом пароля
    Связки — такое окно «Отказать», в нормальной работе его не бывает;
  - хранитель запускается только launchd (LaunchAgent local.tg-read.daemon), читает ключ, передаёт его этому процессу по каналу
    и дескриптором — сокет клиентов, открытый launchd (Unix-сокет, права 600, папка 700);
  - клиент tg_read.py ключа не видит: он присылает запросы Telegram в сериализованном виде (TL), процесс проверяет их жёстко и
    без каких-либо флагов клиента, отправляет и возвращает ответ.

Команды (установленная копия: /usr/local/opt/tg-readd/bin/tg-readd …; код и Python принадлежат root):

  tg-readd status                     что с процессом: работает ли, сколько запросов, что отклонено; если нет — почему
  tg-readd activate                   для вашего пользователя: каталоги состояния и загрузка агента (после установки)
  tg-readd kickstart                  поднять процесс через агент (окон нет; может и Claude)
  tg-readd stop                       остановить (агент после чистой остановки не перезапускает до входа или kickstart)
  tg-readd reset                      сбросить «отказался перезапускаться» после серии сбоев
  tg-readd login [--account ИМЯ]      вход (в своём терминале): телефон и код; api_id и api_hash — только в первый раз.
                                      --account — ещё один аккаунт; после отзыва сессии login заменяет её сам
  tg-readd logout [--account ИМЯ | --all]   завершить сессию в Telegram и удалить её ключ (--all — и запись целиком)
  tg-readd access [read|write|full]   режим: показать или сменить (файл root, спросит sudo); правила режимов — tg_access.py
  tg-readd apply-access               перезапустить процесс, если в файле root уже другой режим (зовёт приложение TG-Read)
  tg-readd lock-key                   пересоздать запись так, чтобы без окна её читал только хранитель
  serve --guarded --key-fd N --listen-fd M   запускает хранитель; вручную не используется

Проверки процесса:

  - режим read (по умолчанию) — только чтение: методы из ALLOWED и наборов для флагов клиента (WIRE), обёртки — только InvokeWithoutUpdates и
    InvokeWithTakeout, внутри которых проверяется тоже каждый слой;
  - режимы write и full: ещё методы из tg_access.WRITE и MANAGE, поля — по закрытому списку; необратимое и первое сообщение в чат —
    после «да» человека в окне, которое показывает сам процесс; не повторяются никогда;
  - никогда allow_paid_stars (оплата звёздами), CDN, загрузка файлов на сервер, auth.ExportAuthorization/ImportAuthorization
    (перенос входа на другой DC процесс делает сам, токены наружу не отдаёт);
  - служебный чат 777000 (коды входа): запрос к нему отклоняется, ответ, который сам на него указывает (@ник или номер
    разрешился в 777000), — тоже, а его сообщения, ответы на него, пересылки, обновления и
    диалог вырезаются из любого ответа;
  - поиск по номеру (contacts.resolvePhone) — не чаще раза в PHONE_PAUSE с и не больше PHONE_DAILY в сутки на аккаунт;
  - ни ключ, ни auth_key, ни api_hash ни одним ответом не отдаются.

Автозапуск: сбой — перезапуск launchd (ThrottleInterval 30 с), не больше MAX_CRASHES за CRASH_WINDOW, потом процесс выходит с
0 и не поднимается до tg-readd reset; нет сети — процесс ждёт её с ключом в памяти. Окон при перезапусках нет.

Журнал: ~/Library/Logs/tg-read/tg-readd.log (только имена методов и исходы, без содержимого).
Сокет, блокировка, pid, state: ~/Library/Application Support/tg-read/ (папка 700).
"""

import argparse
import asyncio
import base64
import contextlib
import contextvars
import fcntl
import getpass
import hashlib
import ipaddress
import json
import logging
import logging.handlers
import os
import pwd
import random
import re
import select
import signal
import socket
import struct
import subprocess
import sys
import termios
import time
from datetime import UTC, datetime

from telethon import TelegramClient, __version__, errors, utils
from telethon.errors import AuthKeyNotFound, InvalidBufferError, InvalidChecksumError, RPCError
from telethon.extensions import BinaryReader
from telethon.network import MTProtoSender
from telethon.sessions import StringSession
from telethon.tl import functions, types
from telethon.tl.alltlobjects import LAYER
from telethon.tl.tlobject import TLObject, TLRequest

sys.path.append(os.path.dirname(os.path.realpath(__file__)))  # хранитель запускает с -I: папки скрипта в путях нет. В конец — модуль
try:                                                          # рядом не заслонит библиотеку
    import tg_access
    from tg_access import Refused
except ImportError:  # обновление с версии без режимов ставит прежний установщик, а он о tg_access.py не знает: работаем только на чтение
    tg_access = None

    class Refused(RuntimeError):
        """Запрос отклонён проверкой процесса (до отправки в Telegram)."""

SERVICE = "tg-read"
SYSTEM = "macOS"  # имя системы у сессии в Telegram → Устройства; на Linux его, пути и работу с ключом меняет tg_readd_linux.py
KEY_SAVED = f"в Связке ключей (служба {SERVICE}), под замком: чтение ключа спрашивает macOS"
SPARE = SERVICE + "-new"  # запасная запись kc_replace и lock-key: живёт только на время замены
ACCOUNT = pwd.getpwuid(os.getuid()).pw_name   # как в хранителе (getpwuid), а не из окружения: USER можно переопределить в профиле оболочки
if not re.fullmatch(r"[A-Za-z0-9._-]+", ACCOUNT):  # попадает в команду security -i
    raise SystemExit("USER содержит неожиданные символы — tg-read не запускается")
TELEGRAM_SERVICE_CHAT = 777000  # служебные уведомления Telegram, в том числе коды входа
INSTALL_ROOT = "/usr/local/opt/tg-readd"  # всё исполняемое — здесь, принадлежит root (install/install.py)
KEYGUARD = INSTALL_ROOT + "/libexec/tg-keyguard"  # хранитель ключа: единственный в ACL записи, читает без окна
CONFIRM = INSTALL_ROOT + "/libexec/tg-confirm"  # окно «подтвердите действие» (Touch ID или пароль), ключа не видит
ACCESS_FILE = INSTALL_ROOT + "/etc/access"  # режим: read, write или full (tg_access.py); меняет человек — tg-readd access
HOME_DIR = os.path.expanduser("~")
CACHE_DIR = os.path.join(HOME_DIR, "Library", "Caches", "tg-read")  # кэш клиента tg_read.py (сброс при входе/выходе)
RUN_DIR = os.environ.get("TG_READ_RUN_DIR") or os.path.join(HOME_DIR, "Library", "Application Support", "tg-read")
LOG_DIR = os.environ.get("TG_READ_LOG_DIR") or os.path.join(HOME_DIR, "Library", "Logs", "tg-read")
SOCK_NAME, LOCK_NAME, PID_NAME, LOG_NAME = "tg-readd.sock", "tg-readd.lock", "tg-readd.pid", "tg-readd.log"
PROTO = 1
MIN_INTERVAL = 0.2  # не чаще запроса в 0,2 с (FAQ Telethon: «не вызывать много запросов очень быстро»)
CALL_TIMEOUT = 120  # один запрос к Telegram, с
MAX_REQUEST = 8 * 1024 * 1024  # строка запроса от клиента
IDLE_HOURS = 0  # самоостановка по бездействию: 0 — выключена (включается --idle-hours N)
MAX_CRASHES = 5  # сбоев подряд за CRASH_WINDOW, после которых процесс сам выходит с 0 (launchd не перезапускает)
CRASH_WINDOW = 6 * 3600
LABEL = "local.tg-read.daemon"  # LaunchAgent (/Library/LaunchAgents, ставит root)
STATE_NAME = "state.json"
PYTHON_MAX_AGE_DAYS = 180  # status напоминает об обновлении Python старше этого срока
KICK_WAIT = 30  # kickstart ждёт запуска, с (окон нет: хранитель читает ключ без них)
# Подключение к Telegram. Повторы делает только этот файл (reconnect_pause), у Telethon они выключены: его собственные идут
# почти без пауз, и Telegram отвечает транспортной ошибкой 429 «слишком много подключений с одного IP» (mtproto-transports)
RECONNECT_BASE = 5  # первая пауза, с (дальше удваивается)
RECONNECT_FLOOD = 15  # …после ошибки 429
RECONNECT_MAX = 300  # потолок паузы между попытками подключиться к Telegram, с
CONNECT_TIMEOUT = 40  # одно подключение вместе с проверкой сессии (GetState), с
VERSION = "1.3.0"  # выпуск tg-read, виден в Telegram («Устройства»); та же — в app/mac/Resources/Info.plist и у клиента (тест)
CONNECT_GAP = 1.0  # между подключениями разных аккаунтов: адрес у них один, а лимит Telegram — на адрес, с
CLOSE_TIMEOUT = 15  # закрыть прежнее соединение, с
STABLE_AFTER = 60  # связь продержалась столько — счёт неудач с начала (первая попытка сразу), с
LINK_CHECK = 5  # link_watch: как часто смотреть, есть ли соединение (без запросов к Telegram), с
READY_WAIT = 20  # запрос, пришедший пока процесс подключается к Telegram, ждёт подключения не дольше, с
KICK_OFFLINE = 60  # kickstart перезапускает процесс, если связи нет дольше этого, с
# contacts.resolvePhone (profile +номер): не чаще раза в PHONE_PAUSE с и не больше PHONE_DAILY за местные сутки на аккаунт — и здесь,
# а не только в клиенте: иначе любой процесс пользователя через сокет перебирал бы номера, и Telegram ограничил бы аккаунт.
# Счёт — в state.json: перезапуск его не сбрасывает (на Mac этот файл может переписать сам пользователь — там это помеха, а не граница)
PHONE_PAUSE, PHONE_DAILY = 10, 20
UNKNOWN_WRITE = "неизвестно, выполнено ли действие: связь оборвалась, повторять нельзя — проверьте в Telegram"
QUICK_FAIL = 15  # обрыв быстрее этого — сбой связи, а не долгий запрос: первое чтение после подключения повторяется, с
# Сессия не принята Telegram (отозвана, истекла, аккаунт удалён, ключ продублирован): перезапуск не лечит, только logout и login.
# AuthKeyNotFound — у Telethon не ошибка RPC: сервер не знает ключа (транспортный код -404), Telethon отключается насовсем.
AUTH_ERRORS = (errors.UnauthorizedError, errors.AuthKeyDuplicatedError)
# Обрыв связи. InvalidBufferError — транспортная ошибка MTProto (429, 444…): это BufferError, а не ConnectionError
LINK_ERRORS = (ConnectionError, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, InvalidBufferError, InvalidChecksumError)
TRANSPORT_FLOOD, KEY_UNKNOWN = 429, 404


def auth_hint(name=None):
    """Что делать, когда Telegram не принимает сессию: login сам заменяет отозванную сессию (logout не нужен)."""
    return "нужен вход заново в терминале пользователя: tg-readd login" + (f" --account {name}" if name else "")


AUTH_LOST_HINT = auth_hint()

# --- Что разрешено ------------------------------------------------------------------------------------------------
# Имена — «модуль.Класс» из telethon.tl.functions. Те же списки в tg_read.py (клиентская проверка по флагам);
# тест сверяет, что объединение клиентских наборов равно WIRE.
ALLOWED = {
    "help.GetConfigRequest", "help.GetNearestDcRequest",
    "updates.GetStateRequest", "updates.GetDifferenceRequest", "updates.GetChannelDifferenceRequest",
    "users.GetUsersRequest", "users.GetFullUserRequest",
    "messages.GetDialogsRequest", "messages.GetPeerDialogsRequest", "messages.GetPinnedDialogsRequest",
    "messages.GetHistoryRequest", "messages.SearchRequest", "messages.SearchGlobalRequest",
    "messages.GetMessagesRequest", "messages.GetChatsRequest", "messages.GetFullChatRequest",
    "messages.GetRepliesRequest", "messages.GetDiscussionMessageRequest", "messages.GetForumTopicsRequest",
    "messages.GetDialogFiltersRequest", "messages.GetRichMessageRequest",
    "channels.GetChannelsRequest", "channels.GetMessagesRequest", "channels.GetFullChannelRequest",
    "contacts.ResolveUsernameRequest",
}
TRANSCRIBE = {"messages.TranscribeAudioRequest"}  # расшифровка голосового (Premium)
TAKEOUT_WRAPPER = "functions.InvokeWithTakeoutRequest"
TAKEOUT = {"account.InitTakeoutSessionRequest", "account.FinishTakeoutSessionRequest", TAKEOUT_WRAPPER}
DOWNLOAD = {"upload.GetFileRequest"}  # ExportAuthorization клиенту не нужен: другой DC процесс берёт сам
FIND = {"contacts.SearchRequest"}
POSTS = {"channels.SearchPostsRequest", "channels.CheckSearchPostsFloodRequest"}
# Команда profile: список аватаров человека и «общие группы» из его профиля — то, что видно, когда открываешь профиль;
# ничего не меняют, собеседник их не видит
PROFILE = {"photos.GetUserPhotosRequest", "messages.GetCommonChatsRequest"}
# profile +номер: человек по номеру (как ссылка t.me/+номер); в контакты не добавляет. Правка контактов (importContacts,
# addContact, deleteContacts) — никогда
PHONE = {"contacts.ResolvePhoneRequest"}
# profile --stories: закреплённые истории профиля — сетка, которую видно на странице профиля, без открытия историй.
# Просмотр не отмечается: его отмечают stories.readStories / incrementStoryViews, а они, как и остальные stories.*
# (getAllStories, getStoriesViews, sendReaction, activateStealthMode…), — никогда (тест)
STORIES = {"stories.GetPinnedStoriesRequest", "stories.GetStoriesByIDRequest"}
# profile --gifts: подарки, выставленные в профиле, — список; принять, продать, передать, скрыть — другие методы, их нет
GIFTS = {"payments.GetSavedStarGiftsRequest"}
# profile ЧАТ --members/--admins: список участников, как в окне «Участники»; никого не добавляет и не удаляет
MEMBERS = {"channels.GetParticipantsRequest"}
# profile t.me/+ХЕШ: превью ссылки-приглашения (название, число участников) — то, что показывает приложение до
# «Вступить»; вступление (importChatInvite) — никогда
INVITE = {"messages.CheckChatInviteRequest"}
# profile КАНАЛ --similar: «похожие каналы» со страницы канала; подписки не меняет
SIMILAR = {"channels.GetChannelRecommendationsRequest"}
# who ЧАТ --msg ID: кто поставил реакции, как голосовали в открытом опросе, кто прочитал ваше сообщение — списки, которые
# приложение показывает по долгому нажатию; ничего не отмечает (голос — messages.sendVote — никогда)
WHO = {"messages.GetMessageReactionsListRequest", "messages.GetPollVotesRequest",
       "messages.GetMessageReadParticipantsRequest", "messages.GetOutboxReadDateRequest"}
# Проверка фактов под постом (need_check): текст проверки, который приложение подгружает само; ничего не отмечает
FACTCHECK = {"messages.GetFactCheckRequest"}
# Свои эмодзи в реакциях: документы эмодзи по id (какой это эмодзи); о чате и сообщении запрос не говорит, ничего не меняет
EMOJI = {"messages.GetCustomEmojiDocumentsRequest"}
# --look: набор стикеров по ссылке из стикера — его название; добавить набор себе (installStickerSet) — никогда
STICKERS = {"messages.GetStickerSetRequest"}
# saved: разделы Избранного (сообщения, пересланные из разных чатов) и история раздела — чтение своего Избранного
SAVED = {"messages.GetSavedDialogsRequest", "messages.GetSavedHistoryRequest"}
# mentions: непрочитанные упоминания вас и новые реакции на ваши сообщения. Только читают; «просмотрено» ставят
# readMentions и readReactions — никогда
MENTIONS = {"messages.GetUnreadMentionsRequest", "messages.GetUnreadReactionsRequest"}
# --- Чтение, добавленное 28.12.2026 по просьбе владельца. Страница каждого метода — core.telegram.org/method/<имя>; поля — READ_FIELDS
# scheduled: ваши отложенные сообщения в чате — список; отправить, перенести, удалить — другие методы, их нет
SCHEDULED = {"messages.GetScheduledHistoryRequest"}
# contacts, blocked: списки контактов и заблокированных; добавить, удалить, заблокировать — другие методы, их нет
CONTACTS = {"contacts.GetContactsRequest"}
BLOCKED = {"contacts.GetBlockedRequest"}
# admin-log: журнал «Недавние действия»; читать его может только админ, сам просмотр в журнал не попадает
ADMIN_LOG = {"channels.GetAdminLogRequest"}
# stats: числа и графики со страницы «Статистика» (loadAsyncGraph — график, который Telegram отдаёт отдельно) и открытые
# репосты поста. Запрос идёт на DC из channelFull.stats_dc — кроме скачивания, только эти запросы ходят на чужой DC
STATS = {"stats.GetBroadcastStatsRequest", "stats.GetMegagroupStatsRequest", "stats.GetMessageStatsRequest",
         "stats.GetMessagePublicForwardsRequest", "stats.LoadAsyncGraphRequest"}
# privacy: текущие настройки приватности; меняет их account.setPrivacy — никогда
PRIVACY = {"account.GetPrivacyRequest"}
# folder-link: превью папки по ссылке t.me/addlist/… до «Добавить»; вступление (joinChatlistInvite) — никогда
CHATLIST = {"chatlists.CheckChatlistInviteRequest"}
# quick-replies: ваши быстрые ответы Telegram Business; отправка (sendQuickReplyMessages) и правка — никогда
QUICK = {"messages.GetQuickRepliesRequest", "messages.GetQuickReplyMessagesRequest"}
# stickers: установленные у вас наборы; состав набора — getStickerSet (STICKERS), установка — никогда
MY_STICKERS = {"messages.GetAllStickersRequest"}
# stories: активные истории человека или канала. Получение просмотра не отмечает: по core.telegram.org/api/stories счётчик и список
# зрителей меняет только stories.incrementStoryViews, а «прочитано» — stories.readStories; обоих нет и не будет (тест)
PEER_STORIES = {"stories.GetPeerStoriesRequest"}
# profile: от чьего имени можно писать в чат (список под полем ввода); выбор (saveDefaultSendAs) — никогда
SEND_AS = {"channels.GetSendAsRequest"}
WIRE = (ALLOWED | TRANSCRIBE | TAKEOUT | DOWNLOAD | FIND | POSTS | PROFILE | PHONE | STORIES | GIFTS | MEMBERS | INVITE
        | SIMILAR | WHO | FACTCHECK | EMOJI | STICKERS | SAVED | MENTIONS
        | SCHEDULED | CONTACTS | BLOCKED | ADMIN_LOG | STATS | PRIVACY | CHATLIST | QUICK | MY_STICKERS | PEER_STORIES | SEND_AS)
WRAPPERS = {TAKEOUT_WRAPPER, "functions.InvokeWithoutUpdatesRequest"}
# Для входа и выхода (команды login/logout этого файла; к сокету не относятся)
LOGIN = {
    "auth.SendCodeRequest", "auth.ResendCodeRequest", "auth.SignInRequest",
    "account.GetPasswordRequest", "auth.CheckPasswordRequest",
    # login --qr: токен для QR-кода и его перенос на другой DC. Принимает токен (auth.AcceptLoginToken) — приложение на
    # телефоне, где аккаунт уже открыт; tg-read его не шлёт никогда: он впустил бы чужое устройство в ваш аккаунт.
    "auth.ExportLoginTokenRequest", "auth.ImportLoginTokenRequest",
}
LOGOUT = {"auth.LogOutRequest"}
# Что можно скачать через upload.GetFile: вложения, фото и фото профилей. Архив экспорта (InputTakeoutFileLocation), файлы паспорта
# и секретных чатов и всё, что появится в новых слоях, — нет
FILE_LOCATIONS = (types.InputDocumentFileLocation, types.InputPhotoFileLocation, types.InputPeerPhotoFileLocation)
USER_REFS = (types.InputPeerUser, types.InputUser, types.InputPeerUserFromMessage, types.InputUserFromMessage)
SEARCH_PEERS = (types.InputPeerSelf, types.InputPeerUser, types.InputPeerChat, types.InputPeerChannel,
                types.InputPeerUserFromMessage, types.InputPeerChannelFromMessage)


def _number(top):
    return lambda v: isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= top


def _word(pattern):
    return lambda v: isinstance(v, str) and re.fullmatch(pattern, v) is not None


def _is(*kinds):
    return lambda v: isinstance(v, kinds)


# Поля читающих запросов, закрытым списком: названное обязано пройти проверку, любое другое (и новое в следующих слоях) — быть
# пустым. hash — только 0: иначе «не изменилось» отвечало бы на догадку о том, что из ответа вырезано
_ID, _PAGE, _NO_HASH = _number(2**31 - 1), (lambda v: _number(100)(v) and v > 0), _number(0)
_CHANNEL = _is(types.InputChannel, types.InputChannelFromMessage)
READ_FIELDS = {
    "messages.GetScheduledHistoryRequest": {"peer": _is(*SEARCH_PEERS), "hash": _NO_HASH},
    "contacts.GetContactsRequest": {"hash": _NO_HASH},
    "contacts.GetBlockedRequest": {"offset": _ID, "limit": _PAGE},
    "channels.GetAdminLogRequest": {  # q — только пустой: поиск по журналу выдавал бы, есть ли в вырезанном догадка
        "channel": _CHANNEL, "q": _word(""), "max_id": _number(2**63 - 1), "min_id": _NO_HASH, "limit": _PAGE,
        "events_filter": lambda v: v is None or isinstance(v, types.ChannelAdminLogEventsFilter)},
    "stats.GetBroadcastStatsRequest": {"channel": _CHANNEL},
    "stats.GetMegagroupStatsRequest": {"channel": _CHANNEL},
    "stats.GetMessageStatsRequest": {"channel": _CHANNEL, "msg_id": _ID},
    "stats.GetMessagePublicForwardsRequest": {"channel": _CHANNEL, "msg_id": _ID, "offset": _word(r"[\x20-\x7e]{0,512}"), "limit": _PAGE},
    "stats.LoadAsyncGraphRequest": {"token": _word(r"[\x20-\x7e]{1,1024}")},
    "account.GetPrivacyRequest": {"key": lambda v: isinstance(v, TLObject) and type(v).__name__.startswith("InputPrivacyKey")},
    "chatlists.CheckChatlistInviteRequest": {"slug": _word(r"[A-Za-z0-9_-]{1,64}")},
    "messages.GetQuickRepliesRequest": {"hash": _NO_HASH},
    "messages.GetQuickReplyMessagesRequest": {"shortcut_id": _ID, "hash": _NO_HASH},
    "messages.GetAllStickersRequest": {"hash": _NO_HASH},
    "stories.GetPeerStoriesRequest": {"peer": _is(*SEARCH_PEERS)},
    "channels.GetSendAsRequest": {"peer": _is(*SEARCH_PEERS)},
}
# Журнал звонков — единственный поиск без чата (InputPeerEmpty): только этот фильтр, без текста и отборов. Звонков в 777000 нет
CALL_FIELDS = {  # дата «не задана» по сокету приходит эпохой: пустую дату TL передаёт нулём
    "min_date": lambda v: not v or v.timestamp() == 0, "max_date": lambda v: not v or v.timestamp() == 0,
    "peer": _is(types.InputPeerEmpty), "q": _word(""), "filter": _is(types.InputMessagesFilterPhoneCalls), "offset_id": _ID,
    "add_offset": _NO_HASH, "limit": _PAGE, "max_id": _NO_HASH, "min_id": _NO_HASH, "hash": _NO_HASH}
SEARCH_PAGE, SEARCH_TRIES = 100, 5  # clean_search: сколько просить у Telegram и сколько страниц смотреть, если всё вырезано


class AuthLost(RuntimeError):
    """Telegram не принял сессию при переподключении (Daemon.auth_lost заполнен)."""


def request_name(r):
    return f"{type(r).__module__.rsplit('.', 1)[-1]}.{type(r).__name__}"


def unwrap(r):
    while r is not None and request_name(r) in WRAPPERS:
        r = r.query
    return r


def refs_service_chat(o, depth=0):
    """Есть ли в запросе ссылка на служебный чат 777000 (как пользователя, через сообщение или в списке)."""
    if depth > 12:
        raise Refused("слишком глубокая вложенность запроса")
    if isinstance(o, (list, tuple)):
        return any(refs_service_chat(x, depth + 1) for x in o)
    if isinstance(o, TLObject):
        if isinstance(o, USER_REFS) and getattr(o, "user_id", None) == TELEGRAM_SERVICE_CHAT:
            return True
        return any(refs_service_chat(v, depth + 1) for k, v in vars(o).items() if not k.startswith("_"))
    return False


def check_write(r, inner):
    """Пишущий запрос (режимы write и full): сам по себе, не внутри экспорта, и только с полями из закрытого списка."""
    if any(request_name(layer) == TAKEOUT_WRAPPER for layer in _layers(r)):
        raise Refused(f"{request_name(inner)} внутри экспорта (InvokeWithTakeout): запись так не отправляется")
    tg_access.check_fields(request_name(inner), inner)


def check_read(name, r, rules):
    """Поля читающего запроса — закрытым списком. Имя поля в отказе есть, значения нет: отказ попадает в журнал."""
    for key, value in vars(r).items():
        if key.startswith("_"):
            continue
        ok = rules[key](value) if key in rules else value is None or value is False
        if not ok:
            raise Refused(f"{name}: поле {key} tg-read с таким значением не отправляет")


def is_call_log(r):
    return isinstance(r, functions.messages.SearchRequest) and isinstance(r.filter, types.InputMessagesFilterPhoneCalls) and isinstance(
        r.peer, types.InputPeerEmpty)


def check_wire(r, allowed=WIRE):
    """Закрыто по умолчанию: всё, что не опознано как разрешённый запрос, не уходит. Бросает Refused."""
    layers, cur = 0, r
    while True:
        if not isinstance(cur, TLRequest):
            raise Refused(f"{type(cur).__name__} не запрос Telegram")
        if request_name(cur) in WRAPPERS:  # обёртка сама ничего не разрешает — проверяется то, что внутри
            layers += 1
            if layers > 3:
                raise Refused("слишком много обёрток")
            cur = cur.query
            continue
        if request_name(cur) not in allowed:
            raise Refused(f"запрос {request_name(cur)} не входит в белый список tg-read")
        break
    if getattr(cur, "cdn_supported", False):
        raise Refused(f"{request_name(cur)} через CDN Telegram: tg-read его не включает")
    if request_name(cur) in DOWNLOAD and not isinstance(cur.location, FILE_LOCATIONS):
        raise Refused(f"{type(cur.location).__name__}: tg-read скачивает только вложения и фото")
    if is_call_log(cur):
        check_read(request_name(cur), cur, CALL_FIELDS)
    elif isinstance(cur, functions.messages.SearchRequest) and not isinstance(cur.peer, SEARCH_PEERS):
        raise Refused("поиск без чата: общий поиск — messages.searchGlobal")  # InputPeerEmpty искал бы и в 777000
    for layer in _layers(r):
        if getattr(layer, "allow_paid_stars", None):
            raise Refused(f"{request_name(layer)} с оплатой звёздами: tg-read звёзды не тратит")
    if refs_service_chat(r):
        raise Refused("служебный чат Telegram (777000, коды входа) не читается")
    if request_name(cur) in READ_FIELDS:
        check_read(request_name(cur), cur, READ_FIELDS[request_name(cur)])
    return cur


def _layers(r):
    while r is not None:
        yield r
        r = r.query if request_name(r) in WRAPPERS else None


# --- Вырезание служебного чата из ответов ---------------------------------------------------------------------------


def is_service_peer(p):
    p = getattr(p, "peer", p) if type(p).__name__ == "NotifyPeer" else p  # UpdateNotifySettings: NotifyPeer(peer=…)
    return isinstance(p, (types.PeerUser, *USER_REFS)) and p.user_id == TELEGRAM_SERVICE_CHAT


def is_service_item(x):
    """Сообщение, диалог или обновление служебного чата."""
    if isinstance(x, (types.Message, types.MessageService)):
        if is_service_peer(x.peer_id) or is_service_peer(getattr(x, "from_id", None)):
            return True
        if is_service_peer(getattr(x, "saved_peer_id", None)):  # раздел Избранного «Telegram»: туда пересылали из 777000
            return True
        # копия сообщения Telegram, пересланная в другой чат (в том числе в Избранное), или ответ на него из другого чата
        # (reply_from с quote_text несёт цитату)
        reply = getattr(x, "reply_to", None)
        if is_service_peer(getattr(reply, "reply_to_peer_id", None)):  # ответ на сообщение служебного чата (цитата, медиа)
            return True
        headers = [getattr(x, "fwd_from", None), getattr(reply, "reply_from", None)]
        return any(f is not None and (is_service_peer(getattr(f, "from_id", None))
                                      or is_service_peer(getattr(f, "saved_from_peer", None))
                                      or is_service_peer(getattr(f, "saved_from_id", None))
                                      or getattr(f, "from_name", None) == "Telegram") for f in headers)
    if type(x).__name__ == "UpdateServiceNotification":
        return True
    msg = getattr(x, "message", None)
    if isinstance(x, TLObject) and type(x).__name__.startswith("Update") and isinstance(
            msg, (types.Message, types.MessageService)):
        return is_service_item(msg)
    if isinstance(x, TLObject) and type(x).__name__.startswith("Update"):
        # обновления, привязанные к служебному чату: прочитано, черновик, настройки, набор текста, смена имени и т. п.
        if is_service_peer(getattr(x, "peer", None)) or getattr(x, "user_id", None) == TELEGRAM_SERVICE_CHAT:
            return True
    return False


PEOPLE_ROWS = (types.Contact, types.ChannelAdminLogEvent, types.StatsGroupTopPoster, types.StatsGroupTopAdmin,
               types.StatsGroupTopInviter)  # строка о человеке: он — в user_id
PEER_ROWS = {types.PeerBlocked: "peer_id", types.SendAsPeer: "peer", types.PublicForwardStory: "peer",
             types.ChannelParticipantBanned: "peer"}  # profile --banned


def is_service_row(x):
    """Строка нового ответа о служебном чате: контакт, заблокированный, событие журнала, история, репост."""
    if isinstance(x, types.PeerUser):  # списки чатов (папка по ссылке)
        return x.user_id == TELEGRAM_SERVICE_CHAT
    if isinstance(x, PEOPLE_ROWS) and x.user_id == TELEGRAM_SERVICE_CHAT:
        return True
    if isinstance(x, types.ChannelAdminLogEvent):  # событие с сообщением служебного чата (удалили, исправили, закрепили пересланное)
        for v in vars(x.action).values():
            who = getattr(v, "peer", None) if hasattr(v, "peer") else types.PeerUser(getattr(v, "user_id", None) or 0)
            if is_service_item(v) or is_service_peer(who):
                return True
        return getattr(x.action, "user_id", None) == TELEGRAM_SERVICE_CHAT
    if isinstance(x, types.PublicForwardMessage):
        return is_service_item(x.message)
    if isinstance(x, types.StoryItem):
        return is_service_peer(x.from_id) or is_service_peer(getattr(x.fwd_from, "from_", None))
    field = PEER_ROWS.get(type(x))
    return field is not None and (is_service_peer(getattr(x, field)) or is_service_row(getattr(x, "story", None)))


def drop_service_user(result):
    """Из новых ответов служебный чат уходит и из списка людей: его имя и номер выдали бы, что в ответе было что-то от него."""
    users = getattr(result, "users", None)
    if isinstance(users, list):
        result.users = [u for u in users if getattr(u, "id", None) != TELEGRAM_SERVICE_CHAT]
    for rule in getattr(result, "rules", None) or []:  # настройки приватности: исключения — просто id людей
        if isinstance(getattr(rule, "users", None), list):
            rule.users = [u for u in rule.users if u != TELEGRAM_SERVICE_CHAT]
    return result


def refuse_service_result(result):
    """Ответ, который целиком указывает на служебный чат (@ник или номер разрешился в 777000), не отдаём: вырезать из него
    нечего — сам ответ и есть ссылка на чат. Бросает Refused."""
    if isinstance(result, types.contacts.ResolvedPeer) and is_service_peer(result.peer):
        raise Refused("служебный чат Telegram (777000, коды входа) не читается")
    return result


def scrub(o, stats, depth=0):
    """Вырезает служебный чат из результата на месте; stats['cut'] — сколько элементов вырезано."""
    if depth > 16:
        raise Refused("слишком глубокий ответ")
    if isinstance(o, list):
        keep = []
        for x in o:
            if isinstance(x, (types.Dialog, types.DialogFolder)) and is_service_peer(x.peer):
                # Диалог остаётся (иначе страница короче limit, и Telethon решит, что список кончился), но пустой
                x.top_message = 0
                for field in ("unread_count", "unread_mentions_count", "unread_reactions_count", "unread_poll_votes_count",
                              "unread_muted_peers_count", "unread_unmuted_peers_count", "unread_muted_messages_count",
                              "unread_unmuted_messages_count"):
                    if hasattr(x, field):
                        setattr(x, field, 0)
                if hasattr(x, "draft"):
                    x.draft = None  # черновик, набранный пользователем в служебном чате
                stats["cut"] = stats.get("cut", 0) + 1
                keep.append(x)
                continue
            if is_service_item(x) or is_service_row(x) or (type(x).__name__ in ("SavedDialog", "MonoForumDialog")
                                      and is_service_peer(getattr(x, "peer", None))):
                # раздел Избранного «Telegram» вырезается целиком: в нём только пересланное из служебного чата
                stats["cut"] = stats.get("cut", 0) + 1
                continue
            scrub(x, stats, depth + 1)
            keep.append(x)
        o[:] = keep
    elif isinstance(o, TLObject):
        for k, v in list(vars(o).items()):
            if k.startswith("_"):
                continue
            if is_service_item(v):  # одиночное сообщение внутри объекта
                stats["cut"] = stats.get("cut", 0) + 1
                setattr(o, k, types.MessageEmpty(id=getattr(v, "id", 0), peer_id=None))
            elif isinstance(v, types.DraftMessage) and is_service_peer(getattr(v.reply_to, "reply_to_peer_id", None)):
                stats["cut"] = stats.get("cut", 0) + 1  # неотправленный ответ в другом чате: в нём цитата из служебного
                setattr(o, k, types.DraftMessageEmpty())
            elif isinstance(v, (list, TLObject)):
                scrub(v, stats, depth + 1)
    return o


def numbers_in(o, found, depth=0):
    """Все числа внутри объекта: по ним видно, на каких людей и чаты ссылаются сообщения."""
    if depth > 16:
        raise Refused("слишком глубокий ответ")
    if isinstance(o, int):
        found.add(o)
    elif isinstance(o, list):
        for x in o:
            numbers_in(x, found, depth + 1)
    elif isinstance(o, TLObject):
        for k, v in vars(o).items():
            if not k.startswith("_"):
                numbers_in(v, found, depth + 1)
    return found


def after_page(result):
    """(offset_rate, offset_id, offset_peer) следующей страницы общего поиска или None — страница пуста."""
    last = next((m for m in reversed(result.messages) if getattr(m, "date", None) and getattr(m, "peer_id", None)), None)
    if last is None:
        return None
    entity = next((e for e in (*result.users, *result.chats) if utils.get_peer_id(e) == utils.get_peer_id(last.peer_id)), None)
    try:
        where = utils.get_input_peer(entity)
    except TypeError:  # собеседника нет в ответе или он без access_hash
        where = types.InputPeerEmpty()
    return getattr(result, "next_rate", None) or int(last.date.timestamp()), last.id, where


def clean_search(result, limit):
    """Ответ поиска в одном и том же виде, нашлось ли что-то из служебного чата или нет: иначе код входа угадывали бы по
    косвенным признакам — счётчику, метке следующей страницы, людям в ответе. Просим у Telegram SEARCH_PAGE, отдаём не больше
    половины: вырезанное не укорачивает страницу. result уже прошёл scrub."""
    msgs = [m for m in result.messages if not isinstance(m, types.MessageEmpty)][:min(max(limit, 1), SEARCH_PAGE // 2)]
    ids = numbers_in(msgs, set()) - {TELEGRAM_SERVICE_CHAT}
    last = getattr(msgs[-1], "date", None) if msgs else None
    return types.messages.MessagesSlice(
        count=len(msgs), inexact=True, messages=msgs, topics=[t for t in result.topics if t.id in ids], next_rate=int(last.timestamp()) if last else None,
        chats=[c for c in result.chats if c.id in ids], users=[u for u in result.users if u.id in ids])


# --- Сериализация (TL) -----------------------------------------------------------------------------------------------

VECTOR_ID, TRUE_ID, FALSE_ID = 0x1CB5C415, 0x997275B5, 0xBC799737


GZIP_PACKED = struct.pack("<I", 0x3072CFA1)  # GzipPacked: клиент его не шлёт, а разворот — «бомба» в памяти


def parse_request(data):
    if GZIP_PACKED in data:
        raise Refused("сжатые запросы не принимаются")
    r = BinaryReader(data)
    obj = r.tgread_object()
    if r.tell_position() != len(data):
        raise Refused("после запроса остались лишние байты")
    return obj


def encode_result(x):
    if x is True or x is False:
        return struct.pack("<I", TRUE_ID if x else FALSE_ID)
    if isinstance(x, list):
        return struct.pack("<Ii", VECTOR_ID, len(x)) + b"".join(encode_result(i) for i in x)
    if isinstance(x, TLObject):
        return bytes(x)
    raise TypeError(f"ответ типа {type(x).__name__} не передаётся")


# --- Связка ключей ---------------------------------------------------------------------------------------------------
# Запись создаётся с -T "" и -T <хранитель>: по man security «чтобы убрать доступ по умолчанию (создавшему программу), укажите пустой
# путь». Тогда доверенных программ нет и каждое чтение (security find-generic-password -w) спрашивает macOS.
# Любое окно macOS про эту запись, кроме вызванного вашей командой login/lock-key/logout, — «Отказать»: «Разрешать всегда» навсегда вносит программу в ACL.


def _security(*args, stdin=None):
    return subprocess.run(["/usr/bin/security", *args], input=stdin, text=True, capture_output=True, check=False)


def kc_exists(service=SERVICE):
    """Есть ли запись — по атрибутам, без чтения секрета (окна нет). Тройной исход сведён к двум так: нашлась (код 0) — True;
    «не найдена» (код 44, errSecItemNotFound) — False; любой другой исход (security не запустился, связка заперта или недоступна,
    неожиданный код) — остановка: «записи нет» нельзя выводить из сбоя, иначе login/logout решат, что входа не было."""
    try:
        r = _security("find-generic-password", "-a", ACCOUNT, "-s", service)
    except OSError as e:
        raise SystemExit(f"Не удалось запустить security ({type(e).__name__}): наличие записи в Связке неизвестно, останавливаюсь.") from None
    if r.returncode == 0:
        return True
    if r.returncode == 44:   # errSecItemNotFound
        return False
    raise SystemExit(f"security вернул код {r.returncode} вместо «найдено/не найдено»: наличие записи в Связке неизвестно, останавливаюсь.")


ACCOUNT_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,19}")  # имя аккаунта в tg-read: латиница, цифры, «_» и «-»
DEFAULT_NAME = "main"  # имя единственного аккаунта записи прежнего формата и первого входа без --account
MAX_ACCOUNTS = 8  # запись целиком — меньше KEY_MAX хранителя (8192 байт); сессия ~360 знаков
# Вся запись; строка `security -i` с командой — меньше 4096 байт (её буфер не проверен вживую — берём с запасом). 8 аккаунтов: ~3,3 КБ (тест считает
# худший случай)
KEY_LIMIT = 3800
_SESSION_RE = re.compile(r"[A-Za-z0-9_=+/-]+")
# Сети серверов Telegram — https://core.telegram.org/resources/cidr.txt (сверено 14.11.2026). StringSession хранит адрес
# сервера рядом с auth_key, а сервер с готовым auth_key ничем не доказывает, что он Telegram (проверка RSA — только при
# создании ключа). Подложная сессия с чужим адресом и своим ключом «ответила» бы любым get_me — и сверка id при старте,
# и имена в lock-key показали бы что угодно. Поэтому сессия с адресом вне этих сетей — запись не нашего формата.
TELEGRAM_NETS = tuple(ipaddress.ip_network(n) for n in (
    "91.108.56.0/22", "91.108.4.0/22", "91.108.8.0/22", "91.108.16.0/22", "91.108.12.0/22", "149.154.160.0/20",
    "91.105.192.0/23", "91.108.20.0/22", "185.76.151.0/24",
    "2001:b28:f23d::/48", "2001:b28:f23f::/48", "2001:67c:4e8::/48", "2001:b28:f23c::/48", "2a0a:f280::/32"))


class ServerNotTelegram(ValueError):
    """Сессия в записи — с сервером вне TELEGRAM_NETS. Запись не нашего формата, но с отдельным объяснением."""


NOT_TELEGRAM_HINT = ("сервер сессии в записи — не из сетей Telegram (TELEGRAM_NETS). Если вы запись не меняли, Telegram, "
                     "вероятно, добавил сети: обновите tg-read (tg-readd-update --latest), запись не трогайте. Если же запись не ваша "
                     "(вы не входили), удалите её вручную: «Связка ключей» → служба tg-read")


def session_on_telegram(session):
    """Сессия разбирается как StringSession, и её сервер — в сетях Telegram (TELEGRAM_NETS)."""
    try:
        ip = ipaddress.ip_address(StringSession(session).server_address)
    except (ValueError, TypeError, struct.error):
        return False
    return any(ip in net for net in TELEGRAM_NETS)


class Keyring:
    """Содержимое записи «tg-read»: одна пара api_id/api_hash (приложение с my.telegram.org — им входят в любые аккаунты)
    и аккаунты [имя, id пользователя Telegram (0 — неизвестен), StringSession]. Первый — по умолчанию.

    Формат: «v2:api_id:api_hash» и за ним «:имя.id.сессия» на каждый аккаунт; прежний формат «api_id:api_hash:сессия»
    читается как один аккаунт «main». Хранитель передаёт запись целиком, не разбирая: формат знает только этот файл."""

    def __init__(self, api_id, api_hash, accounts=()):
        self.api_id, self.api_hash, self.accounts = int(api_id), api_hash, [list(a) for a in accounts]

    def names(self):
        return [a[0] for a in self.accounts]

    def get(self, name):
        return next((a for a in self.accounts if a[0] == name), None)

    def put(self, name, uid, session):
        """Заменить сессию аккаунта name или добавить его в конец."""
        acc = self.get(name)
        if acc:
            acc[1:] = [int(uid), session]
        else:
            self.accounts.append([name, int(uid), session])

    def drop(self, name):
        self.accounts = [a for a in self.accounts if a[0] != name]

    def default(self):
        return self.accounts[0][0] if self.accounts else None


def parse_key(text):
    """Keyring из текста записи; ValueError — запись не нашего формата (её не используем и не перезаписываем вслепую)."""
    parts = text.strip().split(":")
    if parts[0] == "v2":
        if len(parts) < 3:
            raise ValueError("коротко")
        ring = Keyring(parts[1], parts[2])
        for item in parts[3:]:
            name, uid, session = item.split(".", 2)
            if not ACCOUNT_RE.fullmatch(name) or not uid.isascii() or not uid.isdigit() or not _SESSION_RE.fullmatch(session):
                raise ValueError("аккаунт")
            if not session_on_telegram(session):
                raise ServerNotTelegram(name)
            if ring.get(name):
                raise ValueError("повтор имени")
            ring.put(name, int(uid), session)
    elif len(parts) == 3:
        ring = Keyring(parts[0], parts[1], [[DEFAULT_NAME, 0, parts[2]]])
        if not _SESSION_RE.fullmatch(parts[2]):
            raise ValueError("сессия")
        if not session_on_telegram(parts[2]):
            raise ServerNotTelegram(DEFAULT_NAME)
    else:
        raise ValueError("формат")
    if not re.fullmatch(r"[A-Za-z0-9]+", ring.api_hash) or len(ring.accounts) > MAX_ACCOUNTS:
        raise ValueError("api_hash")
    return ring


def format_key(ring):
    return f"v2:{ring.api_id}:{ring.api_hash}" + "".join(f":{n}.{uid}.{s}" for n, uid, s in ring.accounts)


def kc_read(service=SERVICE):
    """Текст записи (как его передаёт хранитель) или None. У запертой записи здесь окно macOS. Разбор — parse_key."""
    r = _security("find-generic-password", "-a", ACCOUNT, "-s", service, "-w")
    if r.returncode != 0 or not r.stdout.strip():
        return None
    return r.stdout.strip()


def kc_read_ring(service=SERVICE):
    """Keyring из записи или None (нет записи, отказ в окне). Запись не нашего формата — остановка, а не «записи нет»."""
    raw = kc_read(service)
    if raw is None:
        return None
    try:
        return parse_key(raw)
    except ServerNotTelegram:
        raise SystemExit(f"Запись tg-read: {NOT_TELEGRAM_HINT}.") from None
    except ValueError:
        raise SystemExit("Запись tg-read в Связке не нашего формата — не трогаю её. Проверьте её в «Связке ключей» "
                         "(служба tg-read) или удалите: tg-readd logout --all (сессии в Telegram тогда завершите вручную: "
                         "Настройки → Устройства → «tg-read»).") from None


def codesign_cdhash(path):
    """CDHash ad-hoc подписанного бинарника: по нему partition list узнаёт хранителя (идентификатор «cdhash:…»)."""
    r = subprocess.run(["/usr/bin/codesign", "-d", "-vvv", path], capture_output=True, text=True, check=False)
    m = re.search(r"^CDHash=([0-9a-f]{40,64})$", r.stderr, re.M)
    if not m:
        raise SystemExit(f"не удалось узнать CDHash у {path} (подписан ли он: codesign -dvvv)")
    return m.group(1)


def kc_write(value, service=SERVICE, trusted=KEYGUARD, lock_to_guardian=True):
    """Запись, которую без окна читает только хранитель.

    -T "" убирает доверие создателю (security), -T <хранитель> вносит хранителя в ACL; затем partition list заменяется
    на единственный cdhash хранителя — иначе программы Apple (security) проходили бы по «apple:». Любое другое чтение
    (security, python, копия хранителя с иной подписью) даёт окно macOS с запросом пароля Связки.
    Секрет — через stdin `security -i`, чтобы он не попал в список процессов; пароль Связки для partition list
    спрашивает сам security на терминале (в нашей командной строке его нет)."""
    if isinstance(value, Keyring):
        value = format_key(value)
    if not re.fullmatch(r"[A-Za-z0-9:._=+/-]+", value):
        raise SystemExit("неожиданные символы в ключе сессии — не сохраняю")
    if len(value) > KEY_LIMIT:
        raise SystemExit(f"запись длиннее {KEY_LIMIT} знаков — не сохраняю (уберите аккаунт: tg-readd logout --account ИМЯ)")
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", trusted):
        raise SystemExit("неожиданный путь хранителя")
    cdhash = codesign_cdhash(trusted) if lock_to_guardian else None
    allow = f' -T "{trusted}"' if lock_to_guardian else ""
    cmd = f'add-generic-password -a "{ACCOUNT}" -s "{service}" -l "tg-read: сессия Telegram" -w "{value}" -T ""{allow}\n'
    r = _security("-i", stdin=cmd)
    if r.returncode != 0 or r.stderr.strip() or not kc_exists(service):  # security -i мог не вернуть код ошибки
        raise SystemExit("не удалось сохранить ключ в Связку ключей: " + (r.stderr.strip()[:200] or "запись не появилась"))
    if not lock_to_guardian:  # запасная копия на время lock-key: под замком (-T ""), без хранителя; удаляется в конце
        return
    print("Введите пароль Mac ещё раз: с ним macOS закроет ключ Telegram от других программ (это пароль Связки «Вход», обычно он тот же). "
          "Строка будет такой: «(deprecated) password to unlock default:», пометка «deprecated» ни на что не влияет.", flush=True)
    r = subprocess.run(["/usr/bin/security", "set-generic-password-partition-list", "-S", f"cdhash:{cdhash}",
                        "-a", ACCOUNT, "-s", service], check=False,
                       stdout=subprocess.DEVNULL)  # пароль security спрашивает через терминал (/dev/tty); в stdout —
                                                   # лишь атрибуты записи после успеха, их не показываем
    if r.returncode != 0:
        kc_delete(service)
        raise SystemExit("partition list не установлен — запись удалена (иначе её читал бы и security). Повторите; если "
                         "security не спросил пароль, запустите вручную: security set-generic-password-partition-list -S "
                         f"cdhash:{cdhash} -a {ACCOUNT} -s {service}")


def kc_delete(service=SERVICE):
    _security("delete-generic-password", "-a", ACCOUNT, "-s", service)


def kc_replace(value):
    """Заменить запись, не теряя ключ при сбое на полпути: сначала запасная запись (под замком, без хранителя), потом
    основная под хранителем, затем запасная удаляется. Пароль Связки для partition list спрашивает security.

    Правило: есть запасная — в ней новейшая копия ключа (её пишут первой и удаляют последней). Поэтому запасную, которая
    уже есть, здесь не стирают: основной нет — пишется сразу основная, а запасная удаляется только после неё."""
    spare = SPARE
    if kc_exists(spare):
        if kc_exists():
            raise SystemExit(f"Есть и основная запись, и запасная {spare} — не трогаю ни одну: tg-readd lock-key.")
        kc_write(value)  # сбой — запасная цела, ключ в ней
        kc_delete(spare)
        return
    kc_write(value, service=spare, lock_to_guardian=False)
    kc_delete()
    if kc_exists():  # удаление не прошло (отказ в окне): основная — прежняя, новейший ключ — в запасной
        raise SystemExit(f"Прежнюю запись tg-read удалить не удалось — новый ключ в запасной {spare}: tg-readd lock-key "
                         "перенесёт его под хранителя.")
    try:
        kc_write(value)  # проверяет, что запись появилась; запасная остаётся, пока это не так
    except SystemExit as e:
        raise SystemExit(f"{e.code} Ключ остался в запасной записи {spare}: tg-readd lock-key перенесёт его под хранителя.") from None
    kc_delete(spare)


def who_now(ring, session):
    """Чья сессия — по ответу Telegram, синхронно (lock-key работает вне цикла asyncio). См. session_who."""
    return asyncio.run(session_who(ring.api_id, ring.api_hash, session))


def login_hint(name):
    return "tg-readd login" + ("" if name == DEFAULT_NAME else f" --account {name}")


def fill_uids(ring):
    """Аккаунтам с id 0 (запись прежнего формата) — настоящий id из ответа Telegram: с ним процесс при старте сверяет,
    что сессия — того же аккаунта (TelegramBackend.start). Запись под хранителем — ваша, поэтому её id берём как есть.
    Telegram не ответил — id остаётся 0: привязать запись к хранителю важнее, id заполнит следующий lock-key.
    True — хоть один id заполнен (запись надо переписать)."""
    changed = False
    for acc in ring.accounts:
        if acc[1]:
            continue
        try:
            who = who_now(ring, acc[2])
        except WhoUnknown:
            print(f"id аккаунта «{acc[0]}» не проверен: Telegram не ответил — оставляю как есть (повторите lock-key позже).")
            continue
        if who is None:
            print(f"Сессию «{acc[0]}» Telegram не принимает — id не узнать; войти заново: {login_hint(acc[0])}.")
            continue
        if who[0]:
            acc[1] = who[0]
            changed = True
            print(f"id аккаунта «{acc[0]}» записан по ответу Telegram: {who[0]} ({who[1] or 'без имени'}).")
    return changed


def lock_key():
    """Пересоздаёт запись под замком: сначала запасная запись, потом основная, чтобы ключ не потерялся при сбое.
    Перед этим останавливает процесс: lock-key спрашивает Telegram, чьи сессии в записях, а две связи одной сессии —
    AUTH_KEY_DUPLICATED. Поднимает процесс run_lock_key."""
    spare = SPARE
    asyncio.run(stop_for_key())
    print("Читаю прежнюю запись: macOS может показать окно с запросом пароля Связки «Вход» — это ваша команда lock-key, "
          "введите пароль (если запись уже под хранителем, окно покажет «security»: так и должно быть для чужих программ).",
          flush=True)
    chosen = None
    if kc_exists(spare):
        chosen = choose_spare()  # значение, которое человек видел и подтвердил; None — запасную удалить
        if chosen is None:
            kc_delete(spare)  # человек выбрал основную: запасная уходит, основная пересоздаётся ниже как обычно
            if kc_exists(spare):
                raise SystemExit(f"Запасную {spare} удалить не удалось (отказ в окне?) — ничего не менял, повторите lock-key.")
            print(f"Запасная {spare} удалена. Если в ней был новый вход, его сессию завершите в Telegram → Настройки → Устройства.")
    if chosen is not None:
        # Запасную больше не перечитываем: переносится ровно то, что подтвердил человек (подмена записи после вопроса
        # ничего не даёт). kc_replace видит запасную без основной и пишет основную сразу, затем удаляет запасную.
        if kc_exists():
            kc_delete()
            if kc_exists():
                raise SystemExit("Прежнюю запись tg-read удалить не удалось (отказ в окне?) — ничего не менял, повторите lock-key.")
        kc_replace(chosen)
        return
    raw = kc_read()
    if not raw:
        raise SystemExit("Ключа tg-read нет или чтение отклонено: сначала tg-readd login (или повторите lock-key и введите пароль Связки).")
    try:
        ring = parse_key(raw)
    except ServerNotTelegram:
        raise SystemExit(f"Запись {SERVICE}: {NOT_TELEGRAM_HINT}.") from None
    except ValueError:
        raise SystemExit(f"Запись {SERVICE} не нашего формата — пересоздавать её не буду "
                         "(tg-readd logout --all, затем login).") from None
    # запасная появилась заново (основная есть) — kc_replace откажет, ни одну не тронув
    kc_replace(format_key(ring) if fill_uids(ring) else raw)


def describe_ring(raw):
    """Что в записи — для выбора человеком, без ключей: api_id, имена аккаунтов и их id в Telegram. Сам по себе id в записи —
    просто текст, вписать можно любой; его сверяет процесс при старте (TelegramBackend.start: id из ответа Telegram должен
    совпасть, иначе сессия не принимается). Поэтому чужие id видно здесь, а ваш id рядом с чужой сессией не пройдёт там."""
    if raw is None:
        return "не прочитана"
    try:
        ring = parse_key(raw)
    except ValueError:
        return "не нашего формата"
    return f"api_id {ring.api_id}, аккаунты: {', '.join(f'{a[0]} (id {a[1]})' for a in ring.accounts) or 'нет'}"


def choose_spare():
    """Есть запасная запись: её пишет tg-readd первой при замене ключа и удаляет последней, так что после прерванного
    login/logout/lock-key новейший ключ — в ней. Но создать запись с таким именем может любая программа этого пользователя,
    поэтому одного её наличия мало: перенести её в основную (и стереть основную) решает человек, по умолчанию — нет.
    Возвращает прочитанное значение запасной, если человек сказал «да», иначе None (запасную удалить)."""
    if not sys.stdin.isatty():
        raise SystemExit(f"Есть запасная запись {SPARE}: выбрать, какую оставить, можно только в терминале (tg-readd lock-key).")
    print(f"Есть запасная запись {SPARE} — macOS может спросить пароль Связки ещё раз (это ваш lock-key).", flush=True)
    spare_raw = kc_read(SPARE)
    if spare_raw is None:  # отказ в окне или таймаут: в запасной может быть единственная новейшая копия — не удалять
        raise SystemExit(f"Запасную {SPARE} прочитать не удалось (отказ в окне?) — ничего не менял: повторите lock-key "
                         "и введите пароль Связки.")
    has_main = kc_exists()
    main_raw = kc_read() if has_main else None
    main_desc = describe_ring(main_raw) if has_main else "нет"
    spare_desc = describe_ring(spare_raw)
    print(f"  основная tg-read: {main_desc}\n  запасная {SPARE}: {spare_desc}")
    if spare_desc == "не нашего формата":  # переносить нечего: запасная уходит, основная (если есть) остаётся
        print("Запасная не нашего формата — перенести её нельзя, она будет удалена.")
        return None
    # id в записи — просто текст (у записи прежнего формата его нет вовсе): кто на самом деле за каждой сессией, говорит
    # только Telegram. Его ответ и показываем; записанный id не совпал с ним — запись чужая, вопроса нет.
    spare_ring = parse_key(spare_raw)
    print("Спрашиваю Telegram, чьи сессии в записях…", flush=True)
    filled = False
    for acc in spare_ring.accounts:
        try:
            who = who_now(spare_ring, acc[2])
        except WhoUnknown:
            raise SystemExit(f"Telegram не ответил — проверить запасную {SPARE} нельзя, ничего не менял: повторите lock-key "
                             "позже.") from None
        if who is None:
            print(f"  запасная, «{acc[0]}»: сессию Telegram не принимает (отозвана или истекла)")
            continue
        if acc[1] and acc[1] != who[0]:
            print(f"Запасная {SPARE} чужая: у «{acc[0]}» в ней записан id {acc[1]}, а сессия — аккаунта {who[0]}. "
                  "Она будет удалена, без вопроса.")
            return None
        if not acc[1]:
            acc[1], filled = who[0], True
        print(f"  запасная, «{acc[0]}»: Telegram — {who[1] or 'без имени'} (id {who[0]})")
    try:
        main_ring = parse_key(main_raw) if main_raw else None
    except ValueError:
        main_ring = None
    for acc in main_ring.accounts if main_ring else []:
        try:
            who = who_now(main_ring, acc[2])
        except WhoUnknown:
            print(f"  основная, «{acc[0]}»: не проверено (Telegram не ответил)")
            continue
        print(f"  основная, «{acc[0]}»: " + ("сессию Telegram не принимает" if who is None else
                                            f"Telegram — {who[1] or 'без имени'} (id {who[0]})"))
    print("Запасная появляется, только если вы запускали tg-readd login, logout или lock-key и он прервался на полпути. "
          "Имена выше ответил сервер Telegram (адреса сессий сверены с сетями Telegram), но они говорят только, чьи это "
          "сессии, а не кто положил запись. Если вы ничего такого не запускали или аккаунты не ваши — ответьте n.")
    if not has_main:
        print("Основной записи нет: ответ n удалит единственную копию — аккаунты из запасной придётся войти заново "
              "(tg-readd login), а их прежние сессии завершить в Telegram → Настройки → Устройства.")
    try:
        answer = input("Перенести запасную в основную (основная сотрётся)? [y/N] ")
    except EOFError:
        raise SystemExit("\nОтвета нет — ничего не менял, повторите lock-key.") from None
    if answer.strip().lower() not in ("y", "yes", "д", "да"):
        return None
    return format_key(spare_ring) if filled else spare_raw   # id — те, что ответил Telegram и видел человек


# --- QR-код для входа (login --qr) ---------------------------------------------------------------------------------------
# Свой кодировщик, чтобы не тянуть зависимость: только байтовый режим, уровень коррекции M, версии 1–10 (до 213 байт; адрес
# входа tg://login?token=… — около 60). ISO/IEC 18004; тест сверяет матрицы с эталонной библиотекой qrcode.
_QR_M = {  # версия: (байт коррекции на блок, [(блоков, байт данных в блоке), …])
    1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
    6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
    10: (26, [(4, 43), (1, 44)]),
}
_QR_ALIGN = {2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46],
             10: [6, 28, 50]}
_GF_EXP, _GF_LOG = [0] * 512, [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i], _GF_LOG[_x] = _x, _i
    _x = (_x << 1) ^ (0x11D if _x & 0x80 else 0)
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _rs_ec(data, n):
    """Байты коррекции Рида — Соломона (n штук) для блока data."""
    gen = [1]
    for i in range(n):
        nxt = [0] * (len(gen) + 1)
        for j, g in enumerate(gen):
            nxt[j] ^= g
            if g:
                nxt[j + 1] ^= _GF_EXP[_GF_LOG[g] + i]
        gen = nxt
    rem = list(data) + [0] * n
    for i in range(len(data)):
        c = rem[i]
        if c:
            for j in range(1, len(gen)):
                if gen[j]:
                    rem[i + j] ^= _GF_EXP[_GF_LOG[gen[j]] + _GF_LOG[c]]
    return rem[len(data):]


def _bch(value, poly, bits):
    v = value << bits
    while v.bit_length() > bits:
        v ^= poly << (v.bit_length() - poly.bit_length())
    return (value << bits) | v


_QR_MASKS = (lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0,
             lambda r, c: (r + c) % 3 == 0, lambda r, c: (r // 2 + c // 3) % 2 == 0,
             lambda r, c: r * c % 2 + r * c % 3 == 0, lambda r, c: (r * c % 2 + r * c % 3) % 2 == 0,
             lambda r, c: ((r + c) % 2 + r * c % 3) % 2 == 0)


def _qr_penalty(m):
    n, score = len(m), 0
    for lines in (m, [list(col) for col in zip(*m)]):
        for line in lines:
            run, prev = 0, None
            for v in line:
                if v == prev:
                    run += 1
                else:
                    if run >= 5:
                        score += run - 2
                    run, prev = 1, v
            if run >= 5:
                score += run - 2
            for i in range(n - 6):   # 1:1:3:1:1 со светлыми четырьмя модулями с одной стороны
                if line[i:i + 7] == [1, 0, 1, 1, 1, 0, 1] and (
                        (i >= 4 and line[i - 4:i] == [0] * 4) or (i + 11 <= n and line[i + 7:i + 11] == [0] * 4)):
                    score += 40
    for r in range(n - 1):
        for c in range(n - 1):
            if m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]:
                score += 3
    dark = sum(map(sum, m))
    return score + abs(dark * 100 // (n * n) - 50) // 5 * 10


def _qr_count_bits(version):
    return 8 if version < 10 else 16   # длина в байтовом режиме


def qr_matrix(text, mask=None):
    """Матрица QR-кода (списки 0/1, 1 — тёмный) для text в байтовом режиме, уровень M. mask — для теста, иначе лучшая."""
    data = text.encode("utf-8")
    version = next((v for v in _QR_M if 4 + _qr_count_bits(v) + 8 * len(data) <= 8 * sum(b * k for b, k in _QR_M[v][1])),
                   None)
    if version is None:
        raise ValueError("слишком длинно для QR")
    ec_n, groups = _QR_M[version]
    capacity = sum(b * k for b, k in groups)
    bits = "0100" + format(len(data), f"0{_qr_count_bits(version)}b") + "".join(format(b, "08b") for b in data)
    bits += "0" * min(4, capacity * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    words += [0xEC, 0x11] * ((capacity - len(words)) // 2) + [0xEC] * ((capacity - len(words)) % 2)
    blocks, pos = [], 0
    for count, size in groups:
        for _ in range(count):
            blocks.append(words[pos:pos + size])
            pos += size
    ecs = [_rs_ec(b, ec_n) for b in blocks]
    stream = [b[i] for i in range(max(map(len, blocks))) for b in blocks if i < len(b)]
    stream += [e[i] for i in range(ec_n) for e in ecs]
    n = 17 + 4 * version
    m = [[0] * n for _ in range(n)]
    fixed = [[False] * n for _ in range(n)]

    def put(r, c, v):
        m[r][c], fixed[r][c] = v, True

    for r0, c0 in ((0, 0), (0, n - 7), (n - 7, 0)):   # поисковые узоры с разделителями
        for r in range(-1, 8):
            for c in range(-1, 8):
                if 0 <= r0 + r < n and 0 <= c0 + c < n:
                    edge = r in (0, 6) or c in (0, 6)
                    core = 2 <= r <= 4 and 2 <= c <= 4
                    put(r0 + r, c0 + c, int(0 <= r <= 6 and 0 <= c <= 6 and (edge or core)))
    for i in range(8, n - 8):   # синхронизирующие линии
        put(6, i, int(i % 2 == 0))
        put(i, 6, int(i % 2 == 0))
    centers = _QR_ALIGN.get(version, [])
    for r in centers:
        for c in centers:
            if (r, c) not in ((6, 6), (6, centers[-1]), (centers[-1], 6)):   # кроме углов с поисковыми узорами
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        put(r + dr, c + dc, int(max(abs(dr), abs(dc)) != 1))
    put(n - 8, 8, 1)   # тёмный модуль
    for i in range(9):   # места под формат
        if not fixed[8][i]:
            put(8, i, 0)
        if not fixed[i][8]:
            put(i, 8, 0)
    for i in range(8):
        put(8, n - 1 - i, 0)
        put(n - 1 - i, 8, 0)
    if version >= 7:
        vinfo = _bch(version, 0x1F25, 12)
        for i in range(18):
            bit = (vinfo >> i) & 1
            put(i // 3, n - 11 + i % 3, bit)
            put(n - 11 + i % 3, i // 3, bit)
    bitstream = "".join(format(w, "08b") for w in stream)
    k, col, upward = 0, n - 1, True
    while col > 0:
        if col == 6:
            col -= 1
        for i in range(n):
            r = n - 1 - i if upward else i
            for c in (col, col - 1):
                if not fixed[r][c]:
                    m[r][c] = int(bitstream[k]) if k < len(bitstream) else 0
                    k += 1
        col -= 2
        upward = not upward

    def masked(mk):
        out = [row[:] for row in m]
        for r in range(n):
            for c in range(n):
                if not fixed[r][c] and _QR_MASKS[mk](r, c):
                    out[r][c] ^= 1
        fmt = _bch(mk, 0x537, 10) ^ 0x5412   # уровень M — биты 00
        for i in range(15):
            bit = (fmt >> i) & 1
            if i < 6:
                out[i][8] = bit
            elif i < 8:
                out[i + 1][8] = bit
            elif i == 8:
                out[8][7] = bit
            else:
                out[8][14 - i] = bit
            if i < 8:
                out[8][n - 1 - i] = bit
            else:
                out[n - 15 + i][8] = bit
        out[n - 8][8] = 1
        return out

    if mask is not None:
        return masked(mask)
    return min((masked(mk) for mk in range(8)), key=_qr_penalty)


def qr_text(text):
    """QR-код для терминала: полублок «▀» — два ряда модулей в строке, с полем 4 модуля. Цвета заданы явно: в тёмной теме
    код не инвертируется (иначе камера его не прочтёт)."""
    m = qr_matrix(text)
    width = len(m) + 8
    rows = [[0] * width] * 4 + [[0] * 4 + r + [0] * 4 for r in m] + [[0] * width] * 5   # чётное число рядов
    return "\n".join("".join(f"\x1b[{30 if t else 97};{40 if b else 107}m▀" for t, b in zip(top, bottom)) + "\x1b[0m"
                     for top, bottom in zip(rows[::2], rows[1::2]))


# --- Журнал и вспомогательное ------------------------------------------------------------------------------------------

log = logging.getLogger("tg-readd")


def run_path(name):
    return os.path.join(RUN_DIR, name)


def ensure_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def code_hash():
    h = hashlib.sha256()
    for path in filter(None, (__file__, getattr(tg_access, "__file__", None))):
        with open(os.path.realpath(path), "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:16]


def read_access():
    """(режим, замечание) из файла root. Модуля режимов нет или файл вызывает сомнение — read."""
    if tg_access is None:
        return "read", ("режимы доступа поставились не полностью: прежний установщик о них не знал. Запустите обновление ещё раз: tg-readd-update"
                        + (" --latest" if sys.platform == "darwin" else ""))
    return tg_access.read_mode(ACCESS_FILE)


def notify(text):
    """Баннер macOS: пользователь видит, что процесс стартовал или остановился. Текст — только наш, без данных из Telegram.
    Только системный osascript по абсолютному пути: процесс с ключом не запускает ничего из пользовательских каталогов
    (terminal-notifier в /opt/homebrew/bin принадлежит пользователю). Текст — аргументом (item 1 of argv), а не частью скрипта:
    никакие кавычки (в том числе типографские) его не закроют."""
    with contextlib.suppress(Exception):
        subprocess.run(["/usr/bin/osascript", "-e", "on run argv", "-e", 'display notification (item 1 of argv) with title "tg-read"',
                        "-e", "end run", "--", text], capture_output=True, timeout=10, check=False)


def peer_uid(sock):
    """uid того, кто подключился к Unix-сокету (macOS LOCAL_PEERCRED, Linux SO_PEERCRED); None — не узнали."""
    try:
        if sys.platform == "darwin":
            return struct.unpack("<II", sock.getsockopt(0, 1, 76)[:8])[1]  # SOL_LOCAL=0, LOCAL_PEERCRED=1: xucred
        return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]
    except (OSError, struct.error, AttributeError):
        return None


def peer_ok(uid):
    return uid == os.getuid()


CLIENT = contextvars.ContextVar("client", default=None)  # чей запрос выполняется (peer_process): polkit спрашивает в его сеансе


def peer_process(sock):
    """Процесс клиента для окна подтверждения. macOS он не нужен: окно видит тот, кто за экраном."""
    return None


def confirm_window():
    return tg_access.confirm_mac(CONFIRM)


def rpc_raw(e):
    """(код, сообщение Telegram) ошибки RPC — как пришло по сети (его запоминает rpc_message_to_error ниже)."""
    raw = getattr(e, "tg_raw", None)
    if raw:
        return raw
    # Ошибка не из сети (подставная или своя): сообщение восстанавливаем по классу, как его разбирает Telethon
    code = e.code if isinstance(getattr(e, "code", None), int) else 400
    for message, cls in errors.rpc_errors_dict.items():
        if type(e) is cls:
            return code, message
    for pattern, cls in errors.rpc_errors_re:
        if type(e) is cls:
            n = next((getattr(e, a) for a in ("seconds", "new_dc", "value") if isinstance(getattr(e, a, None), int)), 0)
            return code, pattern.replace("(\\d+)", str(n))
    return code, e.message if isinstance(getattr(e, "message", None), str) else type(e).__name__


def _patch_error_capture():
    """Telethon превращает RPC-ошибку в класс и теряет исходный текст; запоминаем его на ошибке (для клиента)."""
    from telethon.network import mtprotosender
    original = mtprotosender.rpc_message_to_error
    if getattr(original, "tg_capture", False):
        return

    def capture(rpc_error, request):
        e = original(rpc_error, request)
        e.tg_raw = (rpc_error.error_code, rpc_error.error_message)
        return e

    capture.tg_capture = True
    mtprotosender.rpc_message_to_error = capture


# --- Процесс --------------------------------------------------------------------------------------------------------


class AccountMismatch(Exception):
    """Сессия в записи принадлежит не тому аккаунту Telegram, чей id записан рядом с ней (запись подменена)."""


def is_flood(e):
    return isinstance(e, InvalidBufferError) and e.code == TRANSPORT_FLOOD


def link_error(e):
    """Причина обрыва для журнала и status: имя класса, у транспортной ошибки — её код (данных переписки в них нет)."""
    if is_flood(e):
        return "транспортная ошибка 429: Telegram считает, что подключений с этого адреса слишком много"
    if isinstance(e, InvalidBufferError):
        return f"транспортная ошибка {e.code if e.code is not None else 'без кода'}"
    return type(e).__name__


def reconnect_pause(fails, e=None):
    """Пауза перед следующей попыткой после fails неудач подряд: удваивается до потолка, половина — случайная (jitter),
    чтобы аккаунты не подключались все разом."""
    full = min((RECONNECT_FLOOD if is_flood(e) else RECONNECT_BASE) * 2 ** min(max(fails, 1) - 1, 10), RECONNECT_MAX)
    return full / 2 + random.uniform(0, full / 2)


class ConnectGate:
    """Очередь на подключение, общая для всех аккаунтов: не чаще раза в CONNECT_GAP, а после ошибки 429 — после паузы."""

    def __init__(self):
        self.next = 0.0

    async def wait(self):
        now = time.monotonic()
        at = max(now, self.next)
        self.next = at + CONNECT_GAP
        if at > now:
            await asyncio.sleep(at - now)

    def failed(self, e):
        if is_flood(e):
            self.next = max(self.next, time.monotonic() + RECONNECT_FLOOD / 2)


GATE = ConnectGate()


async def settle(aw, lost=None):
    """Итог запроса Telethon — или ошибка связи, если соединение закрылось раньше (lost — future `_disconnected` отправителя).
    Telethon при отключении отменяет ждущие запросы (CancelledError вместо ошибки), а те, что ещё стояли в очереди на
    отправку, не завершает вовсе — такой запрос висел бы до CALL_TIMEOUT."""
    fut = asyncio.ensure_future(aw)
    try:
        await asyncio.wait({fut} if lost is None else {fut, lost}, return_when=asyncio.FIRST_COMPLETED)
        if fut.done() and not fut.cancelled():
            return fut.result()
    finally:
        if not fut.done():
            fut.cancel()
            if isinstance(fut, asyncio.Task):
                await asyncio.wait({fut}, timeout=CLOSE_TIMEOUT)
    cause = lost.exception() if lost is not None and lost.done() and not lost.cancelled() else None
    if isinstance(cause, (*LINK_ERRORS, AuthKeyNotFound)):
        raise cause
    raise ConnectionError("соединение с Telegram закрылось")


class TelegramBackend:
    """Клиент Telethon с ключом в памяти; запросы клиентов уходят прямо в MTProto-отправитель. uid — id аккаунта из записи
    (0 — запись прежнего формата, id неизвестен): при старте сверяется с тем, что ответил Telegram."""

    def __init__(self, api_id, api_hash, session, uid=0, access="read"):
        self.uid = uid
        self._stale = {}  # соединение к чужому DC, где вход не принят -> его счётчик занятости у Telethon (_give_back)
        self._returning = set()  # идущие _give_back: сам цикл событий держит задачи лишь слабыми ссылками
        rights = "только чтение" if access == "read" else tg_access.MODE_NAMES[access]
        self.client = TelegramClient(
            StringSession(session), api_id, api_hash, device_model=f"tg-read ({rights})", system_version=SYSTEM,
            app_version=VERSION, lang_code="ru", system_lang_code="ru", receive_updates=False)

        async def no_cdn(cdn_redirect):
            raise Refused("скачивание через CDN Telegram: tg-read его не включает")

        self.client._get_cdn_client = no_cdn
        self.client._create_exported_sender = self._open_dc

    async def _connect(self):
        """Подключиться и проверить сессию (GetState). Не вышло — соединение закрыто: полуживое выглядело бы рабочим."""
        self._clean_sender()
        try:
            await settle(self.client.connect())
            await settle(self.client(functions.updates.GetStateRequest()), self._lost())
        except BaseException as e:
            await self.close()
            if isinstance(e, InvalidBufferError) and e.code == KEY_UNKNOWN:
                # Тот же «ключ не найден», что AuthKeyNotFound, но пришёл без тела кадра: Telethon распознаёт не все формы
                raise AuthKeyNotFound() from None
            raise

    def _clean_sender(self):
        """Отправитель Telethon — как новый. Свои повторы у него выключены (они почти без пауз, см. RECONNECT_BASE), а от
        прежнего соединения не остаётся ничего: из-за неотвеченного ping Telethon рвал и новую связь, а запросы, застрявшие в
        очереди, после переподключения ушли бы сами — в том числе те, что повторять нельзя."""
        s = getattr(self.client, "_sender", None)
        if s is None or s.is_connected():
            return
        s._auto_reconnect, s._retries = False, 0
        s._ping, s._reconnecting = None, False
        s._send_queue._deque.clear()
        s._send_queue._ready.clear()
        s._pending_state.clear()
        s._pending_ack.clear()
        s._last_acks.clear()
        s._state.reset()

    def _lost(self):
        return getattr(getattr(self.client, "_sender", None), "_disconnected", None)

    async def start(self):
        await self._connect()  # сессия жива? (ошибки — наружу, их разбирает start_account)
        self.me = await settle(self.client.get_me(), self._lost())
        if self.uid and getattr(self.me, "id", None) != self.uid:
            # Сессия чужого аккаунта рядом с вашим id (подменённая запись): не обслуживать её, а не читать чужой Telegram
            await self.close()
            raise AccountMismatch()

    def dc(self):
        s = self.client.session
        return s.dc_id, s.server_address, s.port

    def connected(self):
        return self.client.is_connected()

    def lost_cause(self):
        """Почему Telethon отключился сам: исключение, которым завершён его future `_disconnected` (AuthKeyNotFound, последняя
        транспортная ошибка, обрыв), или None. Telethon при этом насовсем перестаёт отправлять: каждый send дальше —
        ConnectionError «Cannot send requests while disconnected» (так 18.10 отзыв ключа выглядел как обрыв связи)."""
        fut = self._lost()
        if fut is None or not fut.done() or fut.cancelled():
            return None
        return fut.exception()

    async def reconnect(self):
        """Подключиться заново и проверить сессию тем же запросом, что при старте. Ошибки — наружу (их разбирает Daemon).
        Прежнее соединение сначала закрывается: одна сессия — одно подключение."""
        await self.close()
        await self._connect()

    async def send(self, request, dc=None):
        c = self.client
        if dc is None or dc == c.session.dc_id:
            return await settle(c._sender.send(request), self._lost())
        try:
            sender, stale = await self._borrow(c, dc), False
            try:
                return await settle(sender.send(request), getattr(sender, "_disconnected", None))
            except AUTH_ERRORS:
                stale = True
                raise
            finally:
                # Отдельной задачей: запрос, отменённый по сроку прямо здесь, иначе оставил бы соединение занятым навсегда
                back = asyncio.create_task(self._give_back(sender, dc, stale))
                self._returning.add(back)
                back.add_done_callback(self._returning.discard)
                await asyncio.shield(back)
        except InvalidBufferError as e:
            GATE.failed(e)  # 429 относится к адресу, а не к DC: следующее подключение, чьё угодно, — после паузы
            raise

    @staticmethod
    async def _borrow(client, dc):
        """Соединение к другому DC (скачивание, статистика). Оборвавшееся Telethon так и выдавал бы дальше — создаём заново."""
        async with client._borrow_sender_lock:  # этот же словарь обходит уборка простаивающих соединений Telethon
            state, old = client._borrowed_senders.get(dc, (None, None))
            if old is not None and not old.is_connected() and not state.need_connect():
                del client._borrowed_senders[dc]  # запросы идут по одному (Daemon.lock): сейчас его никто не занимает
                old = None
            fresh = old is None or state.need_connect()
        if fresh:
            await GATE.wait()
        return await client._borrow_exported_sender(dc)

    async def _give_back(self, sender, dc, stale):
        """Вернуть соединение к чужому DC. stale — вход на нём не принят: Telethon выдавал бы его и дальше, а после простоя подключал
        бы с тем же ключом без нового переноса входа. Такое убираем, следующий запрос откроет новое; закрывает его последний, кто им
        занят. Новое соединение, которое к этому времени открыл другой запрос, не трогаем."""
        c = self.client
        async with c._borrow_sender_lock:
            state, held = c._borrowed_senders.get(dc, (None, None))
            if stale and held is sender:
                del c._borrowed_senders[dc]
                self._stale[sender] = state
            state = self._stale.get(sender)
            if state is not None:
                state.add_return()
                if state._n:
                    return
                del self._stale[sender]
        if state is None:
            await c._return_exported_sender(sender)
            return
        with contextlib.suppress(Exception):
            await asyncio.wait_for(sender.disconnect(), CLOSE_TIMEOUT)

    async def _open_dc(self, dc_id):
        """Вместо `_create_exported_sender` Telethon: те же шаги (подключиться, перенести вход), но одна попытка — одно
        подключение, а при неудаче соединение закрывается, а не остаётся открытым."""
        c = self.client
        dc = await c._get_dc(dc_id)
        sender = MTProtoSender(None, loggers=c._log, retries=0, auto_reconnect=False)
        try:
            await sender.connect(c._connection(dc.ip_address, dc.port, dc.id, loggers=c._log, proxy=c._proxy,
                                               local_addr=c._local_addr))
            auth = await settle(c(functions.auth.ExportAuthorizationRequest(dc_id)), self._lost())
            c._init_request.query = functions.auth.ImportAuthorizationRequest(id=auth.id, bytes=auth.bytes)
            await settle(sender.send(functions.InvokeWithLayerRequest(LAYER, c._init_request)), sender._disconnected)
        except BaseException as e:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(sender.disconnect(), CLOSE_TIMEOUT)
            e.tg_transfer = True  # не принят сам перенос входа: повторять его незачем (Daemon._send)
            raise
        return sender

    async def drop_dc(self, dc):
        """Закрыть соединение к другому DC, которое не отвечает: следующий кусок файла откроет новое. False — его и не было
        (ждали главное соединение: через него переносится вход)."""
        _, sender = self.client._borrowed_senders.get(dc, (None, None))
        if sender is None:
            return False
        with contextlib.suppress(Exception):
            await asyncio.wait_for(sender.disconnect(), CLOSE_TIMEOUT)
        return True

    async def close(self):
        with contextlib.suppress(Exception):  # предел — больше 10 с, которые Telethon сам ждёт закрытия сокета
            await asyncio.wait_for(self.client.disconnect(), CLOSE_TIMEOUT)


class Daemon:
    def __init__(self, backend, run_dir=None, idle_hours=IDLE_HOURS, key_note="", name=DEFAULT_NAME, access="read", window=None, record=None, label=""):
        self.backend, self.run_dir, self.idle_hours, self.key_note = backend, run_dir or RUN_DIR, idle_hours, key_note
        self.name = name  # имя аккаунта в записи tg-read (у каждого аккаунта свой Daemon: бэкенд, пауза, состояние)
        self.started, self.last_call = time.time(), time.time()
        self.stats = {"calls": 0, "ok": 0, "refused": 0, "rpc_errors": 0, "failed": 0, "auth": 0}
        self.ready_at = None  # когда сессию принял Telegram (GetState при старте или после переподключения); None — ещё нет
        self.last_ok = None  # последний удачный запрос к Telegram
        self.fail_streak = 0  # запросов подряд без ответа Telegram (обрыв, сбой, сессия не принята); ответ Telegram обнуляет
        self.ok_since_ready = False  # был ли удачный запрос после подключения (первое чтение повторяется один раз)
        self.auth_lost = None  # сессия не принята: {"error", "code", "message", "at"}; дальше запросы в Telegram не уходят
        self.offline_since = None  # с какого времени нет связи с Telegram (None — есть)
        self.link_at = 0.0  # когда соединение установлено
        self.link_fails, self.retry_at = 0, 0.0  # неудач подключения подряд и время следующей попытки (часы, а не monotonic:
        self.link_dead = False                   # сон Mac засчитывается); link_dead — соединение есть, но ответов нет
        self.flood_until = 0.0  # ошибка 429: до этого времени не подключаться (и kickstart не перезапускает процесс)
        self.clients = 0  # открытых соединений клиентов, приславших запрос этому аккаунту (watch держит своё всё время)
        self.starting = False  # cmd_serve: процесс ещё подключается — запросы клиентов ждут (READY_WAIT), а не падают обрывом
        self._ready = asyncio.Event()
        self.recent_refusals = []
        self.phone_last, self.phone_day, self.phone_count = 0.0, "", 0  # лимит contacts.resolvePhone (PHONE_*)
        self.phone_restored = False
        self.lock = asyncio.Lock()
        self.access = access if tg_access else "read"  # режим на всё время процесса: tg-readd access его перезапускает
        self.writes = tg_access.EXTRA[self.access] if tg_access else set()
        self.gate = None
        if self.writes:
            self.gate = tg_access.Gate(window, self._ask, record, is_service_item, label)  # окно и счётчики — make_window, limits_record
        self._last = 0.0
        self.server = None
        self.stop_reason = None
        self.stopped = asyncio.Event()
        self.code = code_hash()
        self.me_text = self.username = ""
        self.network = ""  # пока подключаемся или ждём сеть — что именно (в status)
        self.crash = None  # start_account: неожиданный сбой проверки (одного из нескольких аккаунтов)
        self._sock_path = ""

    @property
    def sock_path(self):
        return self._sock_path or os.path.join(self.run_dir, SOCK_NAME)

    async def serve(self, sock=None):
        """sock — сокет, который открыл launchd (хранитель передаёт его дескриптором): права и путь задаёт plist."""
        if sock is not None:
            self._sock_path = sock.getsockname() if isinstance(sock.getsockname(), str) else ""
            extra = {"cleanup_socket": False} if sys.version_info >= (3, 13) else {}  # сокетом владеет launchd — не удалять
            self.server = await asyncio.start_unix_server(self.connection, sock=sock, limit=MAX_REQUEST, **extra)
            return
        path = self.sock_path
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        old = os.umask(0o177)  # сокет создаётся сразу с правами 600
        try:
            self.server = await asyncio.start_unix_server(self.connection, path=path, limit=MAX_REQUEST)
        finally:
            os.umask(old)
        os.chmod(path, 0o600)

    def stop(self, reason):
        self.stop_reason = self.stop_reason or reason
        self.stopped.set()
        self._ready.set()  # ждущие подключения запросы — отпустить (они ответят «ещё не подключился»)

    async def idle_watch(self):
        while not self.stopped.is_set():
            await asyncio.sleep(60)
            if self.idle_hours and time.time() - self.last_call > self.idle_hours * 3600:
                self.stop(f"{self.idle_hours} ч без запросов")

    async def connection(self, reader, writer):
        sock = writer.get_extra_info("socket")
        uid = peer_uid(sock) if sock is not None else None
        if not peer_ok(uid):  # не узнали uid — тоже отказ
            log.warning("отклонено подключение: uid %s", uid)
            writer.close()
            return
        CLIENT.set(peer_process(sock))  # у каждого соединения своя задача asyncio, а значит и своё значение
        used = set()  # аккаунты, которым это соединение присылало запросы: пока оно открыто, клиент работает
        try:
            while True:
                try:
                    line = await reader.readline()
                except (ValueError, asyncio.LimitOverrunError):
                    reply = {"refused": "запрос больше допустимого"}
                    line = b""
                    writer.write(json.dumps(reply).encode() + b"\n")
                    await writer.drain()
                if not line:
                    break
                try:
                    d = self.called(line)
                    if d is not None and d not in used:
                        used.add(d)
                        d.clients += 1
                    reply = await self.handle(line)
                except RecursionError:
                    reply = {"refused": "не разобран запрос"}
                writer.write(json.dumps(reply, separators=(",", ":")).encode() + b"\n")
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            for d in used:
                d.clients -= 1
            writer.close()

    def account(self, name):
        return self

    def called(self, line):
        """Daemon аккаунта, которому адресован запрос в Telegram (call); служебный вопрос или неразобранное — None."""
        try:
            msg = json.loads(line)
            return self.account(msg.get("account")) if msg["op"] == "call" else None
        except (ValueError, KeyError, TypeError, AttributeError):
            return None

    async def handle(self, line):
        try:
            msg = json.loads(line)
            op = msg["op"]
        except (ValueError, KeyError, TypeError):
            return {"refused": "не разобран запрос"}
        rid = msg.get("id")
        if op == "hello":
            dc, ip, port = self.backend.dc()
            return {"id": rid, "proto": PROTO, "dc": dc, "ip": ip, "port": port, "telethon": __version__}
        if op == "status":
            return {"id": rid, "status": self.status()}
        if op == "stop":
            self.stop("команда stop")
            return {"id": rid, "stopping": True}
        if op != "call":
            return {"id": rid, "refused": f"операция {str(op)[:40]!r} не поддерживается"}
        return {"id": rid, **await self.call(msg)}

    def phone_gate(self, now=None):
        """Лимит поиска по номеру на этот аккаунт; попытка списывается до отправки. Бросает Refused (без номера)."""
        now = time.time() if now is None else now
        day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        self._phone_restore()
        if day != self.phone_day:
            self.phone_day, self.phone_count = day, 0
        if 0 <= now - self.phone_last < PHONE_PAUSE:
            raise Refused(f"поиск по номеру — не чаще раза в {PHONE_PAUSE} с: подождите "
                          f"{max(1, round(PHONE_PAUSE - (now - self.phone_last)))} с")
        if self.phone_count >= PHONE_DAILY:
            raise Refused(f"поиск по номеру — не больше {PHONE_DAILY} в сутки на аккаунт: до завтра не ищу")
        self.phone_last, self.phone_count = now, self.phone_count + 1
        st = state_load()  # до отправки: перезапуск службы (stop по сокету) счёт не обнуляет
        phone = st.get("phone")
        st["phone"] = {**(phone if isinstance(phone, dict) else {}), self.name: [self.phone_last, self.phone_day, self.phone_count]}
        state_save(st)

    def _phone_restore(self):
        """Счёт поисков по номеру из прошлого запуска — один раз. Испорченная запись — как исчерпанный на сегодня лимит."""
        if self.phone_restored:
            return
        self.phone_restored = True
        phone = state_load().get("phone")
        saved = phone.get(self.name) if isinstance(phone, dict) else None
        if saved is None:
            return
        try:
            last, day, count = saved
            self.phone_last, self.phone_day, self.phone_count = float(last), str(day), int(count)
        except (TypeError, ValueError):
            self.phone_day, self.phone_count = f"{datetime.now():%Y-%m-%d}", PHONE_DAILY

    async def call(self, msg):
        self.last_call = time.time()
        self.stats["calls"] += 1
        name, sent = "?", False

        def leaving():
            nonlocal sent
            sent = True
        try:
            try:
                req = parse_request(base64.b64decode(msg["req"], validate=True))
            except Refused:
                raise
            except Exception:
                raise Refused("запрос не разобран") from None
            inner = check_wire(req, WIRE | self.writes) if self.writes else check_wire(req)
            name = request_name(inner)
            if name in self.writes:
                check_write(req, inner)
            dc = msg.get("dc")
            if dc is not None and (not isinstance(dc, int) or isinstance(dc, bool) or not 1 <= dc <= 10
                                   or name not in DOWNLOAD | STATS):
                raise Refused("другой DC — только для upload.GetFile и статистики")
            if self.auth_lost:  # Telegram сессию не принимает: не дёргаем его, клиенту — та же ошибка (у него код 7)
                self.stats["auth"] += 1
                self.fail_streak += 1
                return {"rpc": {"code": self.auth_lost["code"], "message": self.auth_lost["message"]}}
            if self.starting:  # сразу после kickstart: подождать первого GetState, а не отдать клиенту обрыв
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._ready.wait(), READY_WAIT)
                if self.starting or self.auth_lost:
                    self.stats["failed"] += 1
                    return self._not_sent(name, "процесс ещё не подключился к Telegram (tg-readd status)")
            if name in PHONE:
                self.phone_gate()
            if name in self.writes:  # человек отвечает до минуты, поэтому не под self.lock: чтение продолжает работать
                await self.gate.permit(name, inner, CLIENT.get())
            t0 = time.monotonic()
            async with self.lock:
                if isinstance(inner, functions.messages.SearchGlobalRequest):
                    result = await self._search_everywhere(req, inner)
                elif isinstance(inner, functions.messages.SearchRequest) and inner.q:
                    # Поиск текста в чате: в Избранном и группах лежат копии из служебного чата. Без текста (счёт сообщений,
                    # фильтр по виду) угадывать нечего — ответ как есть, с точным счётчиком
                    if inner.add_offset:  # сдвиг считал бы и вырезанное
                        raise Refused("поиск текста со сдвигом (add_offset)")
                    limit, inner.limit, inner.hash = inner.limit, SEARCH_PAGE, 0  # hash — ответ «не изменилось»
                    result = clean_search(scrub(await self._send(req, dc, name), {}), limit)
                else:
                    result = await self._send(req, dc, name, leaving)
            self.last_ok, self.fail_streak, self.ok_since_ready = time.time(), 0, True
            refuse_service_result(result)
            if name in READ_FIELDS or name in MEMBERS or is_call_log(inner):
                drop_service_user(result)
            came = len(result.events) if name in ADMIN_LOG else 0
            result = scrub(result, {})  # сколько вырезано — ни в status, ни в журнал: по счётчику угадывали бы текст
            data = encode_result(result)
            self.stats["ok"] += 1
            log.info("%s ok %d мс", name, (time.monotonic() - t0) * 1000)
            reply = {"ok": base64.b64encode(data).decode()}
            if came and len(result.events) < inner.limit:
                # Страница журнала короче, чем просили. У непустой метка не говорит, вырезано ли что-то или Telegram столько и прислал.
                # У пустой она значит «вырезано всё»: Telegram что-то прислал, а отдать нечего; без неё страница выглядела бы концом
                # журнала. Это безопасно: сколько вырезано, не сказано, а поиск по журналу (q) процесс не принимает (READ_FIELDS), поэтому
                # подобрать по метке текст служебного сообщения нельзя
                reply["partial"] = True
            return reply
        except Refused as e:
            self.stats["refused"] += 1
            if sent and name in self.writes:  # отклонён ответ, а не запрос: действие уже выполнено
                return {"conn": UNKNOWN_WRITE}
            self.recent_refusals = (self.recent_refusals + [f"{datetime.now():%H:%M:%S} {e}"])[-5:]
            log.warning("отклонено %s: %s", name, e)
            return {"refused": str(e)}
        except AuthLost:
            self.stats["auth"] += 1
            self.fail_streak += 1
            return {"rpc": {"code": self.auth_lost["code"], "message": self.auth_lost["message"]}}
        except RPCError as e:
            self.stats["rpc_errors"] += 1
            code, message = rpc_raw(e)
            if message == "PEER_FLOOD" and name in self.writes:
                self.gate.peer_flood()
            if isinstance(e, AUTH_ERRORS) and msg.get("dc") is None:  # на чужом DC 401 — дело переноса входа, не сессии
                self.lose_auth(e)
                self.fail_streak += 1
            else:
                self.fail_streak = 0  # Telegram ответил: связь и сессия живы
            log.info("%s ошибка Telegram %s %s", name, code, message)
            return {"rpc": {"code": code, "message": message}}
        except (*LINK_ERRORS, AuthKeyNotFound) as e:
            self.stats["failed"] += 1
            self.fail_streak += 1
            log.warning("%s обрыв связи: %s", name, link_error(e))
            if sent and name in self.writes:  # не повторяем: Telegram мог успеть, и повтор отправил бы второе сообщение
                return {"conn": f"{UNKNOWN_WRITE} ({link_error(e)})"}
            return self._not_sent(name, self.network or link_error(e))
        except Exception as e:
            self.stats["failed"] += 1
            self.fail_streak += 1
            log.warning("%s сбой: %s", name, type(e).__name__)  # без трассировки: в тексте ошибок Telethon бывают байты ответа
            if sent and name in self.writes:
                return {"conn": UNKNOWN_WRITE}
            return {"failed": type(e).__name__}

    def _not_sent(self, name, why):
        """Нет связи, а запрос ещё не уходил. О пишущем так и сказать: «conn» клиент понял бы как «неизвестно, выполнено ли»."""
        return {"refused": f"{why}. В Telegram ничего не отправлено"} if name in self.writes else {"conn": why}

    async def _search_everywhere(self, req, inner):
        """Общий поиск. Telegram ищет и в служебном чате, поэтому просим полную страницу, а вырезаем и обрезаем сами. Страница
        после вырезания пуста — всегда ещё один запрос, даже если Telegram ничего не нашёл: время ответа тоже не выдаёт."""
        limit, inner.limit = inner.limit, SEARCH_PAGE
        for attempt in range(SEARCH_TRIES):
            raw = await self._send(req, None, request_name(inner))
            place = after_page(raw)  # до scrub: он вырезает и последнее сообщение, и собеседника
            result = clean_search(scrub(raw, {}), limit)
            if result.messages or (place is None and attempt):
                break
            if place is not None:
                inner.offset_rate, inner.offset_id, inner.offset_peer = place
        return result

    async def _ask(self, req):
        """Читающий запрос самого процесса: сведения для окна подтверждения."""
        async with self.lock:
            return await self._send(req, None, request_name(req))

    async def _pace(self):
        wait = self._last + MIN_INTERVAL - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last = time.monotonic()

    def online(self):
        """Есть ли рабочее соединение с Telegram (без запроса). Подставные бэкенды тестов без connected — «есть»."""
        connected = getattr(self.backend, "connected", None)
        return not self.link_dead and (connected is None or bool(connected()))

    async def _send(self, req, dc, name, leaving=lambda: None):
        """Запрос в Telegram (под self.lock). Связи нет — сначала восстановить её: такой запрос ещё не уходил, поэтому это
        годится и для тех, что не повторяются. Связь оборвалась на самом запросе — чтение из ALLOWED, статистика и скачивание
        куска файла повторяются один раз после переподключения; чтение — ещё и когда первый запрос после подключения упал
        быстро (18.10: первый после старта — TimeoutError, второй прошёл), а кусок файла — и когда оборвалось только
        соединение с чужим DC (backend.send откроет новое). Чужой DC не принял вход — тоже один повтор, уже с новым переносом входа
        (прежнее соединение backend.send закрыл). Больше двух отправок не бывает. Поиск по тексту постов, расшифровка и экспорт не
        повторяются никогда: Telegram мог успеть их выполнить, и повтор потратил бы лимит.
        leaving() — сразу перед передачей в связь: до неё запрос точно не уходил."""
        if self.ready_at is not None and not self.online() and not await self._restore():
            raise ConnectionError(self.network)
        await self._pace()
        t0 = time.monotonic()
        leaving()
        try:
            return await asyncio.wait_for(self.backend.send(req, dc), CALL_TIMEOUT)
        except (*LINK_ERRORS, AuthKeyNotFound, *AUTH_ERRORS) as e:
            first = e
        spent = time.monotonic() - t0
        foreign = dc is not None and dc != self.backend.dc()[0]  # файл или статистика на другом DC — своё соединение
        refused = isinstance(first, AUTH_ERRORS)
        if refused and (not foreign or getattr(first, "tg_transfer", False)):
            raise first
        if self.ready_at is None:  # до первого подключения подключает только start_account: два подключения одной
            raise first            # сессии — AUTH_KEY_DUPLICATED
        if isinstance(first, asyncio.TimeoutError) and spent >= CALL_TIMEOUT * 0.9:
            # Соединение числится живым, но не отвечает. Клиент уже ждал две минуты: ответ — сразу, связь чинит link_watch
            await self._silent(foreign, dc)
            raise first
        if self.online():
            again = foreign or name in ALLOWED and not self.ok_since_ready and spent < QUICK_FAIL
        elif name in ALLOWED or name in DOWNLOAD or name in STATS:
            again = await self._restore()
        else:
            await self._recover()
            again = False
        if not again:
            raise first
        log.info("%s: повтор после %s", name, type(first).__name__ if refused else link_error(first))
        await self._pace()
        t0 = time.monotonic()
        try:
            return await asyncio.wait_for(self.backend.send(req, dc), CALL_TIMEOUT)
        except TimeoutError:
            if time.monotonic() - t0 >= CALL_TIMEOUT * 0.9:
                await self._silent(foreign, dc)
            raise

    async def _silent(self, foreign, dc):
        """Соединение молчит весь CALL_TIMEOUT: чужого DC — закрыть только его, иначе менять главное (link_watch)."""
        if not (foreign and await self.backend.drop_dc(dc)):
            self.link_dead = True

    async def _restore(self):
        """Восстановить связь ради запроса: короткую паузу перед попыткой (до READY_WAIT) переждать, длинную — нет."""
        if await self._recover():
            return True
        wait = self.retry_at - time.time()
        if not 0 < wait <= READY_WAIT:
            return False
        await asyncio.sleep(wait + 0.01)
        return await self._recover()

    def _retry_due(self):
        # Дальше потолка — часы перевели назад: ждать столько незачем
        return not 0 < self.retry_at - time.time() <= RECONNECT_MAX

    def _retry_later(self, e=None):
        pause = reconnect_pause(self.link_fails, e)
        pause = max(pause, min(getattr(e, "seconds", None) or 0, RECONNECT_MAX))  # FLOOD_WAIT на проверку сессии
        self.retry_at = time.time() + pause
        self.flood_until = self.retry_at if is_flood(e) else 0.0
        return pause

    async def _recover(self):
        """Переподключение после потери связи (под self.lock). True — связь есть, сессия принята; False — ещё не время
        (retry_at) или не вышло. Сессия не принята — AuthLost. Первая попытка — сразу, если прежняя связь продержалась
        STABLE_AFTER и оборвал её не отказ 429; иначе и после каждой неудачи — пауза с ростом до RECONNECT_MAX."""
        if self.ready_at is None:
            return False
        if self.offline_since is None:
            if self.online():
                return True
            self.offline_since = time.time()
            cause = None if self.link_dead else self.backend.lost_cause()
            why = "нет ответа" if self.link_dead else link_error(cause) if cause else "причина неизвестна"
            self.network = f"связь с Telegram потеряна ({why}), восстанавливаю"
            log.warning("связь с Telegram потеряна (%s): %s", self.name, why)
            GATE.failed(cause)
            if time.time() - self.link_at >= STABLE_AFTER:
                self.link_fails, self.retry_at = 0, 0.0
            if time.time() - self.link_at < STABLE_AFTER or is_flood(cause):
                self.link_fails += 1
                self._retry_later(cause)
        if not self._retry_due():
            return False
        await GATE.wait()
        try:
            await asyncio.wait_for(self.backend.reconnect(), CONNECT_TIMEOUT)
        except (*AUTH_ERRORS, AuthKeyNotFound) as e:
            self.lose_auth(e)
            raise AuthLost() from None
        except Exception as e:
            GATE.failed(e)
            self.link_fails += 1
            pause = self._retry_later(e)
            self.network = (f"нет связи с Telegram ({link_error(e)}), попытка {self.link_fails}, "
                            f"следующая в {datetime.fromtimestamp(self.retry_at):%H:%M:%S}")
            log.warning("переподключиться не удалось (%s): %s; попытка %d, пауза %.0f с", self.name, link_error(e),
                        self.link_fails, pause)
            return False
        log.info("переподключился к Telegram (%s), сессия принята; связи не было %.0f с", self.name,
                 time.time() - self.offline_since)
        self.link_up()
        return True

    def link_up(self):
        """Telegram принял сессию (GetState прошёл): связь есть."""
        self.network, self.offline_since, self.link_dead, self.flood_until = "", None, False, 0.0
        self.ready_at = self.link_at = time.time()
        self.ok_since_ready = False

    async def link_watch(self):
        """Восстанавливает связь сам, не дожидаясь запроса: иначе status и kickstart видели бы мёртвое соединение часами.
        Пока связь есть, в Telegram ничего не отправляет."""
        while not self.stopped.is_set() and not self.auth_lost:
            await asyncio.sleep(LINK_CHECK * random.uniform(0.8, 1.2))
            if self.ready_at is None or self.online() and self.offline_since is None:
                continue
            if self.offline_since is not None and not self._retry_due():
                continue
            with contextlib.suppress(AuthLost):  # lose_auth уже записал причину и уведомил
                async with self.lock:
                    await self._recover()

    def lose_auth(self, e):
        """Сессию больше не принимает Telegram: запоминаем (status, state.json для status без процесса), уведомляем один раз."""
        if self.auth_lost:
            return
        code, message = rpc_raw(e) if isinstance(e, RPCError) else (401, "AUTH_KEY_UNREGISTERED")
        self.auth_lost = {"error": type(e).__name__, "code": code, "message": message, "at": time.time()}
        self.ready_at = self.offline_since = None
        self.network = ""
        log.error("сессия «%s» не принята Telegram: %s — %s", self.name, type(e).__name__, auth_hint(self.name))
        remember_auth_lost(self.name, self.auth_lost)
        notify(f"Telegram не принимает сессию tg-read «{self.name}» ({type(e).__name__}): {auth_hint(self.name)}.")

    def status(self):
        dc = self.backend.dc()[0]
        return {
            "proto": PROTO, "pid": os.getpid(), "started": self.started, "now": time.time(), "last_call": self.last_call,
            "idle_hours": self.idle_hours, "dc": dc, "account": self.me_text, "username": self.username,
            "telethon": __version__, "stats": dict(self.stats),
            "recent_refusals": list(self.recent_refusals), "code": self.code, "code_now": code_hash(), "network": self.network,
            "key_note": self.key_note, "ready_at": self.ready_at, "last_ok": self.last_ok, "fail_streak": self.fail_streak,
            "auth_lost": dict(self.auth_lost) if self.auth_lost else None, "name": self.name,
            "online": bool(self.ready_at) and self.online(), "offline_since": self.offline_since,
            "access": self.access, "flood_until": self.flood_until, "busy": self.clients > 0 or self.lock.locked(),
        }


class Hub:
    """Несколько аккаунтов в одном процессе: один сокет клиентов, у каждого аккаунта свой Daemon (бэкенд Telethon, пауза
    между запросами, блокировка, «сессия не принята»). Поле «account» запроса выбирает аккаунт, без него — первый в записи.
    Проверки «только чтение» — в Daemon.call, одни для всех аккаунтов."""

    def __init__(self, daemons, run_dir=None, idle_hours=IDLE_HOURS):
        self.daemons = dict(daemons)  # имя → Daemon, в порядке записи
        self.default = next(iter(self.daemons))
        self.run_dir, self.idle_hours = run_dir or RUN_DIR, idle_hours
        self.started = time.time()
        self.server = None
        self.stop_reason = None
        self.stopped = asyncio.Event()
        self._sock_path = ""

    sock_path = Daemon.sock_path
    serve = Daemon.serve
    connection = Daemon.connection
    called = Daemon.called
    idle_watch = Daemon.idle_watch

    def account(self, name):
        return self.daemons.get(self.default if name is None else name)

    @property
    def last_call(self):
        return max(d.last_call for d in self.daemons.values())

    def stop(self, reason):
        self.stop_reason = self.stop_reason or reason
        for d in self.daemons.values():
            d.stop(reason)
        self.stopped.set()

    async def handle(self, line):
        try:
            msg = json.loads(line)
            op = msg["op"]
        except (ValueError, KeyError, TypeError):
            return {"refused": "не разобран запрос"}
        rid = msg.get("id") if isinstance(msg, dict) else None
        if op == "stop":
            self.stop("команда stop")
            return {"id": rid, "stopping": True}
        name = msg.get("account")
        if op == "status" and name is None:
            return {"id": rid, "status": self.status()}
        if op == "accounts":
            return {"id": rid, "default": self.default, "accounts": [self.brief(d) for d in self.daemons.values()]}
        if name is None:
            name = self.default
        if not isinstance(name, str) or name not in self.daemons:
            return {"id": rid, "refused": f"аккаунта {str(name)[:40]!r} в tg-read нет; есть: {', '.join(self.daemons)}"}
        reply = await self.daemons[name].handle(line)
        if op == "hello" and isinstance(reply, dict):
            reply["account"] = name
        return reply

    @staticmethod
    def brief(d):
        return {"name": d.name, "account": d.me_text, "username": d.username, "ready": bool(d.ready_at) and d.online(),
                "auth_lost": dict(d.auth_lost) if d.auth_lost else None, "network": d.network}

    def status(self):
        """Ответ status: поля первого аккаунта (как у процесса с одним аккаунтом), суммы счётчиков и список «accounts».
        ready_at — когда принят хоть один аккаунт (остальные — в «accounts»); auth_lost — только если
        Telegram не принимает ни одну сессию (тогда процесс без нового входа бесполезен)."""
        all_st = [d.status() for d in self.daemons.values()]
        st = dict(all_st[0])
        st["stats"] = {k: sum(x["stats"].get(k, 0) for x in all_st) for k in all_st[0]["stats"]}
        st["recent_refusals"] = [r for x in all_st for r in x["recent_refusals"]][-5:]
        st["started"], st["last_call"] = self.started, self.last_call
        ok = [x for x in all_st if x["ready_at"]]
        st["ready_at"] = min(x["ready_at"] for x in ok) if ok else None  # хоть один принят — процесс работает
        st["auth_lost"] = all_st[0]["auth_lost"] if all(x["auth_lost"] for x in all_st) else None
        st["online"] = any(x["online"] for x in all_st)
        off = [x["offline_since"] for x in all_st if x["offline_since"]]
        st["offline_since"] = max(off) if off and not st["online"] else None  # с этого времени связи нет ни у одного аккаунта
        st["last_ok"] = max((x["last_ok"] for x in all_st if x["last_ok"]), default=None)
        st["fail_streak"] = max(x["fail_streak"] for x in all_st)
        st["network"] = "; ".join(f"{x['name']}: {x['network']}" for x in all_st if x["network"]) if len(all_st) > 1 else all_st[0]["network"]
        st["account"] = ", ".join(f"{x['name']} ({x['account'] or '—'})" for x in all_st) if len(all_st) > 1 else all_st[0]["account"]
        keys = ("name", "account", "username", "ready_at", "auth_lost", "last_ok", "fail_streak", "network", "stats", "online",
                "offline_since", "last_call", "flood_until", "busy")
        st["accounts"] = [{**{k: x[k] for k in keys}, "default": x["name"] == self.default} for x in all_st]
        return st


def remember_auth_lost(name, lost):
    """«Сессия не принята» в state.json по аккаунту: status без процесса покажет это до нового входа."""
    with contextlib.suppress(OSError):
        st = state_load()
        by = st.get("auth_lost_by") if isinstance(st.get("auth_lost_by"), dict) else {}
        by[name] = lost
        st["auth_lost_by"] = by
        st.pop("auth_lost", None)  # прежний формат (один аккаунт)
        state_save(st)


def forget_auth_lost(name):
    with contextlib.suppress(OSError):
        st = state_load()
        by = st.get("auth_lost_by") if isinstance(st.get("auth_lost_by"), dict) else {}
        changed = by.pop(name, None) is not None or st.pop("auth_lost", None) is not None
        if changed:
            st["auth_lost_by"] = by
            state_save(st)


def saved_auth_lost(st):
    """{имя: отказ} из state.json, в том числе прежнего формата (один аккаунт — «main»)."""
    by = st.get("auth_lost_by") if isinstance(st.get("auth_lost_by"), dict) else {}
    out = {str(k): v for k, v in by.items() if isinstance(v, dict)}
    if isinstance(st.get("auth_lost"), dict):
        out.setdefault(DEFAULT_NAME, st["auth_lost"])
    return out


def human_since(ts):
    s = int(time.time() - ts)
    return f"{s // 3600} ч {s % 3600 // 60} мин" if s >= 3600 else f"{s // 60} мин {s % 60} с"


def auth_lost_line(lost, name=None):
    """Первая строка status, когда Telegram не принимает сессию: перезапуск это не лечит. name — аккаунт, если их несколько."""
    at = lost.get("at")
    when = f" с {datetime.fromtimestamp(at):%d.%m %H:%M}" if isinstance(at, (int, float)) else ""
    who = f" «{one_word(name)}»" if name else ""
    return (f"!! Telegram не принимает сессию{who} ({one_word(lost.get('error'))}){when}: запросы в Telegram не отправляются, "
            f"перезапуск не поможет — {auth_hint(one_word(name) if name else None)}.")


def one_word(x):
    """Имя класса ошибки из state.json или ответа процесса — только буквы и цифры, не длиннее 60 (файл мог быть испорчен)."""
    return re.sub(r"[^A-Za-z0-9_]", "", str(x or "?"))[:60] or "?"


def when_text(ts):
    return f"{datetime.fromtimestamp(ts):%d.%m %H:%M} ({human_since(ts)} назад)"


def offline_lines(st, accounts=()):
    """Первые строки status, когда связи с Telegram нет: процесс жив, но читать не может. accounts — если их несколько."""
    out = []
    for x in accounts or [st]:
        if not isinstance(x, dict) or not x.get("network"):
            continue
        since = x.get("offline_since")
        when = f" с {datetime.fromtimestamp(since):%d.%m %H:%M} ({human_since(since)})" if isinstance(since, (int, float)) else ""
        who = f" «{clean_text(x.get('name'), 60)}»" if accounts else ""
        out.append(f"!! Нет связи с Telegram{who}{when}: {clean_text(x['network'])}. Ключ в памяти, процесс подключится сам.")
    return out


def access_line(running):
    """Режим работающего процесса и расхождение с файлом (процесс читает его один раз — при старте)."""
    mode, note = read_access()
    if running not in ("read", "write", "full"):  # процесс прежней версии поля не отдаёт: он умеет только читать
        running = "read"
    names = tg_access.MODE_NAMES if tg_access else {"read": "только чтение"}
    line = f"{names.get(running, running)} ({running}). Изменить может только человек: tg-readd access"
    if mode != running:
        line += f"\n!! В файле режима уже {mode}: вступит в силу после перезапуска процесса"
    return line + (f"\n!! Режим read, потому что {note}" if note and mode == "read" else "")


def print_status(st):
    c = st["stats"]
    accounts = st.get("accounts") if isinstance(st.get("accounts"), list) else []
    many = len(accounts) > 1
    if many:
        for a in accounts:
            if isinstance(a, dict) and a.get("auth_lost"):
                print(auth_lost_line(a["auth_lost"], a.get("name")))
    elif st.get("auth_lost"):
        print(auth_lost_line(st["auth_lost"]))
    for line in offline_lines(st, accounts if many else []):
        print(line)
    who = f"аккаунты: {clean_text(st['account'], 400)}" if many else f"аккаунт {clean_text(st['account'], 80) or '—'}"
    print(f"tg-readd работает: pid {st['pid']}, с {datetime.fromtimestamp(st['started']):%d.%m %H:%M} "
          f"({human_since(st['started'])}), {who}.")
    print(f"Режим: {access_line(st.get('access'))}")
    print(f"Запросов {c['calls']}: выполнено {c['ok']}, отклонено защитой {c['refused']}, "
          f"ответов Telegram с ошибкой {c['rpc_errors']}, сбоев {c['failed']}.")
    last = f"последний запрос {human_since(st['last_call'])} назад" if c["calls"] else "запросов ещё не было"
    stop = (f"; сам остановится после {st['idle_hours']} ч без запросов" if st["idle_hours"]
            else "; по бездействию не останавливается (остановка: tg-readd stop)")
    print(f"{last}{stop}.")
    if "last_ok" in st:  # процесс прежней версии этих полей не отдаёт
        ok = st.get("last_ok")
        print(f"Последний удачный запрос к Telegram: {when_text(ok) if isinstance(ok, (int, float)) else 'ещё не было'}; "
              f"ошибок подряд: {st.get('fail_streak') or 0}.")
    for line in st["recent_refusals"]:
        print("  отказ:", line)
    if st["code"] != st["code_now"]:
        print("!! Файл tg_readd.py изменён после запуска процесса — работает прежняя версия. "
              "Если вы его не правили, остановите процесс (tg-readd stop) и выясните, кто.")
    if st["key_note"]:
        print("!!", st["key_note"])
    for line in install_notes():
        print("!!", line)
    print(f"Журнал: {os.path.join(LOG_DIR, LOG_NAME)}. Остановить: tg-readd stop.")


def guardian_instances():
    """Сколько процессов запущено из бинарника хранителя (ожидается не больше одного). Больше — чужое задание launchd запустило его копию
    (оно не видит счётчика сбоев и не останавливается командой stop). None — ps не запустить (песочница окна ассистента её запрещает)."""
    try:
        r = subprocess.run(["/bin/ps", "-axo", "pid=,command="], capture_output=True, text=True, check=False)
    except OSError:
        return None
    return [int(ln.split(None, 1)[0]) for ln in r.stdout.splitlines() if ln.split(None, 1)[-1:] and ln.split(None, 1)[1].startswith(KEYGUARD)]


def install_notes():
    """Предупреждения для status: чужие экземпляры хранителя и возраст Python (процесс разбирает данные Telegram)."""
    notes = []
    found = guardian_instances()
    if found is None:
        notes.append("Не удалось проверить, сколько запущено экземпляров хранителя: /bin/ps недоступен (так бывает в песочнице "
                     "окна ассистента). Проверьте в своём Терминале: tg-readd status.")
    elif len(found) > 1:
        notes.append(f"Запущено {len(found)} экземпляров хранителя (pid {', '.join(map(str, found))}), ожидается один: возможно, чужое "
                     "задание launchd (~/Library/LaunchAgents). Посмотрите: launchctl list | grep -i tg; stop их не останавливает.")
    try:
        with open(os.path.join(INSTALL_ROOT, "lib", "build-info.json"), encoding="utf-8") as f:
            released = json.load(f).get("python_release", "")
        age = (datetime.now() - datetime.strptime(released, "%Y%m%d")).days
        if age > PYTHON_MAX_AGE_DAYS:
            notes.append(f"Python установки собран {age} дней назад ({released}): проверьте обновления CPython и переустановите (README, шаг 2, update).")
    except (OSError, ValueError, AttributeError, TypeError):
        notes.append("Возраст Python установки неизвестен (нет или повреждён lib/build-info.json): переустановите (README, update).")
    return notes


async def request_socket(op, run_dir=None, timeout=3):
    """Один запрос к работающему процессу или None, если его нет."""
    path = os.path.join(run_dir or RUN_DIR, SOCK_NAME)
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(path, limit=MAX_REQUEST), timeout)
    except (TimeoutError, OSError):
        return None
    try:
        writer.write(json.dumps({"op": op, "id": 0}).encode() + b"\n")
        await writer.drain()
        return json.loads(await asyncio.wait_for(reader.readline(), timeout))
    except (TimeoutError, OSError, ValueError):
        return None
    finally:
        writer.close()


def hello_ok(reply):
    """Ответ hello настоящего процесса: словарь с версией протокола и без отказа. Пустой, чужой или ошибочный ответ — не «работает»."""
    return isinstance(reply, dict) and reply.get("proto") == PROTO and "refused" not in reply


def running(run_dir=None):
    return hello_ok(asyncio.run(request_socket("hello", run_dir)))


# --- Состояние запусков: сбои подряд, отказ от перезапуска ----------------------------------------------------------------


def state_load(name=STATE_NAME):
    try:
        with open(run_path(name), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


DENIALS_NAME = "denials.json"  # отказы в окне подтверждения и пауза после них


def signed_record(name, session):
    """Подписанный счётчик режимов записи; ключ подписи — от ключа этой сессии (наружу и на диск не уходит ни тот, ни другой)."""
    return tg_access.Record(run_path(name), tg_access.record_key(StringSession(session).auth_key.key), state_save, tg_access.mode_fresh(ACCESS_FILE))


def make_window(session):
    """Одно окно на процесс; session — первого аккаунта."""
    return tg_access.Window(confirm_window(), signed_record(DENIALS_NAME, session))


def limits_record(name, session):
    return signed_record(f"limits.{name}.json", session)


def state_save(data, name=STATE_NAME):
    ensure_dir(RUN_DIR)
    tmp = run_path(name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, run_path(name))


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def recent_crashes(st, now=None):
    now = now or time.time()
    return [t for t in st.get("crashes", []) if isinstance(t, (int, float)) and now - t < CRASH_WINDOW]


def record_stop(reason, crashed=False):
    """Фиксирует остановку в state.json: после чистой остановки счётчик сбоев обнуляется."""
    st = state_load()
    st.update(running=False, last_stop=reason, last_stop_at=time.time())
    if crashed:
        st["crashes"] = [*recent_crashes(st), time.time()]
    else:
        st["crashes"], st["gave_up"] = [], False
    state_save(st)
    return st


# --- Команды ----------------------------------------------------------------------------------------------------------


def check_installed():
    """Код, которому доступен ключ или который управляет записью, — только корневая установка: файл и все каталоги выше
    принадлежат root и не доступны на запись группе и другим. Копия из репозитория (tg-read-dev, tg-read) отклоняется."""
    path = os.path.realpath(__file__)
    if os.path.dirname(path) != os.path.join(INSTALL_ROOT, "lib"):
        raise SystemExit(f"Это действие — только из установленной копии ({INSTALL_ROOT}/bin/tg-readd …), не из репозитория: "
                         "код, видящий ключ, должен принадлежать root (install/install.py).")
    cur = path
    while True:
        try:
            st = os.lstat(cur)
        except OSError as e:
            raise SystemExit(f"{cur}: не удалось проверить владельца и права ({type(e).__name__}) — не продолжаю.") from None
        if st.st_uid != 0 or st.st_mode & 0o022 or os.path.islink(cur):
            raise SystemExit(f"{cur} принадлежит не root или доступен на запись другим — не продолжаю (переустановка: команда из README, шаг 2, режим update).")
        parent = os.path.dirname(cur)
        if parent == cur:
            return
        cur = parent


def setup_logging():
    ensure_dir(LOG_DIR)
    path = os.path.join(LOG_DIR, LOG_NAME)
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    handler = logging.handlers.RotatingFileHandler(path, maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    for noisy in ("telethon", "asyncio"):  # их сообщения и трассировки могут нести байты ответов
        logging.getLogger(noisy).setLevel(logging.CRITICAL)


def harden():
    """Не даём приписать к процессу отладчик (ptrace) и сохранить дамп памяти. Mach-порт задачи это не закрывает (README)."""
    with contextlib.suppress(Exception):
        import ctypes
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if sys.platform == "darwin":
            ctypes.CDLL(None).ptrace(31, 0, 0, 0)  # PT_DENY_ATTACH


_MARKED = False  # cmd_serve записал в state.json, что процесс работает


def serve_main(args):
    """serve под надзором launchd (--supervised) и без: управляемые отказы (нет записи/ACL не доверяет хранителю, нет входа, сессия не принята)
    — выход 0, чтобы launchd не перезапускал и не показывал новое окно; неожиданный сбой — выход 1 до MAX_CRASHES."""
    global _MARKED
    try:
        asyncio.run(cmd_serve(args))
        return 0
    except SystemExit as e:
        text = str(e.code) if e.code not in (None, 0) else ""
        if _MARKED:
            record_stop(text or "остановлен")
            _MARKED = False
        if getattr(args, "supervised", False) and text:
            log.warning("не запущен: %s", text[:200])
            notify("Процесс tg-read не запущен: " + text[:120] + " Подробности: tg-readd status")
            return 0
        raise
    except Exception as e:
        log.error("сбой процесса: %s", type(e).__name__)
        st = record_stop(f"сбой: {type(e).__name__}", crashed=True)
        _MARKED = False
        n = len(recent_crashes(st))
        if getattr(args, "supervised", False):
            if n >= MAX_CRASHES:
                st["gave_up"] = True
                state_save(st)
                notify(f"Процесс tg-read упал {n} раз подряд и больше не перезапускается. tg-readd status")
                return 0
            notify(f"Процесс tg-read упал ({type(e).__name__}); будет перезапущен launchd (окон при этом нет).")
        print(f"tg-readd: сбой {type(e).__name__} (подробностей нет намеренно — см. журнал)", file=sys.stderr)
        return 1


def read_key_fd(fd):
    """Ключ от хранителя (Keyring: api_id, api_hash, аккаунты) по каналу, до EOF. Канал закрывается; в памяти остаётся только разобранное."""
    chunks = []
    try:
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(fd)
    text = b"".join(chunks).decode("ascii", "replace").strip()
    if not text:
        raise SystemExit("ключ от хранителя не получен (канал пуст)")
    try:
        return parse_key(text)
    except ServerNotTelegram:
        raise SystemExit(f"ключ от хранителя не принят: {NOT_TELEGRAM_HINT}") from None
    except ValueError:
        raise SystemExit("ключ от хранителя не получен: запись не нашего формата (tg-readd logout --all, затем login)") from None


async def cmd_serve(args):
    """Работает только под хранителем (tg-keyguard, задание launchd): ключ приходит по каналу --key-fd, сокет клиентов —
    дескриптором --listen-fd, открытым launchd. Сам ключ из Связки процесс не читает и окон не вызывает."""
    check_installed()
    bad = [k for k in os.environ if k.startswith(("PYTHON", "DYLD_", "LD_"))]
    if bad:
        raise SystemExit(f"В окружении {', '.join(bad)}: они подменяют код, который увидит ключ. Запустите без них.")
    ensure_dir(RUN_DIR)
    os.umask(0o077)
    lock_fd = os.open(run_path(LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("tg-readd уже запущен (tg-readd status).") from None
    setup_logging()
    harden()
    _patch_error_capture()
    st = state_load()
    if st.get("running") and not pid_alive(st.get("pid")):  # прошлый процесс умер без чистой остановки (kill, потеря питания)
        st["crashes"] = [*recent_crashes(st), time.time()]
        st["running"] = False
    if len(recent_crashes(st)) >= MAX_CRASHES:  # цикл сбоев: выходим с 0, launchd не перезапускает; сбрасывает tg-readd reset
        st.update(gave_up=True, last_stop=f"{len(recent_crashes(st))} сбоев подряд — процесс больше не перезапускается")
        state_save(st)
        raise SystemExit(st["last_stop"] + ". Причина — в журнале; после исправления: tg-readd reset.")
    st.update(running=True, pid=os.getpid(), since=time.time())
    state_save(st)
    global _MARKED
    _MARKED = True
    ring = read_key_fd(args.key_fd)
    if not ring.accounts:
        raise SystemExit("В записи tg-read нет аккаунтов (api_id и api_hash сохранены): войдите — tg-readd login.")
    listener = socket.socket(fileno=args.listen_fd)
    daemons = {}
    access, note = read_access()
    if note:
        log.warning("режим read: %s", note)
    window = make_window(ring.accounts[0][2]) if access != "read" else None
    for name, uid, session in ring.accounts:
        d = Daemon(TelegramBackend(ring.api_id, ring.api_hash, session, uid, access), idle_hours=args.idle_hours, name=name,
                   access=access, window=window, record=limits_record(name, session) if window else None,
                   label=name if len(ring.accounts) > 1 else "")  # следит Hub
        d.network, d.offline_since = "подключаюсь к Telegram", time.time()
        d.starting = True
        daemons[name] = d
    del ring, session
    hub = Hub(daemons, idle_hours=args.idle_hours)
    await hub.serve(sock=listener)
    with open(run_path(PID_NAME), "w") as f:
        f.write(str(os.getpid()))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        loop.add_signal_handler(sig, hub.stop, f"сигнал {sig.name}")
    watcher = None
    crashed = False
    tasks, links = [], []
    try:
        watcher = asyncio.create_task(hub.idle_watch())
        links = [asyncio.create_task(d.link_watch()) for d in daemons.values()]
        # Каждый аккаунт подключается сам по себе: аккаунт без сети не задерживает остальные (запросы к ним идут сразу)
        tasks = [asyncio.create_task(start_account(d, hub, many=len(daemons) > 1)) for d in daemons.values()]
        results = []
        for fut in asyncio.as_completed(tasks):
            results.append(await fut)
            if results[-1] == "ok" and results.count("ok") == 1:
                log.info("запущен: pid %d, файл %s, аккаунтов %d, режим %s", os.getpid(), code_hash(), len(daemons), access)
        if not hub.stopped.is_set():
            if "ok" not in results and "crash" in results:  # упали все: это сбой процесса (перезапуск, счётчик сбоев)
                raise next(d.crash for d in daemons.values() if d.crash)
            if "ok" not in results:  # ни один аккаунт не подключился: без нового входа процесс бесполезен
                lost = [d for d in daemons.values() if d.auth_lost]
                if lost:
                    hub.stop_reason = "сессия не принята Telegram"
                    names = ", ".join(d.name for d in lost)
                    raise SystemExit(f"Telegram не принимает сессию ({lost[0].auth_lost['error']}; {names}): "
                                     f"{auth_hint(lost[0].name if len(daemons) > 1 else None)}.")
                hub.stop_reason = "Telegram отклонил проверку сессии"
                raise SystemExit(f"Telegram отклонил проверку сессии ({next(iter(daemons.values())).network}) — повторите позже.")
            print("tg-readd запущен: " + ", ".join(
                f"{d.name} ({d.me_text or '—'})" if len(daemons) > 1 else f"аккаунт {d.me_text or '—'}"
                for d in daemons.values() if d.ready_at), flush=True)
        await hub.stopped.wait()
    except Exception:
        crashed = True  # неожиданный сбой: запись о нём делает serve_main (чистой остановкой счётчик сбоев не обнуляем)
        raise
    finally:
        clean = not crashed
        running = [t for t in (watcher, *tasks, *links) if t]
        for t in running:
            t.cancel()
        hub.server.close()
        await asyncio.gather(*running, return_exceptions=True)  # подключение на полпути закрывает за собой само
        await asyncio.gather(*(d.backend.close() for d in daemons.values()))
        with contextlib.suppress(FileNotFoundError):
            os.unlink(run_path(PID_NAME))  # сокет принадлежит launchd — не удаляем
        log.info("остановлен: %s", hub.stop_reason)
        if clean:
            record_stop(hub.stop_reason or "ошибка запуска")
            _MARKED = False
        print(f"tg-readd остановлен: {hub.stop_reason or 'ошибка запуска'}", flush=True)


async def start_account(daemon, hub, many=False):
    """Подключить один аккаунт: нет сети — ждём её с нарастающей паузой (ключ уже в памяти). Итог: "ok" — Telegram принял
    сессию; "lost" — не принимает (отозвана, истекла): запросы к этому аккаунту получают ту же ошибку, остальные работают;
    "rpc" — Telegram отклонил проверку; "crash" — неожиданный сбой одного из нескольких аккаунтов (у одного аккаунта
    сбой выходит наружу); "stopped" — процесс остановили, пока ждали сеть."""
    backend, name = daemon.backend, daemon.name
    attempt = 0
    while not hub.stopped.is_set():
        try:
            await GATE.wait()
            await asyncio.wait_for(backend.start(), CONNECT_TIMEOUT)
            break
        except (*AUTH_ERRORS, AuthKeyNotFound, AccountMismatch) as e:
            log.error("сессия «%s» не принята: %s", name, type(e).__name__)
            code, message = (rpc_raw(e) if isinstance(e, RPCError) else (401, "ACCOUNT_MISMATCH") if isinstance(e, AccountMismatch)
                             else (401, "AUTH_KEY_UNREGISTERED"))
            daemon.auth_lost = {"error": type(e).__name__, "code": code, "message": message, "at": time.time()}
            remember_auth_lost(name, daemon.auth_lost)  # status без процесса покажет это первой строкой, до нового входа
            if many:  # один аккаунт из нескольких: процесс работает дальше, о потерянном — уведомление
                notify(f"Telegram не принимает сессию tg-read «{name}» ({type(e).__name__}): {auth_hint(name)}.")
            daemon.network, daemon.starting, daemon.offline_since = "", False, None
            daemon._ready.set()
            return "lost"
        except RPCError as e:
            log.error("первый запрос «%s»: %s", name, type(e).__name__)
            daemon.network = f"Telegram отклонил проверку сессии ({type(e).__name__}) — повторить: tg-readd kickstart"
            daemon.starting = False
            daemon._ready.set()
            return "rpc"
        except LINK_ERRORS as e:
            attempt += 1
            GATE.failed(e)
            delay = reconnect_pause(attempt, e)
            daemon.flood_until = time.time() + delay if is_flood(e) else 0.0
            daemon.network = (f"нет связи с Telegram ({link_error(e)}), попытка {attempt}, "
                              f"следующая в {datetime.fromtimestamp(time.time() + delay):%H:%M:%S}")
            log.warning("нет связи с Telegram (%s): %s; попытка %d, пауза %.0f с", name, link_error(e), attempt, delay)
            if attempt == 1 and name == hub.default:
                notify("Нет связи с Telegram: процесс tg-read ждёт сеть и подключится сам.")
            with contextlib.suppress(Exception):
                await backend.close()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(hub.stopped.wait(), delay)
        except Exception as e:
            if not many:
                raise  # один аккаунт: это сбой процесса — launchd перезапустит, счётчик MAX_CRASHES его учтёт
            log.error("проверка «%s» упала: %s", name, type(e).__name__)
            daemon.network = f"сбой проверки сессии ({type(e).__name__}) — tg-readd kickstart"
            daemon.starting = False
            daemon.crash = e
            daemon._ready.set()
            return "crash"
    if hub.stopped.is_set():
        return "stopped"
    daemon.link_up()
    daemon.last_ok = daemon.ready_at  # GetState прошёл: сессия принята (kickstart ждёт именно этого)
    daemon.starting = False
    daemon._ready.set()
    forget_auth_lost(name)
    me = backend.me
    daemon.me_text = " ".join(filter(None, [getattr(me, "first_name", None), getattr(me, "last_name", None)]))[:80]
    daemon.username = own_username(me)
    return "ok"


def own_username(me):
    """Ник владельца аккаунта: основной или первый действующий из нескольких. Остаются только знаки, из которых ники состоят."""
    names = [getattr(me, "username", None), *(u.username for u in getattr(me, "usernames", None) or [] if getattr(u, "active", False))]
    return re.sub(r"[^A-Za-z0-9_]", "", next(filter(None, names), ""))[:32]


def launchctl(*args):
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, check=False)


def cmd_status(args):
    """Код выхода: 0 — работает; 1 — не запущен; 4 — работает, но Telegram не принимает сессию (нужен logout и login)."""
    reply = asyncio.run(request_socket("status"))
    if not reply or not isinstance(reply.get("status"), dict):
        st = state_load()
        lost = saved_auth_lost(st)
        for name, info in lost.items():
            print(auth_lost_line(info, name if len(lost) > 1 or name != DEFAULT_NAME else None))
        agent = "установлен" if os.path.exists(PLIST_PATH) else "не установлен (install/install.py)"
        print(f"tg-readd не запущен. Агент автозапуска: {agent}.")
        print(f"Режим: {access_line(read_access()[0])}")
        if st.get("last_stop"):
            print(f"Последняя остановка {datetime.fromtimestamp(st.get('last_stop_at', 0)):%d.%m %H:%M}: {st['last_stop']}")
        if st.get("gave_up"):
            print(f"!! Процесс отказался перезапускаться: {len(recent_crashes(st))} сбоев подряд за {CRASH_WINDOW // 3600} ч. "
                  "Причина — в журнале; после исправления: tg-readd reset.")
        for line in install_notes():
            print("!!", line)
        print("Поднять: tg-readd kickstart")
        return 1
    print_status(reply["status"])
    return 4 if reply["status"].get("auth_lost") else 0


PLIST_PATH = f"/Library/LaunchAgents/{LABEL}.plist"


def cmd_stop(args):
    """Выгружает агент из launchd (launchctl bootout): процесс получает SIGTERM и выходит, сокет клиентов закрывается —
    команды tg_read.py сразу дают код 9. Поднимет снова kickstart или следующий вход в систему."""
    r = launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    if r.returncode != 0 and not hello_ok(asyncio.run(request_socket("hello", timeout=1))):
        print("tg-readd не запущен (агент не загружен).")
        return 0
    for _ in range(100):
        if not hello_ok(asyncio.run(request_socket("hello", timeout=1))):
            print("tg-readd остановлен: ключ из памяти исчез. Поднять: tg-readd kickstart.")
            return 0
        time.sleep(0.1)
    print("Остановка запрошена, но процесс ещё отвечает — проверьте tg-readd status.")
    return 1


def cmd_activate(args, hint=True):
    """Для ВАШЕГО пользователя (без sudo): каталоги состояния и журнала (700) и загрузка LaunchAgent из /Library/LaunchAgents.
    Запускается из корневой установки, поэтому подменить этот шаг (он трогает домашнюю папку) нельзя."""
    check_installed()
    if not os.path.exists(PLIST_PATH) or not os.path.exists(KEYGUARD):
        raise SystemExit("Сначала установка (sudo, см. README): нет агента или хранителя.")
    ensure_dir(RUN_DIR)
    ensure_dir(LOG_DIR)
    domain = f"gui/{os.getuid()}"
    launchctl("bootout", f"{domain}/{LABEL}")
    # bootout возвращается раньше, чем launchd забыл службу; bootstrap в этот момент — «5: Input/output error». Ждём и повторяем.
    for _ in range(20):
        if launchctl("print", f"{domain}/{LABEL}").returncode != 0:
            break
        time.sleep(0.5)
    for attempt in range(10):
        if attempt:
            time.sleep(0.5)
        r = launchctl("bootstrap", domain, PLIST_PATH)
        if r.returncode == 0:
            break
    if r.returncode != 0:
        raise SystemExit("launchctl bootstrap не удался: " + (r.stderr.strip()[:200] or str(r.returncode)))
    if hint:
        print("Агент загружен. Если записи в Связке ещё нет или она не привязана к хранителю, процесс сообщит об этом в журнале и не "
              "запустится: дальше tg-readd login (входа не было) или tg-readd lock-key (запись из прежней версии). Проверка: tg-readd status")
    return 0


def cmd_reset(args):
    """Сбрасывает «отказался перезапускаться» после серии сбоев (после исправления причины) и поднимает процесс."""
    st = state_load()
    st.update(crashes=[], gave_up=False)
    state_save(st)
    print("Счётчик сбоев сброшен.")
    return cmd_kickstart(args)


# --- Вход и выход (в терминале пользователя) ---------------------------------------------------------------------------

DEFAULT_COUNTRY = re.sub(r"\D", "", os.environ.get("TG_READ_COUNTRY", "+7")) or "7"


def normalize_phone(raw, country=DEFAULT_COUNTRY):
    """Номер в международном формате, который принимает Telegram.

    С «+» или «00» — как введён, с любым кодом страны. Без них — код страны по умолчанию
    (TG_READ_COUNTRY, +7): «929 123-45-67» → +79291234567. Если код уже набран без плюса,
    он не удваивается; для +7 понимается «8» вместо кода, для других стран — ведущий «0».
    """
    text = raw.strip()
    digits = re.sub(r"\D", "", text)
    if text.startswith("+"):
        return "+" + digits
    if text.startswith("00"):
        return "+" + digits[2:]
    if country == "7":
        if len(digits) == 11 and digits[0] in "78":
            return "+7" + digits[1:]
        return "+7" + digits
    if digits.startswith(country) and len(digits) > 10:  # национальный номер без кода — не длиннее 10 цифр
        return "+" + digits
    return "+" + country + digits.removeprefix("0")


def plausible_phone(phone):
    """В международном формате 8–15 цифр; у +7 — ровно 10 после кода и не с 0, 1, 2, 5."""
    if phone.startswith("+7"):
        return len(phone) == 12 and phone[2] not in "0125"
    return 8 <= len(phone) - 1 <= 15


def ask_phone():
    while True:
        phone = normalize_phone(input(f"Телефон (с «+» — любой страны, без «+» — подставлю +{DEFAULT_COUNTRY}): "))
        if not plausible_phone(phone):
            print(f"«{phone}» не похож на номер — введите ещё раз.")
            continue
        answer = input(f"Код придёт на {phone} — верно? Enter — да, «н» — ввести заново: ").strip().casefold()
        if answer in ("", "д", "да", "y", "yes"):
            return phone


# Ошибки входа, после которых повтор в этом же запуске не поможет, — понятным текстом вместо трассировки
LOGIN_ERRORS = {
    errors.ApiIdInvalidError: "Telegram не принял api_id/api_hash — сверьте их на my.telegram.org и запустите login заново.",
    errors.ApiIdPublishedFloodError: "Этот api_id заблокирован Telegram — создайте своё приложение на my.telegram.org.",
    errors.PhoneNumberBannedError: "Этот номер заблокирован в Telegram.",
    errors.PhoneNumberUnoccupiedError: "На этом номере нет аккаунта Telegram — проверьте номер и запустите login заново.",
    errors.PhoneNumberFloodError: "Telegram временно ограничил вход с этого номера — попробуйте позже.",
    errors.PhonePasswordFloodError: "Слишком много попыток пароля — Telegram временно ограничил вход, попробуйте позже.",
    errors.PhoneNumberAppSignupForbiddenError: "Telegram не разрешает вход с этого номера через сторонние приложения.",
}


def error_text(e, table):
    return next((text for cls, text in table.items() if isinstance(e, cls)), None)


class DirectClient(TelegramClient):
    """Клиент для login/logout: напрямую в Telegram, но только запросы входа/выхода и чтения профиля."""

    ALLOWED = ALLOWED | LOGIN | LOGOUT

    async def _call(self, sender, request, ordered=False, flood_sleep_threshold=None):
        for r in request if isinstance(request, (list, tuple)) else [request]:
            if not isinstance(r, TLRequest) or request_name(r) not in self.ALLOWED:
                raise Refused(f"запрос {request_name(r)} не входит в белый список tg-read")
        return await super()._call(sender, request, ordered, flood_sleep_threshold)


def make_login_client(api_id, api_hash, session=""):
    return DirectClient(
        StringSession(session), api_id, api_hash, device_model="tg-read (только чтение)", system_version=SYSTEM,
        app_version=VERSION, lang_code="ru", system_lang_code="ru", receive_updates=False, raise_last_call_error=True)


def account_cache_dir(name):
    """Кэш клиента tg_read.py для аккаунта: сведения о чатах (access_hash) у каждого аккаунта свои, смешивать нельзя."""
    return os.path.join(CACHE_DIR, "accounts", name)


def forget_client_cache(name=DEFAULT_NAME):
    """Сведения о чатах и стоп из-за ограничения аккаунта принадлежат аккаунту: при выходе и новом входе — заново.
    Кэш прежней версии (без папок аккаунтов) удаляется тоже: он от единственного аккаунта прежнего формата."""
    for folder in (account_cache_dir(name), CACHE_DIR):
        for fname in ("dialogs.json", "peers.json"):
            with contextlib.suppress(OSError):
                os.remove(os.path.join(folder, fname))
        path = os.path.join(folder, "flood.json")
        try:
            with open(path, encoding="utf-8") as f:
                flood = json.load(f)
            if isinstance(flood, dict) and flood.pop("account", None) is not None:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(flood, f)
        except (OSError, ValueError):
            pass
    forget_auth_lost(name)  # «сессия не принята» относится к прежнему входу


async def sign_in_interactive(client):
    """Свой цикл вместо client.start(): неверный номер, просроченный код, ошибку в пароле — переспрашиваем."""
    while True:
        phone = ask_phone()
        try:
            await client.send_code_request(phone)
            break
        except errors.PhoneNumberInvalidError:
            print("Telegram не принял этот номер — проверьте и введите ещё раз.")
    for _ in range(3):
        code = input("Код из Telegram: ").strip()
        if not code:  # пустой код Telethon понимает как «отправь код заново»
            print("Введите код из сообщения Telegram.")
            continue
        try:
            return await client.sign_in(phone, code=code)
        except errors.SessionPasswordNeededError:
            return await password_sign_in(client)
        except (errors.PhoneCodeInvalidError, errors.PhoneCodeEmptyError):
            print("Код не подошёл — введите ещё раз.")
        except errors.PhoneCodeExpiredError:
            print("Код устарел — отправляю новый.")
            await client.send_code_request(phone)
    raise SystemExit("Код не подошёл три раза — запустите login заново.")


QR_ROUNDS = 6  # сколько кодов показать (каждый живёт ~30 с), потом — отказ
QR_LINES = 36  # столько строк нужно окну: сам код — около 23, над ним пояснение
QR_HELP = ("Вход по QR-коду. На телефоне, где открыт нужный аккаунт: Telegram → Настройки → Устройства → «Подключить "
           "устройство» — и наведите камеру на код ниже. Telegram спросит подтверждение: устройство «tg-read (только "
           "чтение)». После сканирования вход завершится в течение ~30 с; код обновляется сам. Отмена — Ctrl-C.")


def qr_url(token):
    return "tg://login?token=" + base64.urlsafe_b64encode(token).decode("ascii").rstrip("=")


async def qr_sleep(seconds):   # отдельно — тест подменяет
    """Ждёт срок кода. True — человек нажал Enter: телефона нет, нужен вход по номеру."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if select.select([sys.stdin], [], [], 0)[0]:
            sys.stdin.readline()
            return True
        await asyncio.sleep(0.2)
    return False


def qr_screen():
    """Готовит окно к коду: лишний Enter после вставки api_hash не должен сойти за «телефона нет», а в обычное окно (24 строки) код не влезает."""
    with contextlib.suppress(OSError, ValueError, AttributeError, termios.error):
        termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
        size = os.get_terminal_size(sys.stdout.fileno())
        if size.lines < QR_LINES:
            print(f"\x1b[8;{QR_LINES};{max(size.columns, 100)}t", end="", flush=True)


async def sign_in_qr(client, except_ids=()):
    """Вход по QR (https://core.telegram.org/api/qr-login): показываем токен, пока он жив, затем спрашиваем снова — принятый
    токен даёт loginTokenSuccess (или перенос на другой DC), непринятый — новый токен. Обновлений Telegram логин-клиент не
    получает (receive_updates=False), поэтому ждём срок токена, а не updateLoginToken."""
    qr_screen()
    request = functions.auth.ExportLoginTokenRequest(client.api_id, client.api_hash, list(except_ids))
    by_phone = False
    for shown in range(QR_ROUNDS + 1):
        try:
            resp = await client(request)
            if isinstance(resp, types.auth.LoginTokenMigrateTo):
                await client._switch_dc(resp.dc_id)
                resp = await client(functions.auth.ImportLoginTokenRequest(resp.token))
        except errors.SessionPasswordNeededError:
            return await password_sign_in(client)
        if isinstance(resp, types.auth.LoginTokenSuccess):
            if not isinstance(resp.authorization, types.auth.Authorization):
                raise SystemExit("Telegram ответил «нужна регистрация» — по QR входят только в готовый аккаунт.")
            return await client._on_login(resp.authorization.user)
        if not isinstance(resp, types.auth.LoginToken):
            raise SystemExit(f"Неожиданный ответ Telegram на вход по QR ({type(resp).__name__}) — запустите login заново.")
        if by_phone:
            return await sign_in_interactive(client)
        if shown == QR_ROUNDS:
            break
        left = (resp.expires - datetime.now(UTC)).total_seconds()
        print("\x1b[2J\x1b[H" + QR_HELP + "\n\n" + qr_text(qr_url(resp.token)) + f"\n\nКод {shown + 1} из {QR_ROUNDS}. "
              "Нет телефона под рукой — нажмите Enter: войдёте по номеру и коду.", flush=True)
        by_phone = await qr_sleep(min(max(left, 5), 60))   # Enter мог быть нажат уже после сканирования: сначала спросим Telegram о коде
    raise SystemExit("QR-код так и не отсканировали — запустите login --qr заново.")


async def password_sign_in(client):
    for _ in range(3):
        try:
            return await client.sign_in(password=getpass.getpass("Облачный пароль (двухэтапная проверка): "))
        except errors.PasswordHashInvalidError:
            print("Пароль не подошёл — введите ещё раз.")
    raise SystemExit("Облачный пароль не подошёл три раза — запустите login заново.")


def display_name(me):
    return " ".join(filter(None, [getattr(me, "first_name", None), getattr(me, "last_name", None)])) or str(me.id)


_STOPPED_FOR_KEY = False  # login/logout останавливали процесс — после команды его поднимает restart_after_key_change


async def stop_for_key():
    """Остановить процесс перед работой с сессией напрямую: две связи одной сессии — AUTH_KEY_DUPLICATED (Telegram её сбросит).
    Поднимает его снова restart_after_key_change после команды (только если остановка была)."""
    global _STOPPED_FOR_KEY
    _STOPPED_FOR_KEY = True
    launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    for _ in range(100):
        if not hello_ok(await request_socket("hello", timeout=1)):
            return
        await asyncio.sleep(0.1)
    raise SystemExit("Процесс tg-read не остановился за 10 с — ничего не менял (tg-readd stop).")


def expect_window(cmd):
    print(f"Сейчас macOS покажет окно с запросом пароля Связки «Вход» — это ваша команда {cmd}: введите пароль. "
          "(Окно в любой другой момент — «Отказать».)", flush=True)


def read_ring_for(cmd):
    expect_window(cmd)
    ring = kc_read_ring()
    if ring is None:
        raise SystemExit(f"Ключ не получен — {cmd} не выполнен.")
    return ring


SPARE_HINT = (f"Есть запасная запись {SPARE}: прошлая замена ключа прервалась на полпути, и новейший ключ — в ней. "
              "Сначала tg-readd lock-key — он покажет обе записи и спросит, какую оставить (y — перенести запасную под "
              "хранителя, n — удалить её; перед удалением tg-read подходит любой ответ).")


def account_arg(args):
    name = getattr(args, "account", None)
    if name is not None and not ACCOUNT_RE.fullmatch(name):
        raise SystemExit("Имя аккаунта — латиница в нижнем регистре, цифры, «_» и «-», до 20 знаков (например: work).")
    return name


WHO_TIMEOUT = 60  # проверка одной сессии целиком, с; Telethon сам ждёт ответа без предела


class WhoUnknown(Exception):
    """Telegram не ответил (сеть, пауза): чья сессия — неизвестно."""


async def session_who(api_id, api_hash, session):
    """(id, «имя @username») аккаунта, если Telegram принимает сессию; None — отозвана, истекла; WhoUnknown — не ответил.
    Процесс к этому моменту остановлен (stop_for_key): две связи одной сессии — AUTH_KEY_DUPLICATED."""
    client = make_login_client(api_id, api_hash, session)

    async def ask():
        await client.connect()
        await client(functions.updates.GetStateRequest())
        return await client(functions.users.GetUsersRequest([types.InputUserSelf()]))

    try:
        users = await asyncio.wait_for(ask(), WHO_TIMEOUT)
        if not users:   # id 0 значил бы «неизвестен», а не «чужой» — считаем, что Telegram не ответил
            raise WhoUnknown("пустой ответ")
        u = users[0]
        name = " ".join(x for x in (getattr(u, "first_name", None) or "",
                                    "@" + u.username if getattr(u, "username", None) else "") if x)
        return u.id, clean_text(name, 60)
    except (*AUTH_ERRORS, AuthKeyNotFound):
        return None
    except (RPCError, *LINK_ERRORS) as e:
        raise WhoUnknown(type(e).__name__) from None
    finally:
        await client.disconnect()


async def session_uid(api_id, api_hash, session):
    """id аккаунта, если Telegram принимает сессию; None — отозвана, истекла. Не узнали (сеть, пауза) — остановка: заменить
    живую сессию нельзя — прежнюю потом нечем отозвать."""
    try:
        who = await session_who(api_id, api_hash, session)
    except WhoUnknown as e:
        raise SystemExit(f"Не удалось проверить прежнюю сессию ({e}) — повторите login позже.") from None
    return who[0] if who else None


async def revoked_account(ring):
    """Аккаунт, который Telegram больше не принимает: login без имени входит в него. Один аккаунт — проверит сам login.
    Про аккаунт не узнали (сеть, пауза) — смотрим остальные: отозванный может быть среди них."""
    if len(ring.accounts) > 1:
        for name, _, session in ring.accounts:
            with contextlib.suppress(WhoUnknown):
                if await session_who(ring.api_id, ring.api_hash, session) is None:
                    return name
    return None


APP_URL = "https://my.telegram.org/apps"
APP_HELP = f"""Telegram просит каждого завести свои ключи приложения. Это бесплатно и нужно один раз.
Сейчас откроется {APP_URL}. Там:
  1. Войдите по своему номеру: код придёт сообщением в Telegram.
  2. Откройте API development tools. В App title и Short name впишите любое название латиницей, остальное не меняйте, нажмите Create application.
     Приложение уже есть — страница сразу покажет его ключи.
  3. Скопируйте сюда App api_id, затем App api_hash. Никому их не показывайте."""


def open_telegram_site():   # отдельно — тест подменяет. На Linux вход идёт под root: браузер оттуда не открываем, адрес уже на экране
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/open", APP_URL], check=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def ask_valid(ask, question, pattern, hint):
    """Ответ по образцу; опечатка — ещё попытка, а не новая установка."""
    for _ in range(3):
        value = ask(question).strip()
        if re.fullmatch(pattern, value):
            return value
        print(hint)
    raise SystemExit(hint)


async def cmd_login(args):
    """Вход в аккаунт. Записи нет — спрашивает api_id и api_hash (один раз: дальше они берутся из записи), имя — «main»
    или --account. Запись есть — добавляет аккаунт --account ИМЯ или заменяет сессию, которую Telegram уже не принимает
    (после отзыва logout не нужен). Живую сессию не заменяет: сначала logout --account ИМЯ."""
    if not sys.stdin.isatty():
        raise SystemExit("Вход интерактивный (нужен код из Telegram): запустите в своём терминале.")
    name = account_arg(args)
    if kc_exists(SPARE):  # иначе login взял бы прежнюю основную (или создал новую) и разошёлся бы с новейшей копией
        raise SystemExit(SPARE_HINT + " login не выполнен.")
    if kc_exists():
        await stop_for_key()
        ring = read_ring_for("login")
        name = name or await revoked_account(ring) or ring.default() or DEFAULT_NAME
        old = ring.get(name)
        alive = await session_uid(ring.api_id, ring.api_hash, old[2]) if old else None
        foreign = bool(old and alive is not None and old[1] and alive != old[1])  # сессия другого аккаунта (подменённая запись)
        if old and alive is not None and not foreign:
            others = "" if getattr(args, "account", None) else " Добавить ещё аккаунт: tg-readd login --account ИМЯ (например, work)."
            raise SystemExit(f"Аккаунт «{name}» уже вошёл, Telegram принимает его сессию (tg-readd status).{others} "
                             f"Войти в «{name}» заново: сначала tg-readd logout --account {name}.")
        if not old and len(ring.accounts) >= MAX_ACCOUNTS:
            raise SystemExit(f"Аккаунтов уже {MAX_ACCOUNTS} — больше в одну запись не помещается: сначала logout --account ИМЯ.")
        print(("Сессия «%s» принадлежит другому аккаунту Telegram (id не совпал с записью) — вхожу заново, она заменится."
               if foreign else "Сессия «%s» отозвана Telegram — вхожу заново, прежняя запись заменится." if old else
               "Добавляю аккаунт «%s»: api_id и api_hash — из записи, вводить их не нужно.") % name)
        api_id, api_hash = ring.api_id, ring.api_hash
        for other in ring.accounts:  # запись прежнего формата не знает id «main»: без него не поймать тот же аккаунт
            if other[0] != name and not other[1]:
                other[1] = await session_uid(api_id, api_hash, other[2]) or 0
    else:
        name = name or DEFAULT_NAME
        print(APP_HELP, flush=True)
        open_telegram_site()
        raw_id = ask_valid(input, "api_id: ", r"[0-9]+", "api_id — это число со страницы my.telegram.org (App api_id).")
        api_hash = ask_valid(getpass.getpass, "api_hash (при вставке ничего не видно, так и должно быть): ", r"[A-Za-z0-9]+",
                             "api_hash — строка из букв и цифр со страницы my.telegram.org (App api_hash).")
        api_id, ring = int(raw_id), None
    client = make_login_client(api_id, api_hash)
    try:
        await client.connect()
        try:
            if getattr(args, "qr", False):
                await sign_in_qr(client, [a[1] for a in (ring.accounts if ring else []) if a[1] and a[0] != name])   # своё имя — замена
            else:
                await sign_in_interactive(client)
        except (errors.FloodWaitError, errors.FloodPremiumWaitError) as e:
            raise SystemExit(f"Telegram просит паузу {e.seconds} с — повторите login позже.") from None
        except RPCError as e:
            raise SystemExit(error_text(e, LOGIN_ERRORS) or f"Вход не удался: {e} — запустите login заново.") from None
        try:
            me = await client.get_me()
            twin = next((a[0] for a in (ring.accounts if ring else []) if a[0] != name and a[1] == me.id), None)
            if twin:
                raise SystemExit(f"Этот аккаунт Telegram уже есть в tg-read под именем «{twin}» — новую сессию завершаю.")
            session = client.session.save()
            if not session_on_telegram(session):   # иначе запись потом не прочитается (parse_key) — не сохранять
                raise SystemExit("Сервер новой сессии — не из сетей Telegram (TELEGRAM_NETS) — новую сессию завершаю.")
            if ring is None:
                kc_write(Keyring(api_id, api_hash, [[name, me.id, session]]))
            else:
                ring.put(name, me.id, session)
                kc_replace(format_key(ring))
        except BaseException:
            # Ключ не сохранился — завершаем новую сессию, иначе её потом нечем отозвать
            try:
                revoked = await client.log_out()
            except Exception:
                revoked = False
            if not revoked:
                print("!! Новую сессию завершить не удалось: завершите «tg-read» в Telegram → "
                      "Настройки → Устройства.", file=sys.stderr)
            raise
    finally:
        await client.disconnect()
    forget_client_cache(name)
    mark_logged_out(False)
    print(f"Готово: вошли как {display_name(me)} — аккаунт «{name}» в tg-read. Ключ сессии — {KEY_SAVED}.")
    if name != (ring.default() if ring else name):
        print(f"Читать этот аккаунт: tg_read.py --account {name} … (без --account — «{ring.default()}»).")
    print("В Telegram → Настройки → Устройства эта сессия называется «tg-read (только чтение)».")


def mark_logged_out(out):
    """Отметка в state.json «аккаунтов не осталось»: приложение в строке меню предлагает вход, а не запуск службы."""
    st = state_load()
    if out != bool(st.get("logged_out")):
        st["logged_out"] = out
        state_save(st)


async def cmd_logout(args):
    """Выход: --account ИМЯ (один аккаунт из нескольких — обязательно), без него — единственный аккаунт; api_id и api_hash
    остаются в записи, следующий login их не спросит. --all — все аккаунты и запись целиком (так при удалении tg-read)."""
    name = account_arg(args)
    every = getattr(args, "all", False)
    if kc_exists(SPARE):  # запасную мог создать кто угодно: из неё не подключаемся и в основную её не пишем (это lock-key, с «y»)
        raise SystemExit(SPARE_HINT + " logout не выполнен.")
    if not kc_exists():
        print("Входа не было: ключа tg-read нет.")
        return
    await stop_for_key()
    if every:
        expect_window("logout")
        raw = kc_read()
        if raw is None:
            raise SystemExit("Ключ не получен — logout не выполнен.")
        try:
            ring = parse_key(raw)
        except ServerNotTelegram:  # скорее устарел список сетей, чем запись чужая: удалять живые сессии не будем
            raise SystemExit(f"Запись {SERVICE}: {NOT_TELEGRAM_HINT}. logout не выполнен.") from None
        except ValueError:  # запись не нашего формата: сессии из неё не прочитать — удаляем, отзыв — вручную
            kc_delete()  # запасной здесь нет (с ней — отказ выше): удалять больше нечего
            mark_logged_out(True)
            print(f"Запись {SERVICE} была не нашего формата — удалена. Её сессии в Telegram завершите вручную: "
                  "Настройки → Устройства → «tg-read (только чтение)».")
            return
    else:
        ring = read_ring_for("logout")
    if every:
        targets = ring.names()
    elif name:
        if not ring.get(name):
            raise SystemExit(f"Аккаунта «{name}» в tg-read нет; есть: {', '.join(ring.names()) or 'ни одного'}.")
        targets = [name]
    elif len(ring.accounts) == 1:
        targets = ring.names()
    elif not ring.accounts:
        raise SystemExit("Аккаунтов в tg-read нет, остались только api_id и api_hash. Удалить и их: tg-readd logout --all.")
    else:
        raise SystemExit(f"Аккаунтов несколько ({', '.join(ring.names())}): tg-readd logout --account ИМЯ или --all.")
    done, failure = [], None
    try:
        for t in targets:
            client = make_login_client(ring.api_id, ring.api_hash, ring.get(t)[2])
            # Сам запрос, а не client.log_out()/is_user_authorized(): те любую ошибку (и паузу) выдают за
            # False — и ключ удалился бы при живой сессии, которую потом нечем отозвать
            try:
                await client.connect()
                await client(functions.auth.LogOutRequest())
                print(f"«{t}»: сессия завершена в Telegram.")
            except (errors.UnauthorizedError, errors.AuthKeyDuplicatedError, AuthKeyNotFound) as e:
                print(f"«{t}»: Telegram уже не принимает эту сессию ({type(e).__name__}) — отзывать нечего.")
            except (errors.FloodWaitError, errors.FloodPremiumWaitError) as e:
                raise SystemExit(f"«{t}»: Telegram просит паузу {e.seconds} с — повторите logout позже (её ключ оставлен).") from None
            except RPCError as e:
                raise SystemExit(
                    f"«{t}»: Telegram не завершил сессию ({type(e).__name__}) — ключ оставлен: повторите logout позже "
                    "или завершите «tg-read» в Telegram → Настройки → Устройства."
                ) from None
            finally:
                await client.disconnect()
            done.append(t)
    except BaseException as e:
        failure = e
    finally:
        for t in done:
            ring.drop(t)
            forget_client_cache(t)
        if done or (every and not ring.accounts):
            if every and not ring.accounts:
                kc_delete()
                kc_delete(SPARE)
                print("Запись tg-read удалена целиком (с api_id и api_hash).")
            else:
                try:
                    kc_replace(format_key(ring))
                except SystemExit:
                    if failure is not None:  # исходная причина (пауза, отказ Telegram) — тоже на экран, а не только сбой записи
                        print(f"(до этого: {getattr(failure, 'code', None) or type(failure).__name__})", file=sys.stderr)
                    raise
                left = f"остались: {', '.join(ring.names())}" if ring.accounts else "аккаунтов не осталось"
                print(f"Ключ удалён ({left}); api_id и api_hash сохранены — login их не спросит.")
            mark_logged_out(not ring.accounts)
    if failure is not None:
        raise failure


def restart_after_key_change(args):
    """После login и logout: процесс заново читает запись (новый список аккаунтов). Записи нет — поднимать нечего."""
    launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    if not wait_down(10):
        print("Прежний процесс не остановился за 10 с: tg-readd stop, затем tg-readd kickstart.")
        return 1
    try:
        have = kc_exists()
        if not have and kc_exists(SPARE):
            print(f"Процесс не запущен: ключ сейчас только в запасной записи {SPARE} — tg-readd lock-key перенесёт его и "
                  "поднимет процесс.")
            return 1
    except SystemExit:
        have = True
    return cmd_kickstart(args) if have else 0


_LOG_STAMP = re.compile(r"^\d{4}-\d\d-\d\d [\d:,.]+ (?:DEBUG|INFO|WARNING|ERROR|CRITICAL) ")
_UNPRINTABLE = re.compile(r"[\x00-\x1f\x7f-\x9f\u00ad\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]")


def clean_text(s, limit=300):
    """Наш текст из state.json или журнала — одной строкой, без управляющих и bidi-символов, с пределом длины."""
    return _UNPRINTABLE.sub("", str(s or "")).strip()[:limit]


def last_log_line():
    """Последняя непустая строка журнала без отметки времени и уровня ('' — журнала нет). В журнале только тексты процесса и
    хранителя и имена классов ошибок (README, «Безопасность»): по ней kickstart называет причину, а не гадает."""
    try:
        with open(os.path.join(LOG_DIR, LOG_NAME), "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 16384))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    for line in reversed(tail.splitlines()):
        line = clean_text(_LOG_STAMP.sub("", line.strip()))
        if line:
            return line
    return ""


def kick_hint(text):
    """Что делать дальше — по тексту причины (последняя остановка, журнал), а не одна подсказка на все случаи."""
    if "ACL" in text or "не доверяет" in text:
        return " Запись в Связке не привязана к хранителю: tg-readd lock-key (делает пользователь)."
    if "не принимает сессию" in text:
        return f" {AUTH_LOST_HINT[0].upper()}{AUTH_LOST_HINT[1:]} (делает пользователь)."
    if "login" in text:
        return " Входа нет: tg-readd login (делает пользователь)."
    if "reset" in text:
        return " После исправления причины: tg-readd reset (делает пользователь)."
    return ""


def process_view(timeout=2):
    """(status, отвечает): status — словарь из ответа процесса или None; отвечает — процесс жив (status или hello)."""
    reply = asyncio.run(request_socket("status", timeout=timeout))
    st = reply.get("status") if isinstance(reply, dict) else None
    if isinstance(st, dict):
        return st, True
    return None, hello_ok(asyncio.run(request_socket("hello", timeout=timeout)))


def is_ready(st):
    """Сессию принял Telegram. Процесс прежней версии поля ready_at не отдаёт — для него «ответил» и значит «работает»."""
    return st is None or "ready_at" not in st or bool(st.get("ready_at"))


def stuck_accounts(st):
    """(без связи, заняты): имена аккаунтов, у которых связи с Telegram нет дольше KICK_OFFLINE, и тех, что на связи и
    читают: клиент подключён (watch, длинная выгрузка) или был запрос за последние KICK_OFFLINE с — перезапуск это оборвал бы. Процесс прежней версии
    этих полей не отдаёт."""
    now, stuck, busy = time.time(), [], []
    for a in (st or {}).get("accounts") or [st or {}]:
        if not isinstance(a, dict) or a.get("auth_lost"):
            continue
        name = clean_text(a.get("name") or DEFAULT_NAME, 60)
        if isinstance(a.get("offline_since"), (int, float)) and now - a["offline_since"] >= KICK_OFFLINE:
            stuck.append(name)
        elif a.get("online") and (a.get("busy") or now - (a.get("last_call") or 0) < KICK_OFFLINE and (a.get("stats") or {}).get("calls")):
            busy.append(name)
    return stuck, busy


def stop_and_wait(st, seconds=KICK_WAIT):
    """Чистая остановка процесса (не kill: он засчитался бы сбоем, MAX_CRASHES). True — прежнего процесса больше нет.
    Проверяется pid, а не «отвечает ли сокет»: сокет держит launchd, и обращение к нему само подняло бы новый процесс."""
    asyncio.run(request_socket("stop"))
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not pid_alive(st.get("pid")):
            return True
        time.sleep(0.5)
    return False


def cmd_kickstart(args):
    """Поднимает процесс через LaunchAgent (launchctl kickstart gui/UID/метка). Связку не читает: ключ читает хранитель без
    окна. Окон не вызывает, поэтому Claude может запускать без вопросов; отказывает, если агент не установлен или процесс
    перестал перезапускаться после серии сбоев (tg-readd status).

    Процесс жив, но связи с Telegram нет дольше KICK_OFFLINE — перезапускает его сам (stop от пользователя не нужен).

    «Готово» — только когда Telegram принял сессию (первый GetState прошёл), а не когда процесс ответил: 18.10 kickstart
    сказал «Готово», а процесс через секунду остановился на AuthKeyUnregisteredError. Код выхода: 0 — запущен и работает
    (или процесс уже запущен и подключается сам — это сказано в тексте); 2 — агент не установлен; 3 — не поднялся или не подключился; 4 — Telegram не
    принимает сессию."""
    st, alive = process_view()
    if alive:
        if st and st.get("auth_lost"):
            print(auth_lost_line(st["auth_lost"]))
            print("tg-readd уже запущен, но без нового входа читать не может.")
            return 4
        stuck, busy = stuck_accounts(st)
        if stuck and busy:
            print(f"tg-readd уже запущен. Нет связи с Telegram: {', '.join(stuck)}; процесс восстанавливает её сам. Не перезапускаю: "
                  f"другой аккаунт сейчас работает ({', '.join(busy)}). Проверка — tg-readd status.")
            return 0
        flood = max((a.get("flood_until") or 0 for a in (st or {}).get("accounts") or [st or {}] if isinstance(a, dict)), default=0)
        if stuck and flood > time.time():
            print(f"tg-readd уже запущен. Нет связи с Telegram ({', '.join(stuck)}): Telegram просит реже подключаться с этого адреса "
                  f"(ошибка 429). Процесс подключится сам, следующая попытка в {datetime.fromtimestamp(flood):%H:%M:%S}. Не перезапускаю: "
                  "новая попытка сразу только продлила бы отказ.")
            return 0
        if stuck:
            print(f"Связи с Telegram нет дольше {KICK_OFFLINE} с ({', '.join(stuck)}): перезапускаю процесс.")
            if not stop_and_wait(st):
                print("Прежний процесс не остановился: проверьте tg-readd status и спросите пользователя.")
                return 3
        elif not is_ready(st):
            print(f"tg-readd уже запущен, но Telegram ещё не подключён: {clean_text(st.get('network'), 200) or 'подключается'}. "
                  "Процесс подключится сам; проверка — tg-readd status.")
            return 0
        else:
            print("tg-readd уже запущен.")
            return 0
    if not os.path.exists(PLIST_PATH):
        print("Агент не установлен: пользователь выполняет install/install.py.")
        return 2
    if state_load().get("gave_up"):
        print("Процесс отказался перезапускаться после серии сбоев (tg-readd status): спросите пользователя.")
        return 3
    domain = f"gui/{os.getuid()}"
    t0 = time.time()
    r = launchctl("kickstart", f"{domain}/{LABEL}")
    if r.returncode != 0:  # агент выгружен (после stop) — загрузить из корневого plist и повторить
        launchctl("bootstrap", domain, PLIST_PATH)
        r = launchctl("kickstart", f"{domain}/{LABEL}")
    if r.returncode != 0:
        print("launchctl kickstart не удался: " + (r.stderr.strip()[:200] or str(r.returncode)))
        return 3
    deadline = time.monotonic() + KICK_WAIT
    seen, stopped = None, None
    while time.monotonic() < deadline:
        st, alive = process_view()
        if st is not None:
            seen = st
            if st.get("auth_lost"):
                print(auth_lost_line(st["auth_lost"]))
                return 4
            if is_ready(st):
                print(f"Готово: процесс tg-read запущен, Telegram принял сессию (аккаунт {clean_text(st.get('account'), 400) or '—'}).")
                for a in st.get("accounts") or []:
                    if isinstance(a, dict) and a.get("auth_lost"):
                        print(auth_lost_line(a["auth_lost"], a.get("name")))
                return 0
        elif alive:  # hello без status: процесс прежней версии
            print("Готово: процесс tg-read запущен.")
            return 0
        last = state_load()
        at = last.get("last_stop_at")
        if not last.get("running") and isinstance(at, (int, float)) and at >= t0:  # процесс успел запуститься и остановиться
            stopped = last
            break
        time.sleep(0.5)
    lost = next((v for v in saved_auth_lost(stopped or {}).values()
                 if isinstance(v.get("at"), (int, float)) and v["at"] >= t0), None)
    if lost:
        print(auth_lost_line(lost))
        print("Процесс tg-read остановился сразу после запуска: без нового входа он не работает.")
        return 4
    reason = clean_text(stopped.get("last_stop")) if stopped else ""
    line = last_log_line()
    if reason:
        print(f"Процесс tg-read не поднялся: {reason}")
    elif seen is not None:
        print(f"Процесс запущен, но к Telegram не подключился за {KICK_WAIT} с: {clean_text(seen.get('network'), 200) or '—'}. "
              "Подключится сам, когда будет связь.")
    else:
        print(f"Процесс не поднялся за {KICK_WAIT} с.")
    if line:
        print(f"Последняя запись журнала: {line}")
    print(f"Дальше: tg-readd status и журнал {os.path.join(LOG_DIR, LOG_NAME)}.{kick_hint(reason + ' ' + line)}")
    return 3


# И access с режимом. Claude выполняет только status и kickstart; apply-access зовёт приложение
HUMAN_ONLY = ("login", "logout", "lock-key", "setup", "activate", "stop", "reset")


def require_terminal(cmd):
    """Команды, меняющие ключ, запись в Связке, сессию Telegram или состояние процесса, — только из настоящего терминала человека:
    stdin и stdout — tty и открывается /dev/tty. Из Bash-инструмента Claude (каналы, нет управляющего терминала) они отказывают.
    Это не граница безопасности (псевдотерминал можно создать), а защита от случайного и «молчаливого» вызова; настоящая граница —
    окно Связки, в котором Claude всегда «Отказать»; запрет Claude вызывать эти команды в его правилах — указание, а не замок."""
    try:
        os.close(os.open("/dev/tty", os.O_RDWR))
        ok = sys.stdin.isatty() and sys.stdout.isatty()
    except (OSError, AttributeError, ValueError):   # нет /dev/tty, закрытый или подменённый stdin/stdout — тоже «нет»
        ok = False
    if ok is not True:
        raise SystemExit(f"tg-readd {cmd}: только из терминала человека (нужен tty на вводе и выводе); ассистент выполняет лишь status и kickstart.")


def fresh_process(since):
    """Процесс запущен ПОСЛЕ момента since и жив: ответ status со своим pid и временем старта. Старый процесс, ещё не успевший
    остановиться, сюда не проходит; любой нестандартный ответ — «нет». Процесс стартует только когда хранитель прочитал ключ
    (ключ приходит по каналу), а хранитель читает с запретом интерфейса, поэтому такой процесс = ключ прочитан без окна."""
    reply = asyncio.run(request_socket("status", timeout=2))
    st = reply.get("status") if isinstance(reply, dict) else None
    if not isinstance(st, dict) or not hello_ok(asyncio.run(request_socket("hello", timeout=2))):
        return False
    pid, started = st.get("pid"), st.get("started")
    return (isinstance(pid, int) and not isinstance(pid, bool) and isinstance(started, (int, float)) and started >= since
            and pid_alive(pid))


ACCESS_AS_ROOT = False  # Linux: служба системная, и перезапускает её root


def cmd_access(args):
    """Показать режим или сменить его. Меняет root (sudo спросит пароль или палец), вопрос и объяснение — до sudo."""
    mode, note = read_access()
    if tg_access is None:
        raise SystemExit(f"Режим: только чтение (read). {note[0].upper()}{note[1:]}.")
    want = args.mode
    if want is None:
        print(f"Режим сейчас: {tg_access.MODE_NAMES[mode]} ({mode})." + (f" Замечание: {note}." if note else ""))
        for m in tg_access.MODES:
            print(f"\n  {m} — {tg_access.MODE_NAMES[m]}\n    " + tg_access.MODE_TEXT[m].replace("\n", "\n    "))
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            print("\nСменить может только человек в своём терминале: tg-readd access read|write|full")
            return 0
        want = input("\nНовый режим (read, write или full; Enter — оставить как есть): ").strip().lower()
        if not want:
            return 0
        if want not in tg_access.MODES:
            print("Такого режима нет — ничего не менял.")
            return 2
        require_terminal("access")
    check_installed()
    if not args.confirmed:
        print(f"\n{tg_access.MODE_NAMES[want].capitalize()} ({want}).\n{tg_access.MODE_TEXT[want]}")
        if input("Включить этот режим? y — да, Enter — нет: ").strip().lower() not in ("y", "yes", "д", "да"):
            print("Ничего не менял.")
            return 1
    if os.geteuid() != 0:
        r = subprocess.run(["/usr/bin/sudo", "-k", INSTALL_ROOT + "/bin/tg-readd", "access", want, "--confirmed"], check=False)
        if r.returncode != 0:
            print("Режим не изменён.")
            return 1
        return 0 if ACCESS_AS_ROOT else restart_for_access(args)
    tg_access.write_mode(ACCESS_FILE, want)
    print(f"Режим записан: {want}.", flush=True)
    return restart_for_access(args) if ACCESS_AS_ROOT else 0


def restart_for_access(args):
    try:
        have = kc_exists()
    except SystemExit:  # Связка не ответила: причину скажет перезапуск
        have = True
    if not have or not os.path.exists(PLIST_PATH):
        return 0  # входа ещё не было: перезапускать нечего
    code = restart_after_key_change(args)
    if code == 0:
        print("Процесс перезапущен. Ассистенту нужен новый сеанс: список инструментов MCP-сервер составляет при старте.")
    return code


def cmd_apply_access(args):
    """Перезапустить процесс, если он работает не в том режиме, что записан в файле root. Сам режим не меняет, поэтому терминал человека не
    нужен. Остановленный процесс не поднимает: сокет держит launchd, и сначала смотрим state.json, а уже потом подключаемся."""
    if ACCESS_AS_ROOT:
        print("Здесь процесс перезапускает сама команда tg-readd access.")
        return 0
    was = state_load()
    if not (was.get("running") and pid_alive(was.get("pid"))):
        print("Процесс не запущен: режим вступит в силу при запуске.")
        return 0
    st, _ = process_view()
    if st is None:
        print("Процесс не ответил: режим вступит в силу после перезапуска. Подробности — tg-readd status.")
        return 1
    mode = read_access()[0]
    if st.get("access", "read") == mode:  # процесс прежней версии поля не отдаёт: он умеет только читать
        print(f"Процесс уже работает в режиме {mode}.")
        return 0
    return restart_for_access(args)


def wait_up(seconds, since):
    """Ждёт свежий процесс (запущенный после since). False — не дождались или ответ нестандартный."""
    end = time.monotonic() + seconds
    while True:
        if fresh_process(since):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.5)


def wait_down(seconds):
    """Ждёт, пока прежний процесс перестанет отвечать (иначе kickstart «уже запущен» выдал бы старый процесс за новый)."""
    end = time.monotonic() + seconds
    while hello_ok(asyncio.run(request_socket("hello", timeout=1))):
        if time.monotonic() >= end:
            return False
        time.sleep(0.5)
    return True


def run_lock_key(args):
    """lock-key целиком: пересоздать запись под хранителя, перезапустить процесс и убедиться, что он поднялся без окна. 0 — поднялся."""
    try:
        lock_key()
    except BaseException as e:   # SystemExit, Ctrl-C на вопросе, неожиданный сбой Telethon — процесс не оставлять выгруженным
        if _STOPPED_FOR_KEY:  # lock-key остановил процесс ради проверки в Telegram и прервался — поднять, что есть
            try:
                restart_after_key_change(args)
            except BaseException:   # подъём тоже не удался — исходная причина не должна потеряться за его ошибкой
                if isinstance(e, SystemExit) and isinstance(e.code, str):
                    print(e.code, file=sys.stderr, flush=True)
                raise
        raise
    print("Запись пересоздана. Проверка: поднимаю процесс — хранитель должен прочитать ключ БЕЗ окна.", flush=True)
    launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    if not wait_down(10):
        print("Прежний процесс не остановился за 10 с: новая проверка невозможна. tg-readd stop, затем повторите.")
        return 1
    t0 = time.time()
    if cmd_kickstart(args) == 0 and wait_up(5, t0):
        cmd_status(args)
        print("Готово: процесс поднялся без окна — запись привязана к хранителю.")
        return 0
    print("Процесс не поднялся: см. tg-readd status и журнал. Если появилось окно с запросом пароля — «Отказать»: хранитель "
          "не в ACL (запись или partition list настроены неверно).")
    return 1


def show_ready(args, seconds=15):
    """Конец setup: только что запущенный процесс ещё подключается к Telegram, и «нет связи» в эту секунду — не беда, а ожидание.
    Всё в порядке — одна строка; связи так и нет, вход не принят, есть замечания, ответа нет — полный status."""
    end = time.monotonic() + seconds
    while True:
        reply = asyncio.run(request_socket("status"))
        st = reply.get("status") if isinstance(reply, dict) else None
        if not isinstance(st, dict):
            break
        accounts = st.get("accounts") if isinstance(st.get("accounts"), list) else []
        if not offline_lines(st, accounts if len(accounts) > 1 else []):
            if st.get("auth_lost") or any(isinstance(a, dict) and a.get("auth_lost") for a in accounts) or st.get("key_note") or install_notes():
                break
            print(f"Связь с Telegram есть. Аккаунты: {clean_text(st.get('account') or '', 400) or '—'}. Режим: {access_line(st.get('access'))}")
            return
        if time.monotonic() >= end:
            break
        time.sleep(0.5)
    cmd_status(args)


def cmd_setup(args):
    """Всё, что остаётся пользователю после установки, одной командой: загрузить агент; запись в Связке есть —
    привязать к хранителю (lock-key), нет — войти в Telegram (login; спросит, по QR-коду или по номеру); поднять процесс и сказать итог одной строкой.
    Любой сбой проверки (security, ответ процесса, время старта) — «не привязано / не поднялось», а не «всё хорошо»."""
    t0 = time.time()
    if cmd_activate(args, hint=False) != 0:
        return 1
    have = kc_exists() or kc_exists(SPARE)   # неизвестно (сбой security) — SystemExit: ни login, ни lock-key вслепую;
    # одна запасная (прерванная замена) — тоже lock-key: login с ней откажет
    if have and wait_up(8, t0):
        print("Вход в Telegram уже есть, ключ на месте.")
        if kc_exists(SPARE):
            print(f"Осталась запасная запись {SPARE} от прерванной замены: tg-readd lock-key спросит, какую оставить.")
        show_ready(args)
        ok = True
    elif have:
        print("В Связке есть запись tg-read, но хранитель её без окна не прочитал: привязываю (lock-key).", flush=True)
        ok = run_lock_key(args) == 0
    else:
        print("Входа в Telegram ещё не было.", flush=True)
        asyncio.run(cmd_login(argparse.Namespace(account=None, qr=True)))   # нет телефона — Enter под кодом: вход по номеру
        launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
        ok = wait_down(10)
        t1 = time.time()
        ok = ok and cmd_kickstart(args) == 0 and wait_up(5, t1)
        if ok:
            show_ready(args)
    print("ИТОГ: процесс tg-read поднялся без окна — готово." if ok else
          "ИТОГ: процесс не поднялся — см. tg-readd status и журнал; окно про ключ, если появится, — «Отказать».")
    return 0 if ok else 1


def main():
    p = argparse.ArgumentParser(description="Процесс tg-read: ключ сессии Telegram в памяти, проверка запросов «только чтение».")
    sub = p.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("serve", help="запускает хранитель (tg-keyguard) под launchd; вручную не используется")
    sv.add_argument("--guarded", action="store_true", required=True)
    sv.add_argument("--key-fd", type=int, required=True)
    sv.add_argument("--listen-fd", type=int, required=True)
    sv.add_argument("--supervised", action="store_true")
    sv.add_argument("--idle-hours", type=float, default=IDLE_HOURS,
                    help="остановиться после стольких часов без запросов (по умолчанию 0 — не останавливаться)")
    for name in ("status", "stop", "reset", "kickstart", "apply-access", "activate", "lock-key", "setup"):
        sub.add_parser(name)
    ac = sub.add_parser("access", help="режим доступа: показать или сменить (сменить может только человек)")
    ac.add_argument("mode", nargs="?", choices=("read", "write", "full"))
    ac.add_argument("--confirmed", action="store_true", help=argparse.SUPPRESS)  # вопрос уже задан — до sudo
    li = sub.add_parser("login", help="войти: первый аккаунт, ещё один (--account ИМЯ) или заново после отзыва сессии")
    li.add_argument("--account", help="имя аккаунта в tg-read (латиница, например work); без него — первый аккаунт")
    li.add_argument("--qr", action="store_true",
                    help="войти по QR-коду: сканировать телефоном, где аккаунт уже открыт (номер и код не нужны)")
    lo = sub.add_parser("logout", help="выйти из аккаунта (api_id и api_hash остаются) или --all — из всех и удалить запись")
    who = lo.add_mutually_exclusive_group()
    who.add_argument("--account", help="из какого аккаунта выйти (обязательно, если их несколько)")
    who.add_argument("--all", action="store_true", help="из всех аккаунтов и удалить запись целиком, с api_id и api_hash")
    args = p.parse_args()
    try:
        # Уже root и вопрос задан — пароль человек ввёл в sudo или в системном окне приложения TG-Read, а у окна терминала нет.
        # На Linux такого приложения нет: команду зовёт только sudo из терминала
        by_root = args.cmd == "access" and args.confirmed and os.geteuid() == 0 and not ACCESS_AS_ROOT
        if args.cmd in HUMAN_ONLY or args.cmd == "access" and args.mode and not by_root:
            require_terminal(args.cmd)
        if args.cmd == "serve":
            sys.exit(serve_main(args))
        elif args.cmd in ("login", "logout"):
            check_installed()
            entered = False
            try:
                asyncio.run(globals()[f"cmd_{args.cmd}"](args))
                entered = args.cmd == "login" and os.path.exists(PLIST_PATH)  # вход после logout --all: агент выгружен, а останавливать было нечего
            finally:  # процесс останавливался ради записи — поднять с новым списком аккаунтов (и после отказа)
                if _STOPPED_FOR_KEY or entered:  # отказ до остановки (нет терминала, неверное имя) процесс не трогает
                    restart_after_key_change(args)
        elif args.cmd == "lock-key":
            check_installed()
            if run_lock_key(args) != 0:
                sys.exit(1)
        elif args.cmd == "setup":
            check_installed()
            sys.exit(cmd_setup(args))
        else:
            sys.exit(globals()[f"cmd_{args.cmd.replace('-', '_')}"](args) or 0)
    except Refused as e:
        raise SystemExit(f"Остановлено защитой «только чтение»: {e}") from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
