# /// script
# requires-python = ">=3.11"
# dependencies = ["telethon==1.46.0"]
# ///
"""Тесты процесса tg-read (tg_readd.py) и связки «клиент tg_read.py → процесс» без сети и без Связки ключей.

    uv run --locked --script tests/test_tg_readd.py

Процесс поднимается в этом же интерпретаторе на настоящем Unix-сокете во временной папке, вместо Telegram — подставной
сервер. Печатает OK/FAIL по каждой проверке, код выхода 1 при любом FAIL.
"""

import argparse
import asyncio
import base64
import builtins
import contextlib
import faulthandler
import hashlib
import hmac
import importlib.util
import inspect
import io
import json
import os
import re
import socket
import stat
import struct
import sys
import tempfile
import time
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

faulthandler.dump_traceback_later(180, exit=True)  # зависание теста = трассировка и выход, а не вечное ожидание
ROOT = Path(__file__).resolve().parent.parent
# Сокеты процесса и его журнал. Путь короткий (у сокета Unix предел ~104 знака);
# другой каталог — переменной TG_TEST_TMPDIR (см. AGENTS.md, «Тесты»).
SHORT_TMP = os.environ.get("TG_TEST_TMPDIR") or os.path.expanduser("~/Library/Caches/tg-read-tests")
os.makedirs(SHORT_TMP, exist_ok=True)


def _work_tmp():
    """Каталог для тестов установщика: /tmp (группа wheel — её ждёт open_trusted_dir; git-репозитории). Песочница окна ассистента
    /tmp закрывает — тогда $TMPDIR. Другой — TG_TEST_WORKDIR."""
    if os.environ.get("TG_TEST_WORKDIR"):
        return os.environ["TG_TEST_WORKDIR"]
    try:
        os.rmdir(tempfile.mkdtemp(dir="/tmp"))
        return "/tmp"
    except OSError:
        return tempfile.gettempdir()


WORK_TMP = _work_tmp()


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / file)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if hasattr(mod, "_security"):
        mod._security = real_security_forbidden   # настоящая Связка из тестов — никогда (окно пароля у владельца)
    return mod


def real_security_forbidden(*args, **kwargs):
    raise AssertionError(f"тест дошёл до настоящего security {args[:1]} — подмени _security или kc_*")


tgd = load("tgd", "tg_readd.py")
tg = load("tg", "tg_read.py")
# Сессии в тестах — короткие заглушки («SESSION», «OLD»): StringSession их не разберёт. Адрес сервера сверяет настоящая
# session_on_telegram в своих проверках («сервер сессии»); остальным тестам её подменяем.
real_on_telegram = tgd.session_on_telegram
tgd.session_on_telegram = lambda session: True

from telethon import errors  # noqa: E402 — после загрузки модулей
from telethon.extensions import BinaryReader  # noqa: E402
from telethon.sessions import StringSession  # noqa: E402
from telethon.tl import functions, types  # noqa: E402

fails = 0
RUN = tempfile.mkdtemp(dir=SHORT_TMP)  # короткий путь: у сокетов Unix предел ~100 знаков
os.chmod(RUN, 0o700)
tgd.RUN_DIR, tg.RUN_DIR = RUN, RUN
tg.MAIN_FILE = os.path.join(RUN, "main-account")  # не настройка человека
tgd.LOG_DIR = tempfile.mkdtemp(dir=SHORT_TMP)  # журнал — временный: настоящий ~/Library/Logs/tg-read тесты не читают и не пишут
tg.SOCK_PATH = os.path.join(RUN, "tg-readd.sock")
tgd.MIN_INTERVAL = 0
tg.ReadOnlyClient.MIN_INTERVAL = 0
tg.CACHE_DIR = tgd.CACHE_DIR = os.path.join(tempfile.mkdtemp(), "cache")
real_notify, tgd.notify = tgd.notify, lambda text: None  # баннеры macOS в тестах не нужны
tgd.log.propagate = False  # журнал процесса в тестах не печатаем
tgd.log.addHandler(__import__("logging").NullHandler())


def exit_code(fn):
    try:
        fn()
    except SystemExit as e:
        return e.code
    return None


def check(name, ok):
    global fails
    fails += not ok
    print("OK  " if ok else "FAIL", name)


skipped = []


def _sp_run_ok(cmd):
    import subprocess as _s
    return _s.run(cmd, capture_output=True).returncode == 0


def skip(name, why):
    """Проверка не выполнена из-за среды (песочница окна ассистента), а не прошла: видно в выводе и в итоге."""
    skipped.append(name)
    print("SKIP", name, f"— {why}")


now = datetime.now(UTC)
SERVICE = tgd.TELEGRAM_SERVICE_CHAT
peer = types.InputPeerSelf()

# --- списки запросов: клиент и процесс не разошлись --------------------------------------------------------------

NEW_SETS = ("SCHEDULED", "CONTACTS", "BLOCKED", "ADMIN_LOG", "STATS", "PRIVACY", "CHATLIST", "QUICK", "MY_STICKERS", "PEER_STORIES", "SEND_AS")
check("наборы клиента (ALLOWED и под флагами) в сумме равны WIRE процесса — ничего лишнего и ничего не потеряно",
      (tg.ALLOWED | tg.TRANSCRIBE | tg.TAKEOUT | tg.DOWNLOAD | tg.FIND | tg.POSTS | tg.PROFILE | tg.PHONE
       | tg.STORIES | tg.GIFTS | tg.MEMBERS | tg.INVITE | tg.SIMILAR | tg.WHO | tg.FACTCHECK | tg.EMOJI
       | tg.STICKERS | tg.SAVED | tg.MENTIONS | set().union(*(getattr(tg, n) for n in NEW_SETS))
       | {n for n in tg.POSTS_TEXT if "(" not in n}) == tgd.WIRE)
check("profile: наборы PROFILE и PHONE у клиента и процесса совпадают", tg.PROFILE == tgd.PROFILE and tg.PHONE == tgd.PHONE)
check("наборы STORIES, GIFTS, MEMBERS, INVITE, SIMILAR, WHO, FACTCHECK, EMOJI, STICKERS, SAVED, MENTIONS и чтения 28.12.2026 у клиента и процесса совпадают",
      all(getattr(tg, n) == getattr(tgd, n) for n in ("STORIES", "GIFTS", "MEMBERS", "INVITE", "SIMILAR", "WHO",
                                                      "FACTCHECK", "EMOJI", "STICKERS", "SAVED", "MENTIONS", *NEW_SETS)))
client_sets = (tg.ALLOWED | tg.TRANSCRIBE | tg.TAKEOUT | tg.DOWNLOAD | tg.FIND | tg.POSTS | tg.POSTS_TEXT | tg.PROFILE
               | tg.PHONE | tg.STORIES | tg.GIFTS | tg.MEMBERS | tg.INVITE | tg.SIMILAR | tg.WHO | tg.FACTCHECK | tg.EMOJI
               | tg.STICKERS | tg.SAVED | tg.MENTIONS | set().union(*(getattr(tg, n) for n in NEW_SETS)))
never = {"contacts.ImportContactsRequest", "contacts.AddContactRequest", "contacts.DeleteContactsRequest",
         "contacts.BlockRequest", "contacts.UnblockRequest", "contacts.DeleteByPhonesRequest", "photos.UpdateProfilePhotoRequest",
         "photos.UploadProfilePhotoRequest", "photos.DeletePhotosRequest", "users.GetSavedMusicRequest",
         "users.GetSavedMusicByIDRequest", "messages.GetSponsoredMessagesRequest", "account.SetPrivacyRequest",
         "chatlists.JoinChatlistInviteRequest", "chatlists.JoinChatlistUpdatesRequest", "messages.SendScheduledMessagesRequest",
         "messages.DeleteScheduledMessagesRequest", "messages.SendQuickReplyMessagesRequest", "messages.EditQuickReplyShortcutRequest",
         "messages.SaveDefaultSendAsRequest", "messages.InstallStickerSetRequest", "messages.GetAllDraftsRequest",
         "messages.SendVoteRequest", "messages.ImportChatInviteRequest", "messages.HideChatJoinRequestRequest",
         "payments.ConvertStarGiftRequest", "payments.TransferStarGiftRequest", "payments.SaveStarGiftRequest",
         "messages.ReadSavedHistoryRequest", "messages.DeleteSavedHistoryRequest",
         "messages.ToggleSavedDialogPinRequest"}
NEVER = never  # имя never ниже занято функциями
check("правка контактов и фото, блокировка, музыка профиля, реклама, приватность, голос, вступление по ссылке и в папку, отправка "
      "отложенных и быстрых ответов, действия с подарками и Избранным — ни в WIRE, ни в наборах клиента", not (never & (tgd.WIRE | client_sets)))
check("из stories.* — только getPinnedStories, getStoriesByID и getPeerStories (ни readStories, ни incrementStoryViews, ни прочих)",
      {n for n in tgd.WIRE | client_sets if n.startswith("stories.")}
      == {"stories.GetPinnedStoriesRequest", "stories.GetStoriesByIDRequest", "stories.GetPeerStoriesRequest"})
check("из payments.* — только getSavedStarGifts (никаких покупок, переводов и действий с подарками)",
      {n for n in tgd.WIRE | client_sets if n.startswith("payments.")} == {"payments.GetSavedStarGiftsRequest"})
check("ALLOWED клиента и процесса совпадают", tg.ALLOWED == tgd.ALLOWED)
check("пути сокета у клиента и процесса совпадают",
      os.path.basename(tg.SOCK_PATH) == tgd.SOCK_NAME and tg.PROTO == tgd.PROTO)
check("ExportAuthorization/ImportAuthorization процессу по сокету не отправить: токены наружу не выходят",
      "auth.ExportAuthorizationRequest" not in tgd.WIRE and "auth.ImportAuthorizationRequest" not in tgd.WIRE)
check("ни LogOut, ни вход по сокету недоступны",
      not (tgd.WIRE & (tgd.LOGIN | tgd.LOGOUT)))


def history_request(p=peer):
    return functions.messages.GetHistoryRequest(
        peer=p, offset_id=0, offset_date=None, add_offset=0, limit=10, max_id=0, min_id=0, hash=0)


def search_request(p=peer, q="x"):
    return functions.messages.SearchRequest(
        peer=p, q=q, filter=types.InputMessagesFilterEmpty(), min_date=None, max_date=None, offset_id=0,
        add_offset=0, limit=10, max_id=0, min_id=0, hash=0)


def global_search():
    return functions.messages.SearchGlobalRequest(
        q="код", filter=types.InputMessagesFilterEmpty(), min_date=None, max_date=None, offset_rate=0,
        offset_peer=types.InputPeerEmpty(), offset_id=0, limit=10)


def dialogs_request():
    return functions.messages.GetDialogsRequest(
        offset_date=None, offset_id=0, offset_peer=types.InputPeerEmpty(), limit=10, hash=0)


def call_log(**kw):
    """Журнал звонков: поиск без чата с фильтром звонков."""
    return functions.messages.SearchRequest(**{
        "peer": types.InputPeerEmpty(), "q": "", "filter": types.InputMessagesFilterPhoneCalls(), "min_date": None, "max_date": None,
        "offset_id": 0, "add_offset": 0, "limit": 100, "max_id": 0, "min_id": 0, "hash": 0, **kw})


CHAN = types.InputChannel(1, 2)
# Чтение 28.12.2026: заготовки запросов — в typical, а с лишним полем — в отказах
READS = {
    "GetScheduledHistory": lambda **kw: functions.messages.GetScheduledHistoryRequest(**{"peer": types.InputPeerChannel(1, 2), "hash": 0, **kw}),
    "GetContacts": lambda **kw: functions.contacts.GetContactsRequest(**{"hash": 0, **kw}),
    "GetBlocked": lambda **kw: functions.contacts.GetBlockedRequest(**{"offset": 0, "limit": 100, **kw}),
    "GetAdminLog": lambda **kw: functions.channels.GetAdminLogRequest(**{
        "channel": CHAN, "q": "", "max_id": 2**40, "min_id": 0, "limit": 100,
        "events_filter": types.ChannelAdminLogEventsFilter(ban=True), **kw}),
    "GetBroadcastStats": lambda **kw: functions.stats.GetBroadcastStatsRequest(**{"channel": CHAN, **kw}),
    "GetMegagroupStats": lambda **kw: functions.stats.GetMegagroupStatsRequest(**{"channel": CHAN, **kw}),
    "GetMessageStats": lambda **kw: functions.stats.GetMessageStatsRequest(**{"channel": CHAN, "msg_id": 5, **kw}),
    "GetMessagePublicForwards": lambda **kw: functions.stats.GetMessagePublicForwardsRequest(**{
        "channel": CHAN, "msg_id": 5, "offset": "", "limit": 50, **kw}),
    "LoadAsyncGraph": lambda **kw: functions.stats.LoadAsyncGraphRequest(**{"token": "abc:1", **kw}),
    "GetPrivacy": lambda **kw: functions.account.GetPrivacyRequest(**{"key": types.InputPrivacyKeyStatusTimestamp(), **kw}),
    "CheckChatlistInvite": lambda **kw: functions.chatlists.CheckChatlistInviteRequest(**{"slug": "AbC_d-1", **kw}),
    "GetQuickReplies": lambda **kw: functions.messages.GetQuickRepliesRequest(**{"hash": 0, **kw}),
    "GetQuickReplyMessages": lambda **kw: functions.messages.GetQuickReplyMessagesRequest(**{"shortcut_id": 3, "hash": 0, **kw}),
    "GetAllStickers": lambda **kw: functions.messages.GetAllStickersRequest(**{"hash": 0, **kw}),
    "GetPeerStories": lambda **kw: functions.stories.GetPeerStoriesRequest(**{"peer": types.InputPeerUser(5, 6), **kw}),
    "GetSendAs": lambda **kw: functions.channels.GetSendAsRequest(**{"peer": types.InputPeerChannel(1, 2), **kw}),
    "Search (журнал звонков)": call_log,
}
file_loc = types.InputDocumentFileLocation(id=1, access_hash=1, file_reference=b"", thumb_size="")
typical = {
    "GetHistory": history_request(),
    "Search": search_request(),
    "SearchGlobal": global_search(),
    "GetDialogs": dialogs_request(),
    "GetMessages": functions.messages.GetMessagesRequest(id=[types.InputMessageID(5)]),
    "channels.GetMessages": functions.channels.GetMessagesRequest(
        channel=types.InputChannel(1, 2), id=[types.InputMessageID(5)]),
    "ResolveUsername": functions.contacts.ResolveUsernameRequest(username="telegram"),
    "GetUsers": functions.users.GetUsersRequest(id=[types.InputUserSelf()]),
    "GetFullChannel": functions.channels.GetFullChannelRequest(channel=types.InputChannel(1, 2)),
    "GetForumTopics": functions.messages.GetForumTopicsRequest(
        peer=types.InputPeerChannel(1, 2), offset_date=None, offset_id=0, offset_topic=0, limit=100),
    "GetDialogFilters": functions.messages.GetDialogFiltersRequest(),
    "GetReplies": functions.messages.GetRepliesRequest(
        peer=types.InputPeerChannel(1, 2), msg_id=1, offset_id=0, offset_date=None, add_offset=0, limit=10,
        max_id=0, min_id=0, hash=0),
    "GetRichMessage": functions.messages.GetRichMessageRequest(peer=types.InputPeerChannel(1, 2), id=5),
    "GetState": functions.updates.GetStateRequest(),
    "GetConfig": functions.help.GetConfigRequest(),
    "TranscribeAudio": functions.messages.TranscribeAudioRequest(peer=types.InputPeerChannel(1, 2), msg_id=5),
    "InitTakeout": functions.account.InitTakeoutSessionRequest(contacts=False, message_channels=True),
    "FinishTakeout": functions.account.FinishTakeoutSessionRequest(success=True),
    "GetFile": functions.upload.GetFileRequest(location=file_loc, offset=0, limit=4096),
    "contacts.Search": functions.contacts.SearchRequest(q="кофе", limit=20),
    "SearchPosts (хэштег)": functions.channels.SearchPostsRequest(
        offset_rate=0, offset_peer=types.InputPeerEmpty(), offset_id=0, limit=10, hashtag="x"),
    "SearchPosts (текст)": functions.channels.SearchPostsRequest(
        offset_rate=0, offset_peer=types.InputPeerEmpty(), offset_id=0, limit=10, query="кофе"),
    "CheckSearchPostsFlood": functions.channels.CheckSearchPostsFloodRequest(query="кофе"),
    "GetUserPhotos": functions.photos.GetUserPhotosRequest(user_id=types.InputUser(5, 6), offset=0, max_id=0, limit=20),
    "GetCommonChats": functions.messages.GetCommonChatsRequest(user_id=types.InputUser(5, 6), max_id=0, limit=100),
    "ResolvePhone": functions.contacts.ResolvePhoneRequest(phone="79991234567"),
    "GetFullUser (автор сообщения)": functions.users.GetFullUserRequest(
        id=types.InputUserFromMessage(types.InputPeerChannel(1, 2), 5, 9)),
    "GetPinnedStories": functions.stories.GetPinnedStoriesRequest(peer=types.InputPeerUser(5, 6), offset_id=0, limit=20),
    "GetStoriesByID": functions.stories.GetStoriesByIDRequest(peer=types.InputPeerChannel(1, 2), id=[1, 2]),
    "GetSavedStarGifts": functions.payments.GetSavedStarGiftsRequest(peer=types.InputPeerUser(5, 6), offset="", limit=50),
    "GetParticipants": functions.channels.GetParticipantsRequest(
        channel=types.InputChannel(1, 2), filter=types.ChannelParticipantsRecent(), offset=0, limit=200, hash=0),
    "CheckChatInvite": functions.messages.CheckChatInviteRequest(hash="AbCdEf"),
    "GetChannelRecommendations": functions.channels.GetChannelRecommendationsRequest(channel=types.InputChannel(1, 2)),
    "GetMessageReactionsList": functions.messages.GetMessageReactionsListRequest(
        peer=types.InputPeerChannel(1, 2), id=5, limit=100),
    "GetPollVotes": functions.messages.GetPollVotesRequest(peer=types.InputPeerChannel(1, 2), id=5, limit=50),
    "GetMessageReadParticipants": functions.messages.GetMessageReadParticipantsRequest(
        peer=types.InputPeerChat(20), msg_id=5),
    "GetOutboxReadDate": functions.messages.GetOutboxReadDateRequest(peer=types.InputPeerUser(5, 6), msg_id=5),
    "GetFactCheck": functions.messages.GetFactCheckRequest(peer=types.InputPeerChannel(1, 2), msg_id=[5, 6]),
    "GetCustomEmojiDocuments": functions.messages.GetCustomEmojiDocumentsRequest(document_id=[5, 777000]),
    "GetStickerSet": functions.messages.GetStickerSetRequest(
        stickerset=types.InputStickerSetID(id=5, access_hash=6), hash=0),
    "GetSavedDialogs": functions.messages.GetSavedDialogsRequest(
        offset_date=None, offset_id=0, offset_peer=types.InputPeerEmpty(), limit=100, hash=0),
    "GetSavedHistory": functions.messages.GetSavedHistoryRequest(
        peer=types.InputPeerUser(5, 6), offset_id=0, offset_date=None, add_offset=0, limit=100, max_id=0, min_id=0,
        hash=0),
    **{name: make() for name, make in READS.items()},
    "InvokeWithoutUpdates(Search)": functions.InvokeWithoutUpdatesRequest(search_request()),
    "InvokeWithoutUpdates(Takeout(Search))": functions.InvokeWithoutUpdatesRequest(
        functions.InvokeWithTakeoutRequest(7, search_request())),
}
roundtrip = {}
for name, request in typical.items():
    try:
        again = tgd.parse_request(bytes(request))
        roundtrip[name] = bytes(again) == bytes(request) and type(again) is type(request)
    except Exception as e:
        roundtrip[name] = f"{type(e).__name__}: {e}"
for name, ok in roundtrip.items():
    check(f"запрос туда-обратно (TL): {name}", ok is True)
    if ok is not True:
        print("   ", ok)
for name, request in typical.items():
    try:
        tgd.check_wire(request)
        ok = True
    except tgd.Refused as e:
        ok = str(e)
    check(f"процесс пропускает типичный запрос: {name}", ok is True)
    if ok is not True:
        print("   ", ok)

wire_classes = []
for name in sorted(tgd.WIRE | {"functions.InvokeWithoutUpdatesRequest"}):
    mod, cls = name.split(".", 1)
    wire_classes.append(getattr(functions, cls) if mod == "functions" else getattr(getattr(functions, mod), cls))
check("ответ каждого разрешённого запроса читается через tgread_object() — иначе encode_result его не повторит",
      all(" ".join(inspect.getsource(c.read_result).split()[3:]) == "return reader.tgread_object()"
          for c in wire_classes))

# --- проверки процесса: закрыто по умолчанию -------------------------------------------------------------------------

writes = {
    "SendMessage": functions.messages.SendMessageRequest(peer=peer, message="x"),
    "ReadHistory": functions.messages.ReadHistoryRequest(peer=peer, max_id=0),
    "ReadMentions": functions.messages.ReadMentionsRequest(peer=peer),
    "ReadReactions": functions.messages.ReadReactionsRequest(peer=peer),
    "GetMessagesViews": functions.messages.GetMessagesViewsRequest(peer=peer, id=[1], increment=False),
    "DeleteMessages": functions.messages.DeleteMessagesRequest(id=[1]),
    "JoinChannel": functions.channels.JoinChannelRequest(channel=types.InputChannelEmpty()),
    "GetMessagesViews(increment)": functions.messages.GetMessagesViewsRequest(peer=peer, id=[1], increment=True),
    "SendReaction": functions.messages.SendReactionRequest(peer=peer, msg_id=1),
    "LogOut": functions.auth.LogOutRequest(),
    "SendCode": functions.auth.SendCodeRequest(phone_number="+1", api_id=1, api_hash="x", settings=types.CodeSettings()),
    "ExportAuthorization": functions.auth.ExportAuthorizationRequest(dc_id=4),
    "ImportAuthorization": functions.auth.ImportAuthorizationRequest(id=1, bytes=b"x"),
    "GetCdnFile": functions.upload.GetCdnFileRequest(file_token=b"t", offset=0, limit=4096),
    "ReuploadCdnFile": functions.upload.ReuploadCdnFileRequest(file_token=b"t", request_token=b"r"),
    "SaveFilePart": functions.upload.SaveFilePartRequest(file_id=1, file_part=0, bytes=b"x"),
    "SaveBigFilePart": functions.upload.SaveBigFilePartRequest(file_id=1, file_part=0, file_total_parts=1, bytes=b"x"),
    "UploadMedia": functions.messages.UploadMediaRequest(peer=peer, media=types.InputMediaEmpty()),
    "InvokeWithLayer(GetHistory)": functions.InvokeWithLayerRequest(1, history_request()),
    "InvokeWithoutUpdates(SendMessage)": functions.InvokeWithoutUpdatesRequest(
        functions.messages.SendMessageRequest(peer=peer, message="x")),
    "InvokeWithTakeout(SendMessage)": functions.InvokeWithTakeoutRequest(
        1, functions.messages.SendMessageRequest(peer=peer, message="x")),
    "InvokeWithoutUpdates(InvokeWithTakeout(ReadHistory))": functions.InvokeWithoutUpdatesRequest(
        functions.InvokeWithTakeoutRequest(1, functions.messages.ReadHistoryRequest(peer=peer, max_id=0))),
    "обёртка внутри обёрток без конца": functions.InvokeWithoutUpdatesRequest(functions.InvokeWithoutUpdatesRequest(
        functions.InvokeWithoutUpdatesRequest(functions.InvokeWithoutUpdatesRequest(history_request())))),
    "stories.ReadStories (отметка «просмотрено»)": functions.stories.ReadStoriesRequest(peer=peer, max_id=5),
    "stories.IncrementStoryViews": functions.stories.IncrementStoryViewsRequest(peer=peer, id=[5]),
    "stories.GetAllStories": functions.stories.GetAllStoriesRequest(),
    "SetPrivacy": functions.account.SetPrivacyRequest(key=types.InputPrivacyKeyPhoneNumber(), rules=[]),
    "JoinChatlistInvite (добавить папку)": functions.chatlists.JoinChatlistInviteRequest(slug="AbC", peers=[]),
    "SendScheduledMessages": functions.messages.SendScheduledMessagesRequest(peer=peer, id=[1]),
    "ImportChatInvite (вступление по ссылке)": functions.messages.ImportChatInviteRequest(hash="AbCdEf"),
    "InstallStickerSet (добавить набор себе)": functions.messages.InstallStickerSetRequest(
        stickerset=types.InputStickerSetID(id=5, access_hash=6), archived=False),
    "SaveRecentSticker": functions.messages.SaveRecentStickerRequest(
        id=types.InputDocument(id=1, access_hash=1, file_reference=b""), unsave=False),
    "SendVote": functions.messages.SendVoteRequest(peer=peer, msg_id=1, options=[b"0"]),
    "не TLRequest": object(),
}
for name, request in writes.items():
    try:
        tgd.check_wire(request)
        ok = False
    except tgd.Refused:
        ok = True
    check(f"процесс отклоняет: {name}", ok)

# Поля читающих запросов — закрытым списком: лишнее или чужое значение — отказ, и самого значения в отказе нет
extra_fields = {
    "GetScheduledHistory": [{"hash": 5}], "GetContacts": [{"hash": 5}], "GetQuickReplies": [{"hash": 5}], "GetAllStickers": [{"hash": 5}],
    "GetBlocked": [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"my_stories_from": True}],
    "GetAdminLog": [{"q": "секрет"}, {"min_id": 1}, {"max_id": -1}, {"limit": 101}, {"admins": [types.InputUser(5, 6)]}, {"channel": types.InputChannelEmpty()}],
    "GetBroadcastStats": [{"dark": True}, {"channel": types.InputChannelEmpty()}], "GetMegagroupStats": [{"dark": True}],
    "GetMessageStats": [{"dark": True}, {"msg_id": -1}],
    "GetMessagePublicForwards": [{"offset": "а"}, {"offset": "x" * 513}, {"limit": 101}, {"msg_id": -5}],
    "LoadAsyncGraph": [{"x": 5}, {"token": ""}, {"token": "a\nb"}], "GetPrivacy": [{"key": types.InputPeerSelf()}],
    "CheckChatlistInvite": [{"slug": ""}, {"slug": "a/b"}, {"slug": "x" * 65}],
    "GetQuickReplyMessages": [{"hash": 5}, {"id": [1]}, {"shortcut_id": -1}], "GetPeerStories": [{"peer": types.InputPeerEmpty()}],
    "GetSendAs": [{"for_paid_reactions": True}, {"for_live_stories": True}, {"peer": types.InputPeerEmpty()}],
    "Search (журнал звонков)": [{"q": "секрет"}, {"from_id": types.InputPeerUser(5, 6)}, {"min_date": now}, {"limit": 0}, {"limit": 101}, {"hash": 5},
                                {"max_id": 5}, {"min_id": 5}, {"add_offset": -1}, {"top_msg_id": 5}, {"saved_peer_id": types.InputPeerSelf()},
                                {"filter": types.InputMessagesFilterEmpty()}, {"filter": types.InputMessagesFilterUrl()}],
}
check("лишние поля проверены у каждого нового запроса", set(extra_fields) == set(READS)
      and {tgd.request_name(make()) for n, make in READS.items() if "Search" not in n} == set(tgd.READ_FIELDS))
for name, cases in extra_fields.items():
    passed = []
    for kw in cases:
        for wrap in (lambda q: q, functions.InvokeWithoutUpdatesRequest):
            try:
                tgd.check_wire(wrap(READS[name](**kw)))
                passed.append(kw)
            except tgd.Refused as e:
                if "секрет" in str(e):
                    passed.append(str(e))
    check(f"лишнее поле — отказ: {name}", not passed)
    if passed:
        print("   ", passed)

paid = [functions.channels.SearchPostsRequest(offset_rate=0, offset_peer=types.InputPeerEmpty(), offset_id=0, limit=10,
                                              allow_paid_stars=50, **kw) for kw in ({"query": "кофе"}, {"hashtag": "x"})]
for r in paid:
    for wrapped in (r, functions.InvokeWithoutUpdatesRequest(r),
                    functions.InvokeWithoutUpdatesRequest(functions.InvokeWithTakeoutRequest(1, r))):
        try:
            tgd.check_wire(wrapped)
            ok = False
        except tgd.Refused as e:
            ok = "звёзд" in str(e)
        check("процесс: allow_paid_stars — отказ всегда (и в обёртках)", ok)
cdn = functions.upload.GetFileRequest(location=file_loc, offset=0, limit=4096, cdn_supported=True)
try:
    tgd.check_wire(cdn)
    ok = False
except tgd.Refused:
    ok = True
check("процесс: GetFile с cdn_supported — отказ", ok)
star_params = []
for c in wire_classes:
    star_params += [f"{c.__name__}.{p}" for p in inspect.signature(c.__init__).parameters
                    if any(w in p.lower() for w in ("star", "paid", "price", "pay"))]
check("среди запросов процесса платить может только SearchPosts, и allow_paid_stars у него закрыт",
      star_params == ["GetSendAsRequest.for_paid_reactions", "SearchPostsRequest.allow_paid_stars"])  # первое — вид списка, закрыт READ_FIELDS

# --- служебный чат 777000: запрос -------------------------------------------------------------------------------------

service_refs = {
    "InputPeerUser": history_request(types.InputPeerUser(SERVICE, 0)),
    "Search по 777000": search_request(types.InputPeerUser(SERVICE, 123)),
    "в обёртках": functions.InvokeWithoutUpdatesRequest(functions.InvokeWithTakeoutRequest(
        1, history_request(types.InputPeerUser(SERVICE, 0)))),
    "GetUsers": functions.users.GetUsersRequest(id=[types.InputUserSelf(), types.InputUser(SERVICE, 0)]),
    "GetFullUser": functions.users.GetFullUserRequest(id=types.InputUser(SERVICE, 5)),
    "через сообщение": history_request(types.InputPeerUserFromMessage(peer=peer, msg_id=1, user_id=SERVICE)),
    "GetPeerDialogs": functions.messages.GetPeerDialogsRequest(peers=[types.InputDialogPeer(
        types.InputPeerUser(SERVICE, 0))]),
    "GetUserPhotos": functions.photos.GetUserPhotosRequest(user_id=types.InputUser(SERVICE, 0), offset=0, max_id=0,
                                                          limit=20),
    "GetCommonChats": functions.messages.GetCommonChatsRequest(user_id=types.InputUser(SERVICE, 0), max_id=0, limit=100),
    "GetFullUser автора сообщения": functions.users.GetFullUserRequest(
        id=types.InputUserFromMessage(types.InputPeerChannel(1, 2), 5, SERVICE)),
    "GetPinnedStories": functions.stories.GetPinnedStoriesRequest(peer=types.InputPeerUser(SERVICE, 0), offset_id=0,
                                                                  limit=20),
    "GetStoriesByID": functions.stories.GetStoriesByIDRequest(peer=types.InputPeerUser(SERVICE, 0), id=[1]),
    "GetSavedStarGifts": functions.payments.GetSavedStarGiftsRequest(peer=types.InputPeerUser(SERVICE, 0), offset="",
                                                                    limit=50),
    "GetMessageReactionsList": functions.messages.GetMessageReactionsListRequest(
        peer=types.InputPeerUser(SERVICE, 0), id=1, limit=100),
    "GetPollVotes": functions.messages.GetPollVotesRequest(peer=types.InputPeerUser(SERVICE, 0), id=1, limit=50),
    **{name: READS[name](peer=types.InputPeerUser(SERVICE, 0)) for name in ("GetScheduledHistory", "GetPeerStories", "GetSendAs", "Search (журнал звонков)")},
    "GetAdminLog по админу 777000": READS["GetAdminLog"](admins=[types.InputUser(SERVICE, 0)]),
    "GetMessageReadParticipants": functions.messages.GetMessageReadParticipantsRequest(
        peer=types.InputPeerUser(SERVICE, 0), msg_id=1),
    "GetOutboxReadDate": functions.messages.GetOutboxReadDateRequest(peer=types.InputPeerUser(SERVICE, 0), msg_id=1),
    "GetFactCheck": functions.messages.GetFactCheckRequest(peer=types.InputPeerUser(SERVICE, 0), msg_id=[1]),
    "GetSavedHistory (раздел Избранного «Telegram»)": functions.messages.GetSavedHistoryRequest(
        peer=types.InputPeerUser(SERVICE, 0), offset_id=0, offset_date=None, add_offset=0, limit=100, max_id=0, min_id=0,
        hash=0),
    "GetSavedDialogs с offset_peer 777000": functions.messages.GetSavedDialogsRequest(
        offset_date=None, offset_id=0, offset_peer=types.InputPeerUser(SERVICE, 0), limit=100, hash=0),
    "ответы на пост": functions.messages.GetRepliesRequest(
        peer=types.InputPeerUser(SERVICE, 0), msg_id=1, offset_id=0, offset_date=None, add_offset=0, limit=1,
        max_id=0, min_id=0, hash=0),
}
for name, request in service_refs.items():
    try:
        tgd.check_wire(request)
        ok = False
    except tgd.Refused as e:
        ok = "777000" in str(e)
    check(f"запрос к служебному чату 777000 отклоняется: {name}", ok)
check("запрос к другому пользователю проходит",
      tgd.check_wire(history_request(types.InputPeerUser(SERVICE + 1, 0))) is not None)

# --- служебный чат 777000: вырезание из ответов -----------------------------------------------------------------------


def msg(i, user, text="x", **kw):
    return types.Message(id=i, peer_id=types.PeerUser(user), date=now, message=text, **kw)


def dialog(user, top):
    return types.Dialog(peer=types.PeerUser(user), top_message=top, read_inbox_max_id=0, read_outbox_max_id=0,
                        unread_count=1, unread_mentions_count=0, unread_reactions_count=0, unread_poll_votes_count=0,
                        notify_settings=types.PeerNotifySettings())


code_msg = msg(900, SERVICE, "Код входа: 12345. Никому не говорите")
chat_users = [types.User(id=SERVICE, first_name="Telegram"), types.User(id=5, first_name="Вася")]


def scrubbed(result):
    stats = {}
    return tgd.scrub(result, stats), stats.get("cut", 0)


def leaks(result):
    return b"12345" in tgd.encode_result(result) or b"\xd0\x9a\xd0\xbe\xd0\xb4 \xd0\xb2\xd1\x85\xd0\xbe\xd0\xb4\xd0\xb0" in tgd.encode_result(result)


res, cut = scrubbed(types.messages.Dialogs(
    dialogs=[dialog(SERVICE, 900), dialog(5, 7)], messages=[code_msg, msg(7, 5, "привет")], chats=[], users=chat_users))
check("getDialogs: у диалога 777000 убраны сообщение и счётчики (диалог остаётся, чтобы не сбить листание), остальное цело",
      [(d.peer.user_id, d.top_message, d.unread_count) for d in res.dialogs] == [(SERVICE, 0, 0), (5, 7, 1)]
      and [m.id for m in res.messages] == [7] and cut == 2 and not leaks(res))
res, cut = scrubbed(types.messages.DialogsSlice(
    dialogs=[dialog(SERVICE, 900)], messages=[code_msg], chats=[], users=[], count=1))
check("getDialogs (страница из одного служебного диалога): длина страницы прежняя, сообщений нет",
      len(res.dialogs) == 1 and res.dialogs[0].top_message == 0 and res.messages == [])
res, cut = scrubbed(types.messages.PeerDialogs(
    dialogs=[dialog(SERVICE, 900)], messages=[code_msg], chats=[], users=[], state=types.updates.State(1, 1, 1, 1, 1)))
check("getPeerDialogs: то же", len(res.dialogs) == 1 and res.messages == [] and not leaks(res))
res, cut = scrubbed(types.messages.Messages(topics=[], messages=[msg(1, 5, "а"), code_msg, msg(2, 5, "б")], chats=[], users=[]))
check("getHistory/getMessages: сообщения 777000 вырезаны из списка", [m.id for m in res.messages] == [1, 2] and cut == 1)
res, cut = scrubbed(types.messages.MessagesSlice(topics=[],
    messages=[code_msg, types.MessageService(id=901, peer_id=types.PeerUser(SERVICE), date=now,
                                             action=types.MessageActionHistoryClear())],
    chats=[], users=[], count=2))
check("search/searchGlobal: и обычные, и служебные сообщения 777000 вырезаны", res.messages == [] and cut == 2)
res, cut = scrubbed(types.messages.ChannelMessages(topics=[],
    pts=1, count=1, messages=[code_msg, msg(3, 5)], chats=[], users=[]))
check("ChannelMessages — так же", [m.id for m in res.messages] == [3])
res, cut = scrubbed(types.updates.Difference(
    new_messages=[code_msg, msg(4, 5)], new_encrypted_messages=[],
    other_updates=[types.UpdateNewMessage(message=code_msg, pts=1, pts_count=1),
                   types.UpdateNewMessage(message=msg(4, 5), pts=2, pts_count=1),
                   types.UpdateEditMessage(message=code_msg, pts=3, pts_count=1)],
    chats=[], users=[], state=types.updates.State(1, 1, 1, 1, 1)))
check("getDifference: новые сообщения и обновления про 777000 вырезаны",
      [m.id for m in res.new_messages] == [4] and len(res.other_updates) == 1 and not leaks(res))
res, cut = scrubbed(types.messages.DiscussionMessage(messages=[code_msg, msg(8, 5)], max_id=1, read_inbox_max_id=1,
                                                     read_outbox_max_id=1, unread_count=0, chats=[], users=[]))
check("вложенные списки сообщений тоже чистятся", [m.id for m in res.messages] == [8])
res = types.messages.Messages(topics=[], messages=[msg(1, 5)], chats=[], users=[])
res.one = code_msg  # одиночное сообщение внутри объекта — заменяется пустым
scrubbed(res)
check("одиночное сообщение 777000 внутри объекта заменяется пустым", isinstance(res.one, types.MessageEmpty))
res, cut = scrubbed([types.User(id=SERVICE, first_name="Telegram")])
check("пользователь Telegram (без сообщений) остаётся: это имя, а не переписка", len(res) == 1 and cut == 0)
res, cut = scrubbed(types.messages.Messages(topics=[], messages=[msg(1, 5), msg(2, 6)], chats=[], users=[]))
check("чужие сообщения не трогаются", len(res.messages) == 2 and cut == 0)
check("сообщение, где from_id — 777000, тоже вырезается", scrubbed(types.messages.Messages(topics=[],
    messages=[msg(1, 5, from_id=types.PeerUser(SERVICE))], chats=[], users=[]))[1] == 1)

res, cut = scrubbed(types.messages.Messages(topics=[], messages=[
    msg(1, 5, "переслано", fwd_from=types.MessageFwdHeader(date=now, from_id=types.PeerUser(SERVICE))),
    msg(2, 5, "переслано от другого", fwd_from=types.MessageFwdHeader(date=now, from_id=types.PeerUser(9)))],
    chats=[], users=[]))
check("копия сообщения Telegram, пересланная в другой чат, вырезается; чужие пересылки остаются",
      [m.id for m in res.messages] == [2])
res, cut = scrubbed(types.updates.Difference(new_messages=[], new_encrypted_messages=[], other_updates=[
    types.UpdateServiceNotification(type="x", message="Login code: 1", media=types.MessageMediaEmpty(), entities=[])],
    chats=[], users=[], state=types.updates.State(1, 1, 1, 1, 1)))
check("UpdateServiceNotification (текст от Telegram) вырезается", res.other_updates == [])
# --- 777000 в ответах чтения 28.12.2026: через сам процесс (Daemon.call), как у клиента
tg_user = types.User(id=SERVICE, first_name="Telegram", phone="42777")
both = [tg_user, types.User(id=5, first_name="Вася")]
from_service = msg(11, 5, "Код входа: 12345", fwd_from=types.MessageFwdHeader(date=now, from_id=types.PeerUser(SERVICE)))


def event(i, user, action):
    return types.ChannelAdminLogEvent(id=i, date=now, user_id=user, action=action)


def banned(user, by=5):
    return types.ChannelParticipantBanned(peer=types.PeerUser(user), kicked_by=by, date=now, banned_rights=types.ChatBannedRights(until_date=now))


def active(i, **kw):
    return types.StoryItem(id=i, date=now, expire_date=now, media=types.MessageMediaEmpty(), **kw)


def graph():
    return types.StatsGraph(json=types.DataJSON("{}"))


NO_STATS = {"period": types.StatsDateRangeDays(now, now), **{k: types.StatsAbsValueAndPrev(1, 1) for k in ("members", "messages", "viewers", "posters")},
            **{k: graph() for k in inspect.signature(types.stats.MegagroupStats.__init__).parameters if k.endswith("_graph")}}
service_answers = {  # имя: (ответ Telegram, что должно остаться)
    "GetScheduledHistory": (types.messages.Messages(topics=[], messages=[code_msg, from_service, msg(12, 5)], chats=[], users=both),
                            lambda o: [m.id for m in o.messages] == [12]),
    "GetContacts": (types.contacts.Contacts(contacts=[types.Contact(SERVICE, False), types.Contact(5, True)], saved_count=0, users=both),
                    lambda o: [c.user_id for c in o.contacts] == [5]),
    "GetBlocked": (types.contacts.Blocked(blocked=[types.PeerBlocked(types.PeerUser(SERVICE), now), types.PeerBlocked(types.PeerUser(5), now)],
                                          chats=[], users=both), lambda o: [b.peer_id.user_id for b in o.blocked] == [5]),
    "GetAdminLog": (types.channels.AdminLogResults(events=[
        event(1, SERVICE, types.ChannelAdminLogEventActionParticipantJoin()), event(2, 5, types.ChannelAdminLogEventActionDeleteMessage(from_service)),
        event(3, 5, types.ChannelAdminLogEventActionEditMessage(prev_message=from_service, new_message=msg(11, 5, "x"))),
        event(4, 5, types.ChannelAdminLogEventActionUpdatePinned(from_service)),
        event(5, 5, types.ChannelAdminLogEventActionParticipantInvite(types.ChannelParticipant(user_id=SERVICE, date=now))),
        event(6, 5, types.ChannelAdminLogEventActionParticipantToggleBan(banned(SERVICE), banned(SERVICE))),
        event(7, 5, types.ChannelAdminLogEventActionChangeTitle("а", "б"))], chats=[], users=both), lambda o: [e.id for e in o.events] == [7]),
    "GetMegagroupStats": (types.stats.MegagroupStats(
        **NO_STATS, top_posters=[types.StatsGroupTopPoster(SERVICE, 1, 1), types.StatsGroupTopPoster(5, 1, 1)],
        top_admins=[types.StatsGroupTopAdmin(SERVICE, 1, 1, 1)], top_inviters=[types.StatsGroupTopInviter(SERVICE, 1)], users=both),
        lambda o: [t.user_id for t in o.top_posters] == [5] and o.top_admins == o.top_inviters == []),
    "GetMessagePublicForwards": (types.stats.PublicForwards(count=3, forwards=[
        types.PublicForwardMessage(from_service), types.PublicForwardStory(types.PeerUser(SERVICE), active(1)), types.PublicForwardMessage(msg(13, 5))],
        chats=[], users=both), lambda o: [f.message.id for f in o.forwards] == [13]),
    "GetPrivacy": (types.account.PrivacyRules(rules=[types.PrivacyValueAllowUsers([SERVICE, 5])], chats=[], users=both),
                   lambda o: o.rules[0].users == [5]),
    "CheckChatlistInvite": (types.chatlists.ChatlistInvite(title=types.TextWithEntities("Папка", []), peers=[
        types.PeerUser(SERVICE), types.PeerChannel(1)], chats=[], users=both), lambda o: [type(p) for p in o.peers] == [types.PeerChannel]),
    "GetQuickReplies": (types.messages.QuickReplies(quick_replies=[types.QuickReply(1, "код", 11, 1)], messages=[from_service, msg(14, 5)], chats=[],
                                                    users=both), lambda o: [m.id for m in o.messages] == [14]),
    "GetQuickReplyMessages": (types.messages.Messages(topics=[], messages=[from_service], chats=[], users=both), lambda o: o.messages == []),
    "GetPeerStories": (types.stories.PeerStories(stories=types.PeerStories(peer=types.PeerUser(5), stories=[
        active(1, from_id=types.PeerUser(SERVICE)), active(2, fwd_from=types.StoryFwdHeader(from_=types.PeerUser(SERVICE))), active(3)]), chats=[], users=both),
        lambda o: [x.id for x in o.stories.stories] == [3]),
    "GetSendAs": (types.channels.SendAsPeers(peers=[types.SendAsPeer(types.PeerUser(SERVICE)), types.SendAsPeer(types.PeerUser(5))], chats=[], users=both),
                  lambda o: [x.peer.user_id for x in o.peers] == [5]),
    "Search (журнал звонков)": (types.messages.Messages(topics=[], messages=[
        types.MessageService(id=1, peer_id=types.PeerUser(u), date=now, action=types.MessageActionPhoneCall(call_id=1)) for u in (SERVICE, 5)],
        chats=[], users=both), lambda o: [m.peer_id.user_id for m in o.messages] == [5]),
    "GetParticipants (исключённые)": (types.channels.ChannelParticipants(count=2, participants=[banned(SERVICE), banned(5)], chats=[], users=both),
                                      lambda o: [x.peer.user_id for x in o.participants] == [5]),
}
SERVICE_BYTES = struct.pack("<q", SERVICE)


class AnswerBackend:
    """Отдаёт заданный ответ; dc — на какой DC ушёл запрос."""

    def __init__(self, answer):
        self.answer, self.dcs, self.is_up = answer, [], True

    def dc(self):
        return 2, "149.154.167.51", 443

    def connected(self):
        return True

    async def send(self, request, dc=None):
        self.dcs.append(dc)
        return self.answer


def through_daemon(request, answer, dc=None):
    """(ответ процесса, что получил клиент, DC)"""
    b = AnswerBackend(answer)
    d = tgd.Daemon(b, run_dir=tempfile.mkdtemp(), idle_hours=0)
    d.ready_at = d.last_ok = time.time()
    message = {"id": 1, "op": "call", "req": base64.b64encode(bytes(request)).decode(), **({"dc": dc} if dc is not None else {})}
    reply = asyncio.run(d.call(message))
    got = request.read_result(BinaryReader(base64.b64decode(reply["ok"]))) if "ok" in reply else None
    return reply, got, b.dcs


NO_PEOPLE = {"GetBroadcastStats", "GetMessageStats", "LoadAsyncGraph", "GetAllStickers"}  # в этих ответах людей и сообщений нет
check("777000: проверен ответ каждого нового запроса", set(service_answers) - {"GetParticipants (исключённые)"} == set(READS) - NO_PEOPLE)
for name, (answer, left) in service_answers.items():
    request = READS[name]() if name in READS else functions.channels.GetParticipantsRequest(
        channel=CHAN, filter=types.ChannelParticipantsKicked(q=""), offset=0, limit=100, hash=0)
    reply, got, _ = through_daemon(request, answer)
    raw = base64.b64decode(reply.get("ok", ""))
    check(f"777000 вырезан из ответа, остальное цело: {name}", got is not None and left(got) and SERVICE_BYTES not in raw and not leaks(got)
          and [u.id for u in got.users] == [5])
    if got is None:
        print("   ", reply)
own = [event(i, 5, types.ChannelAdminLogEventActionChangeTitle("а", "б")) for i in (8, 9)]
cut = [event(i, SERVICE, types.ChannelAdminLogEventActionParticipantJoin()) for i in (1, 2)]


def log_reply(events, limit=100):
    reply, got, _ = through_daemon(READS["GetAdminLog"](limit=limit), types.channels.AdminLogResults(events=list(events), chats=[], users=[]))
    return {k: v for k, v in reply.items() if k != "ok"}, len(got.events)


check("журнал админов: у короткой страницы метка одна и та же, вырезано ли что-то; счёта вырезанного нет; пустая и полная — без метки",
      log_reply(own) == log_reply([*own, *cut]) == log_reply([*own, cut[0]]) == ({"partial": True}, 2)
      and log_reply(cut) == log_reply(cut[:1]) == ({"partial": True}, 0) and log_reply([]) == ({}, 0) and log_reply(own, 2) == ({}, 2))
reply, got, dcs = through_daemon(READS["GetBroadcastStats"](), graph(), dc=4)
check("статистика: запрос уходит на указанный DC", dcs == [4] and got is not None)
for name in ("GetAdminLog", "GetContacts", "GetPeerStories"):
    reply, got, dcs = through_daemon(READS[name](), graph(), dc=4)
    check(f"другой DC — только скачивание и статистика: {name} — отказ", got is None and dcs == [])

try:
    tgd.parse_request(struct.pack("<I", 0x3072CFA1) + b"\x04abcd\x00\x00\x00")
    ok = False
except tgd.Refused:
    ok = True
check("сжатый запрос (GzipPacked, «бомба» в памяти) отклоняется до разбора", ok)

# --- сериализация ответов -----------------------------------------------------------------------------------------------

samples = {
    "Dialogs": (dialogs_request(), types.messages.Dialogs(
        dialogs=[dialog(5, 7)], messages=[msg(7, 5, "привет")], chats=[], users=chat_users)),
    "список пользователей": (typical["GetUsers"], [types.User(id=5, first_name="Вася")]),
    "bool": (typical["FinishTakeout"], True),
    "bool False": (typical["FinishTakeout"], False),
    "Messages": (typical["GetHistory"], types.messages.Messages(topics=[], messages=[msg(7, 5, "привет")], chats=[], users=[])),
    "файл": (typical["GetFile"], types.upload.File(type=types.storage.FileUnknown(), mtime=1, bytes=bytes(range(256)) * 40)),
    "обёртка": (typical["InvokeWithoutUpdates(Search)"], types.messages.Messages(topics=[], messages=[], chats=[], users=[])),
}
for name, (request, result) in samples.items():
    raw = tgd.encode_result(result)
    again = request.read_result(BinaryReader(raw))
    # Флаги, которых не было в объекте, при чтении становятся False вместо None; важно, что повтор даёт те же байты
    same = tgd.encode_result(again) == raw and type(again) is type(result) and (
        len(again) == len(result) if isinstance(result, list) else True)
    check(f"ответ туда-обратно: {name}", same)
try:
    tgd.encode_result("строка")
    ok = False
except TypeError:
    ok = True
check("ответ неизвестного типа не передаётся", ok)
try:
    tgd.parse_request(bytes(history_request()) + b"\0\0\0\0")
    ok = False
except tgd.Refused:
    ok = True
check("запрос с лишними байтами отклоняется", ok)
try:
    tgd.parse_request(b"\x01\x02\x03\x04\x05\x06\x07\x08")
    ok = False
except Exception:
    ok = True
check("запрос с неизвестным конструктором не разбирается", ok)

# --- ошибки Telegram: текст запоминается, класс на клиенте тот же ----------------------------------------------------

tgd._patch_error_capture()
from telethon.client import telegrambaseclient  # noqa: E402
from telethon.crypto import AuthKey  # noqa: E402
from telethon.network import mtprotosender  # noqa: E402

tgd.CONNECT_GAP = 0  # очередь подключений проверяется отдельно (gate_order)

raw_errors = {
    "FLOOD_WAIT_7": errors.FloodWaitError, "FLOOD_PREMIUM_WAIT_30": errors.FloodPremiumWaitError,
    "CHANNEL_PRIVATE": errors.ChannelPrivateError, "FILE_MIGRATE_4": errors.FileMigrateError,
    "SOMETHING_NEW": errors.BadRequestError,
}
for text, cls in raw_errors.items():
    e = mtprotosender.rpc_message_to_error(types.RpcError(420 if "FLOOD" in text else 400, text), history_request())
    back = errors.rpc_message_to_error(types.RpcError(*tgd.rpc_raw(e)), history_request())
    check(f"ошибка {text}: тот же класс на клиенте", type(back) is cls and type(e) is cls
          and getattr(back, "seconds", 0) == getattr(e, "seconds", 0))
check("секунды паузы доходят", errors.rpc_message_to_error(types.RpcError(
    *tgd.rpc_raw(mtprotosender.rpc_message_to_error(types.RpcError(420, "FLOOD_WAIT_7"), history_request()))),
    history_request()).seconds == 7)
check("без запомненного текста ошибка собирается из класса",
      tgd.rpc_raw(errors.FloodWaitError(None, capture=9)) == (420, "FLOOD_WAIT_9"))

# --- устойчивость (сбой 18.10): отзыв сессии отдельно от обрыва, переподключение, status, kickstart --------------------------
# Клиент и процесс — на socketpair: без bind, поэтому раздел идёт и там, где песочница не даёт создать Unix-сокет.
import logging  # noqa: E402

from telethon.errors import AuthKeyNotFound  # noqa: E402


class AsyncioCatch(logging.Handler):
    """Сообщения asyncio (в том числе «Task exception was never retrieved») — в список, а не в stderr."""

    def __init__(self):
        super().__init__()
        self.seen = []

    def emit(self, record):
        self.seen.append(record.getMessage()[:300])


@contextlib.asynccontextmanager
async def paired(side):
    """Одно соединение клиент ↔ сторона процесса (side(reader, writer)) через socketpair, вместо сокета в папке."""
    a, b = socket.socketpair()
    task = asyncio.ensure_future(_side(side, a))
    real_open = asyncio.open_unix_connection

    async def fake_open(path, limit=None, **kw):
        return await asyncio.open_connection(sock=b, limit=limit or 2 ** 16)

    asyncio.open_unix_connection = fake_open
    try:
        yield
    finally:
        asyncio.open_unix_connection = real_open
        b.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(task, 5)


async def _side(side, sock):
    reader, writer = await asyncio.open_connection(sock=sock, limit=tgd.MAX_REQUEST)
    await side(reader, writer)


def hello_then_close(reader, writer):
    """Процесс, который ответил hello и остановился посреди первого запроса (18.10, 20:49)."""
    async def run():
        while True:
            line = await reader.readline()
            if not line:
                break
            m = json.loads(line)
            if m["op"] != "hello":
                writer.close()
                break
            writer.write(json.dumps({"id": m["id"], "proto": tgd.PROTO, "dc": 2, "ip": "1.1.1.1", "port": 443}).encode() + b"\n")
            await writer.drain()
    return run()


async def unknown_reply(telethon):
    """Ошибка клиента на ответ с незнакомым типом; telethon — версия, которую назвала служба (None — прежняя служба)."""
    async def serve(reader, writer):
        while line := await reader.readline():
            m = json.loads(line)
            reply = ({"proto": tgd.PROTO, "dc": 2, "ip": "1.1.1.1", "port": 443, **({"telethon": telethon} if telethon else {})}
                     if m["op"] == "hello" else {"ok": base64.b64encode(b"\x01\x02\x03\x04" * 4).decode()})
            writer.write(json.dumps({"id": m["id"], **reply}).encode() + b"\n")
            await writer.drain()
    async with paired(serve):
        client = tg.make_client()
        try:
            await client.connect()
            await client(functions.updates.GetStateRequest())
        except Exception as e:
            return type(e).__name__, str(e)
        finally:
            await client.disconnect()
    return "", ""


_old, _same, _new = (asyncio.run(unknown_reply(v)) for v in (None, tg.__version__, "9.9"))
check("разные версии Telethon: прежняя служба и служба другой версии — «обновите её», а не TypeNotFoundError; версия та же — ошибка как есть",
      _old[0] == _new[0] == "OtherVersion" and "служба tg-read другой версии: обновите её" in _old[1] and "tg-readd-update" in _old[1]
      and _same[0] == "TypeNotFoundError")


async def daemondown_batch():
    catch = AsyncioCatch()
    logging.getLogger("asyncio").addHandler(catch)
    try:
        async with paired(hello_then_close):
            client = tg.make_client()
            await client.connect()
            try:
                await client([functions.updates.GetStateRequest(), functions.updates.GetStateRequest()])
                got = None
            except tg.DaemonDown as e:
                got = str(e)
            finally:
                await client.disconnect()
        import gc
        gc.collect()
        await asyncio.sleep(0)
    finally:
        logging.getLogger("asyncio").removeHandler(catch)
    return got, catch.seen


got, seen = asyncio.run(daemondown_batch())
check("п. 4: пакет запросов, процесс закрыл соединение — DaemonDown одной строкой, без «Task exception was never retrieved»",
      got and "закрыл соединение" in got and not any("never retrieved" in s for s in seen))


class LiveBackend:
    """Подставной Telegram с поведением настоящего TelegramBackend: соединение, причина отключения, переподключение.
    plan — список исходов send по очереди (объект — ответ, исключение — бросить); reconnect_plan — исходы reconnect."""

    def __init__(self, plan, reconnect_plan=()):
        self.plan, self.reconnect_plan = list(plan), list(reconnect_plan)
        self.sent, self.reconnects = [], 0
        self.is_up, self.cause = True, None
        self.foreign, self.dropped = set(), []  # открытые соединения к другим DC

    def dc(self):
        return 2, "149.154.167.51", 443

    async def drop_dc(self, dc):
        self.dropped.append(dc)
        return dc in self.foreign

    def connected(self):
        return self.is_up

    def lost_cause(self):
        return self.cause

    def drop(self, cause):  # Telethon сдался: дальше каждый send — ConnectionError
        self.is_up, self.cause = False, cause

    async def reconnect(self):
        self.reconnects += 1
        r = self.reconnect_plan.pop(0) if self.reconnect_plan else None
        if isinstance(r, BaseException):
            raise r
        self.is_up, self.cause = True, None

    async def send(self, request, dc=None):
        if not self.is_up:
            raise ConnectionError("Cannot send requests while disconnected")
        self.sent.append(type(tgd.unwrap(request)).__name__)
        r = self.plan.pop(0) if self.plan else types.updates.State(1, 1, 1, 1, 1)
        if callable(r) and not isinstance(r, type):
            r = r(self)
        if isinstance(r, BaseException):
            raise r
        return r


def live_daemon(backend, ready=True):
    d = tgd.Daemon(backend, run_dir=RUN, idle_hours=0)
    d.me_text = "Артём"
    if ready:
        d.ready_at = d.last_ok = time.time()
    return d


def empty_history():
    return types.messages.Messages(messages=[], chats=[], users=[], topics=[])


async def through_client(daemon, requests, extra_allowed=()):
    """Каждый запрос — через настоящий клиент tg_read и Daemon.connection; итог — ответ или исключение клиента."""
    out = []
    async with paired(daemon.connection):
        client = tg.make_client(extra_allowed=extra_allowed, once=True)
        await client.connect()
        for r in requests:
            try:
                out.append(await client(r))
            except Exception as e:
                out.append(e)
        await client.disconnect()
    return out


def gone(cause):
    """Исход send: Telethon отключился с причиной cause (как _disconnect(error=…)) — и этот запрос тоже обрыв."""
    def act(backend):
        backend.drop(cause)
        return ConnectionError("Cannot send requests while disconnected")
    return act


notes = []
saved_notify, tgd.notify = tgd.notify, notes.append
saved_install_notes, tgd.install_notes = tgd.install_notes, lambda: []  # без /bin/ps и установки
tgd.state_save({})

# п. 1: ключ отозван на живом процессе (сервер забыл ключ — AuthKeyNotFound, при переподключении 401)
b = LiveBackend([empty_history(), gone(AuthKeyNotFound())],
                reconnect_plan=[errors.AuthKeyUnregisteredError(None)])
d = live_daemon(b)
res = asyncio.run(through_client(d, [history_request(), history_request(), history_request(), history_request()]))
check("п. 1: до отзыва чтение идёт", isinstance(res[0], types.messages.Messages))
check("п. 1: отзыв на любом запросе — у клиента AuthKeyUnregisteredError (код 7), а не ConnectionError",
      all(isinstance(r, errors.AuthKeyUnregisteredError) for r in res[1:]))
check("п. 1: процесс переподключился один раз и узнал причину; дальше запросы в Telegram не уходят",
      b.reconnects == 1 and b.sent == ["GetHistoryRequest", "GetHistoryRequest"] and d.stats["auth"] == 3)
check("п. 1: состояние «сессия отозвана» — в status и state.json, уведомление одно",
      d.status()["auth_lost"]["error"] == "AuthKeyUnregisteredError"
      and tgd.state_load().get("auth_lost_by", {}).get("main", {}).get("code") == 401
      and len(notes) == 1 and "tg-readd login --account main" in notes[0] and d.status()["ready_at"] is None)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    tgd.print_status(d.status())
lines = out.getvalue().splitlines()
check("п. 1: status — первой строкой «Telegram не принимает сессию», с login (он заменит отозванную сессию)",
      "не принимает сессию" in lines[0] and "AuthKeyUnregisteredError" in lines[0] and "tg-readd login" in lines[0]
      and "logout" not in lines[0] and lines[1].startswith("tg-readd работает"))


async def status_reply(op, run_dir=None, timeout=3):
    return {"id": 0, "status": d.status()} if op == "status" else {"id": 0, "proto": tgd.PROTO}


saved_req, tgd.request_socket = tgd.request_socket, status_reply
with contextlib.redirect_stdout(io.StringIO()):
    code = tgd.cmd_status(None)
tgd.request_socket = saved_req
check("п. 1: status при отозванной сессии — код 4", code == 4)

# 401 пришёл ответом Telegram на запрос (без отключения)
notes.clear()
tgd.state_save({})
b = LiveBackend([errors.SessionRevokedError(None)])
d = live_daemon(b)
res = asyncio.run(through_client(d, [history_request(), history_request()]))
check("п. 1: SessionRevoked ответом Telegram — сессия отозвана, второй запрос в Telegram не ушёл",
      all(isinstance(r, errors.SessionRevokedError) for r in res) and b.sent == ["GetHistoryRequest"]
      and d.auth_lost["message"] == "SESSION_REVOKED")
b = LiveBackend([errors.UserDeactivatedError(None)])
d = live_daemon(b)
res = asyncio.run(through_client(d, [history_request()]))
check("п. 1: UserDeactivated — тоже «сессия не принята»", isinstance(res[0], errors.UserDeactivatedError) and d.auth_lost)
b = LiveBackend([errors.AuthKeyUnregisteredError(None), errors.AuthKeyUnregisteredError(None), types.upload.File(type=types.storage.FileUnknown(), mtime=1, bytes=b"x")])
d = live_daemon(b)
fl = types.InputDocumentFileLocation(id=1, access_hash=2, file_reference=b"r", thumb_size="")


async def other_dc():
    return [await d.call({"op": "call", "dc": 4, "req": base64.b64encode(bytes(functions.upload.GetFileRequest(fl, 0, 4096))).decode()}),
            await d.call({"op": "call", "req": base64.b64encode(bytes(history_request())).decode()})]


res = asyncio.run(other_dc())
check("п. 1: 401 на чужом DC (перенос входа при скачивании) — один повтор и не отзыв сессии",
      res[0].get("rpc", {}).get("code") == 401 and d.auth_lost is None and "ok" in res[1]
      and b.sent == ["GetFileRequest"] * 2 + ["GetHistoryRequest"])
tgd.state_save({})

# Telethon сдался после обрыва сети: процесс переподключается сам, чтение повторяется один раз
b = LiveBackend([empty_history(), gone(ConnectionError("сеть")), empty_history()])
d = live_daemon(b)
res = asyncio.run(through_client(d, [history_request(), history_request()]))
check("лестница, ступень 1: Telethon отключился — процесс переподключился, запрос повторён и прошёл",
      all(isinstance(r, types.messages.Messages) for r in res) and b.reconnects == 1
      and b.sent == ["GetHistoryRequest"] * 3 and d.auth_lost is None and d.fail_streak == 0)

b = LiveBackend([gone(ConnectionError("сеть"))], reconnect_plan=[OSError("нет сети")])
d = live_daemon(b)
saved_rw, tgd.READY_WAIT = tgd.READY_WAIT, 0  # пауза длиннее, чем запрос готов ждать
res = asyncio.run(through_client(d, [history_request(), history_request()]))
tgd.READY_WAIT = saved_rw
check("переподключиться не удалось — обрыв у клиента, не «сессия отозвана»; до конца паузы новых попыток нет",
      all(isinstance(r, ConnectionError) for r in res) and b.reconnects == 1 and d.auth_lost is None
      and "нет связи" in d.network)
check("п. 2: ошибок подряд считаются, последний удачный — не тронут", d.fail_streak == 2 and d.status()["fail_streak"] == 2)

transcribe = functions.messages.TranscribeAudioRequest(peer=types.InputPeerSelf(), msg_id=1)
b = LiveBackend([gone(ConnectionError("сеть"))])
d = live_daemon(b)
res = asyncio.run(through_client(d, [transcribe], extra_allowed=tg.TRANSCRIBE))
check("расшифровка после переподключения не повторяется (тратит лимит)",
      isinstance(res[0], ConnectionError) and b.reconnects == 1 and b.sent == ["TranscribeAudioRequest"])

b = LiveBackend([gone(ConnectionError("сеть"))])
d = live_daemon(b, ready=False)
res = asyncio.run(through_client(d, [history_request()]))
check("до первого подключения процесс сам не переподключается (одна сессия — одно подключение)",
      isinstance(res[0], ConnectionError) and b.reconnects == 0)

# п. 5: первый запрос после подключения упал быстро — один повтор
b = LiveBackend([TimeoutError(), empty_history(), empty_history(), TimeoutError()])
d = live_daemon(b)
res = asyncio.run(through_client(d, [history_request(), history_request(), history_request()]))
check("п. 5: первый запрос после старта — TimeoutError, процесс повторил один раз, клиент получил ответ",
      isinstance(res[0], types.messages.Messages) and b.sent[:2] == ["GetHistoryRequest"] * 2)
check("п. 5: после удачного запроса таймаут уже не повторяется", isinstance(res[2], ConnectionError) and len(b.sent) == 4)
b = LiveBackend([TimeoutError(), TimeoutError()])
d = live_daemon(b)
res = asyncio.run(through_client(d, [history_request()]))
check("п. 5: повтор ровно один", isinstance(res[0], ConnectionError) and len(b.sent) == 2)
posts = functions.channels.SearchPostsRequest(offset_rate=0, offset_peer=types.InputPeerEmpty(), offset_id=0, limit=10,
                                              query="текст")
b = LiveBackend([TimeoutError(), types.messages.Messages(messages=[], chats=[], users=[], topics=[])])
d = live_daemon(b)
res = asyncio.run(through_client(d, [posts], extra_allowed=tg.POSTS | tg.POSTS_TEXT))
check("п. 5: поиск по тексту постов не повторяется никогда (once=True, бесплатный лимит)",
      isinstance(res[0], ConnectionError) and len(b.sent) == 1)

# profile: ответ, который сам указывает на 777000, не отдаётся; запрос к нему не уходит
service_user = types.User(id=SERVICE, access_hash=1, first_name="Telegram")
b = LiveBackend([types.contacts.ResolvedPeer(peer=types.PeerUser(SERVICE), chats=[], users=[service_user]),
                 types.contacts.ResolvedPeer(peer=types.PeerUser(SERVICE), chats=[], users=[service_user]),
                 types.contacts.ResolvedPeer(peer=types.PeerUser(5), chats=[],
                                             users=[types.User(id=5, access_hash=6, first_name="Вася")])])
d = live_daemon(b)
tgd.PHONE_PAUSE = 0  # здесь проверяется 777000, а не лимит (он — ниже)
res = asyncio.run(through_client(d, [functions.contacts.ResolvePhoneRequest(phone="42777"),
                                     functions.contacts.ResolveUsernameRequest(username="telegram"),
                                     functions.contacts.ResolvePhoneRequest(phone="79991234567")],
                                 extra_allowed=tg.PHONE))
check("процесс: номер 42777 (служебный 777000) — отказ, ответ клиенту не отдан",
      isinstance(res[0], tg.ReadOnlyViolation) and "777000" in str(res[0]))
check("процесс: @telegram → 777000 — тоже отказ", isinstance(res[1], tg.ReadOnlyViolation) and "777000" in str(res[1]))
check("процесс: обычный номер проходит", isinstance(res[2], types.contacts.ResolvedPeer) and res[2].peer.user_id == 5)
tgd.PHONE_PAUSE = 10
# процесс держит лимит поиска по номеру сам (на каждый аккаунт): не чаще раза в PHONE_PAUSE с, не больше PHONE_DAILY в сутки
resolved_vasya = types.contacts.ResolvedPeer(peer=types.PeerUser(5), chats=[],
                                             users=[types.User(id=5, access_hash=6, first_name="Вася")])
tgd.state_save({k: v for k, v in tgd.state_load().items() if k != "phone"})  # счёт прежних проверок сохранён на диске
b = LiveBackend([resolved_vasya, resolved_vasya])
d = live_daemon(b)
res = asyncio.run(through_client(d, [functions.contacts.ResolvePhoneRequest(phone="79991234567"),
                                     functions.contacts.ResolvePhoneRequest(phone="79991234568")], extra_allowed=tg.PHONE))
check("процесс: второй поиск по номеру раньше 10 с — отказ, в Telegram не ушёл, номера в тексте нет",
      isinstance(res[0], types.contacts.ResolvedPeer) and isinstance(res[1], tg.ReadOnlyViolation)
      and "подождите" in str(res[1]) and "7999123456" not in str(res[1]) and len(b.sent) == 1)
d2 = live_daemon(LiveBackend([]), ready=True)
d2.name = "work"
t0 = datetime(2026, 12, 8, 10, 0).timestamp()
d.phone_last, d.phone_day, d.phone_count = 0.0, "", 0  # с чистого счёта: первый поиск выше был «сейчас»
for i in range(tgd.PHONE_DAILY):
    d.phone_gate(now=t0 + i * tgd.PHONE_PAUSE)
try:
    d.phone_gate(now=t0 + tgd.PHONE_DAILY * tgd.PHONE_PAUSE)
    capped = False
except tgd.Refused as e:
    capped = "в сутки" in str(e)
try:
    d2.phone_gate(now=t0 + tgd.PHONE_DAILY * tgd.PHONE_PAUSE)
    other_ok = True
except tgd.Refused:
    other_ok = False
check("процесс: 21-й поиск по номеру за сутки — отказ", capped)
check("процесс: у другого аккаунта счёт свой", other_ok)
d3 = live_daemon(LiveBackend([]), ready=True)
d3.name = d.name
try:
    d3.phone_gate(now=t0 + tgd.PHONE_DAILY * tgd.PHONE_PAUSE)
    kept = False
except tgd.Refused as e:
    kept = "в сутки" in str(e)
check("процесс: перезапуск службы счёт поисков по номеру не сбрасывает", kept)
next_day = datetime(2026, 12, 9, 0, 5).timestamp()
d.phone_gate(now=next_day)
check("процесс: с новых суток счёт заново", d.phone_count == 1)
check("процесс: ResolvePhone не повторяется (не в ALLOWED — повтор только для чтения)",
      not (tgd.PHONE & tgd.ALLOWED))

b = LiveBackend([types.photos.Photos(photos=[], users=[])])
d = live_daemon(b)
res = asyncio.run(through_client(d, [functions.photos.GetUserPhotosRequest(
    user_id=types.InputUser(SERVICE, 0), offset=0, max_id=0, limit=20)], extra_allowed=tg.PROFILE))
check("процесс: GetUserPhotos служебного 777000 — отказ, в Telegram не ушёл",
      isinstance(res[0], tg.ReadOnlyViolation) and b.sent == [])
b = LiveBackend([types.photos.Photos(photos=[], users=[])])
d = live_daemon(b)
res = asyncio.run(through_client(d, [functions.photos.GetUserPhotosRequest(
    user_id=types.InputUser(5, 6), offset=0, max_id=0, limit=20)]))
check("клиент: GetUserPhotos без флага (не profile --photos) не уходит даже в процесс",
      isinstance(res[0], tg.ReadOnlyViolation) and b.sent == [])
cut = {}
photos_resp = tgd.scrub(types.photos.PhotosSlice(count=1, photos=[], users=[service_user]), cut)
chats_resp = tgd.scrub(types.messages.Chats(chats=[]), cut)
check("scrub проходит ответы photos.PhotosSlice и messages.Chats (в них нет сообщений 777000)",
      isinstance(photos_resp, types.photos.PhotosSlice) and isinstance(chats_resp, types.messages.Chats))

# запрос, пока процесс подключается к Telegram, ждёт подключения
b = LiveBackend([empty_history()])
d = live_daemon(b, ready=False)
d.starting = True


async def wait_ready():
    async def connect_later():
        await asyncio.sleep(0.2)
        d.starting = False
        d.ready_at = time.time()
        d._ready.set()
    later = asyncio.ensure_future(connect_later())
    r = await d.call({"op": "call", "req": base64.b64encode(bytes(history_request())).decode()})
    await later
    return r


check("запрос во время подключения ждёт его, а не падает обрывом", "ok" in asyncio.run(wait_ready()))
b = LiveBackend([empty_history()])
d = live_daemon(b, ready=False)
d.starting = True
saved_rw, tgd.READY_WAIT = tgd.READY_WAIT, 0.1
r = asyncio.run(d.call({"op": "call", "req": base64.b64encode(bytes(history_request())).decode()}))
tgd.READY_WAIT = saved_rw
check("…не дождался — понятный ответ «ещё не подключился», в Telegram ничего не ушло",
      "не подключился" in r.get("conn", "") and not b.sent)

# п. 2: status — последний удачный запрос и ошибки подряд
b = LiveBackend([empty_history(), ConnectionError("x"), ConnectionError("x")])
d = live_daemon(b)
asyncio.run(through_client(d, [history_request(), history_request(), history_request()]))
d.ok_since_ready = True
out = io.StringIO()
with contextlib.redirect_stdout(out):
    tgd.print_status(d.status())
check("п. 2: status — время последнего удачного запроса к Telegram и число ошибок подряд",
      "Последний удачный запрос к Telegram:" in out.getvalue() and "ошибок подряд: 2" in out.getvalue()
      and not out.getvalue().startswith("!!"))
old_status = {k: v for k, v in d.status().items() if k not in ("ready_at", "last_ok", "fail_streak", "auth_lost")}
out = io.StringIO()
with contextlib.redirect_stdout(out):
    tgd.print_status(old_status)
check("п. 2: ответ процесса прежней версии (без новых полей) status показывает как раньше",
      "Последний удачный" not in out.getvalue() and out.getvalue().startswith("tg-readd работает"))

# status без процесса: отзыв из state.json — первой строкой
tgd.state_save({"auth_lost": {"error": "AuthKeyUnregisteredError\x1b[31m", "code": 401, "message": "AUTH_KEY_UNREGISTERED",
                              "at": time.time()}, "last_stop": "сессия не принята Telegram", "last_stop_at": time.time()})


async def nobody(*a, **k):
    return None


tgd.request_socket = nobody
out = io.StringIO()
with contextlib.redirect_stdout(out):
    code = tgd.cmd_status(None)
tgd.request_socket = saved_req
check("п. 1: status без процесса — отзыв первой строкой, имя класса без управляющих символов",
      code == 1 and out.getvalue().startswith("!! Telegram не принимает сессию (AuthKeyUnregisteredError31m)")
      and "\x1b" not in out.getvalue())
tgd.forget_client_cache()
check("новый вход (forget_client_cache при login/logout) снимает «сессия не принята» в state.json",
      "auth_lost" not in tgd.state_load() and not tgd.state_load().get("auth_lost_by"))

# настоящий TelegramBackend: причина отключения Telethon и признак соединения


class GoneSender:
    def __init__(self, error):
        loop = asyncio.get_running_loop()
        self._disconnected = loop.create_future()
        if error is None:
            self._disconnected.set_result(None)
        else:
            self._disconnected.set_exception(error)

    def is_connected(self):
        return False


async def real_backend_cause():
    out = []
    for err in (AuthKeyNotFound(), ConnectionError("x"), None):
        bk = tgd.TelegramBackend(1, "x", "")
        bk.client._sender = GoneSender(err)
        out.append((type(bk.lost_cause()).__name__, bk.connected()))
    return out


check("TelegramBackend.lost_cause: исключение, которым Telethon завершил _disconnected; соединения нет",
      asyncio.run(real_backend_cause()) == [("AuthKeyNotFound", False), ("ConnectionError", False), ("NoneType", False)])
_ms = inspect.getsource(mtprotosender.MTProtoSender)
check("Telethon: send без соединения — ConnectionError, _disconnect кладёт причину в _disconnected (на этом стоит п. 1)",
      "raise ConnectionError('Cannot send requests while disconnected')" in _ms
      and "self._disconnected.set_exception(error)" in _ms and "await self._disconnect(error=AuthKeyNotFound())" in _ms)

# п. 3 и п. 6: kickstart ждёт, пока Telegram примет сессию, и называет причину


def kick_case(replies, state_after=None, log_text=None, plan_rc=0, wait=1.5):
    """kickstart с подставными launchctl, ответами процесса (status/hello по очереди), state.json и журналом."""
    seq = list(replies)
    calls = []
    saved = (tgd.launchctl, tgd.request_socket, tgd.KICK_WAIT, tgd.PLIST_PATH, tgd.LOG_DIR, time.sleep)

    def fake_lc(*args):
        calls.append(args)
        if args[0] == "kickstart" and state_after is not None:
            tgd.state_save(state_after())
        return SimpleNamespace(returncode=plan_rc, stdout="", stderr="")

    async def fake_req(op, run_dir=None, timeout=3):
        cur = seq.pop(0) if len(seq) > 1 else (seq[0] if seq else None)
        if cur is None:
            return None
        return {"id": 0, "status": cur} if op == "status" else {"id": 0, "proto": tgd.PROTO}

    logs = tempfile.mkdtemp(dir=SHORT_TMP)
    if log_text is not None:
        Path(logs, tgd.LOG_NAME).write_text(log_text, encoding="utf-8")
    plist = os.path.join(logs, "agent.plist")
    Path(plist).write_text("x")
    tgd.launchctl, tgd.request_socket, tgd.KICK_WAIT, tgd.PLIST_PATH, tgd.LOG_DIR = fake_lc, fake_req, wait, plist, logs
    time.sleep = lambda s: saved[5](0.01)
    tgd.state_save({})
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = tgd.cmd_kickstart(None)
    finally:
        tgd.launchctl, tgd.request_socket, tgd.KICK_WAIT, tgd.PLIST_PATH, tgd.LOG_DIR, time.sleep = saved
    return code, out.getvalue(), calls


def st_proc(**kw):
    base = {"pid": 1, "started": time.time(), "account": "Артём", "network": "подключаюсь к Telegram", "ready_at": None,
            "auth_lost": None}
    return {**base, **kw}


code, text, calls = kick_case([None, None, st_proc(), st_proc(ready_at=time.time(), network="")])
check("п. 3: kickstart — «Готово» только когда Telegram принял сессию (ждёт ready_at, а не hello)",
      code == 0 and "Готово" in text and "принял сессию" in text and "Артём" in text)
code, text, calls = kick_case([None, None, st_proc()], wait=0.3)
check("п. 3: процесс ответил, но к Telegram не подключился — не «Готово», код 3, что именно с сетью",
      code == 3 and "Готово" not in text and "не подключился" in text and "подключаюсь к Telegram" in text)
log_auth = ("2026-10-18 20:48:37,101 ERROR сессия не принята: AuthKeyUnregisteredError\n"
            "2026-10-18 20:48:37,102 INFO остановлен: сессия не принята Telegram\n"
            "tg-readd остановлен: сессия не принята Telegram\n"
            "2026-10-18 20:48:37,104 WARNING не запущен: Telegram не принимает сессию (AuthKeyUnregisteredError): "
            "tg-readd logout, затем login.\n")
code, text, calls = kick_case(
    [None], log_text=log_auth,
    state_after=lambda: {"running": False, "last_stop": "Telegram не принимает сессию (AuthKeyUnregisteredError): tg-readd "
                         "logout, затем login.", "last_stop_at": time.time() + 0.5,
                         "auth_lost": {"error": "AuthKeyUnregisteredError", "code": 401, "message": "AUTH_KEY_UNREGISTERED",
                                       "at": time.time() + 0.5}})
check("п. 3: процесс запустился и сразу остановился на отзыве ключа — не «Готово», код 4, причина первой строкой",
      code == 4 and "Готово" not in text and text.startswith("!! Telegram не принимает сессию (AuthKeyUnregisteredError)")
      and "tg-readd login" in text and "lock-key" not in text)
code, text, calls = kick_case(
    [None], log_text="2026-10-18 20:48:37,104 WARNING не запущен: что-то своё\n",
    state_after=lambda: {"running": False, "last_stop": "ключ от хранителя не получен (канал пуст)",
                         "last_stop_at": time.time() + 0.5})
check("п. 6: остановился по другой причине — причина из state.json и журнала, без подсказки про lock-key",
      code == 3 and "ключ от хранителя не получен" in text and "Последняя запись журнала: не запущен: что-то своё" in text
      and "lock-key" not in text)
code, text, calls = kick_case(
    [None], wait=0.3,
    log_text="tg-keyguard: ACL записи не доверяет этому бинарнику или чтение запрещено (OSStatus -25293): ключ не получен, окон нет\n")
check("п. 6: журнал говорит «ACL не доверяет» — подсказка lock-key (делает пользователь)",
      code == 3 and "Последняя запись журнала: tg-keyguard: ACL" in text and "lock-key" in text and "пользователь" in text)
code, text, calls = kick_case([None], wait=0.3, log_text="")
check("п. 6: журнала нет и причина неизвестна — ни lock-key, ни выдуманной причины, только status и журнал",
      code == 3 and "lock-key" not in text and "tg-readd status" in text and "Последняя запись" not in text)
code, text, calls = kick_case([st_proc(ready_at=None, auth_lost={"error": "SessionRevokedError", "at": time.time()})])
check("kickstart при живом процессе с отозванной сессией — код 4 и login, launchctl не вызывается",
      code == 4 and "SessionRevokedError" in text and "tg-readd login" in text and not calls)
code, text, calls = kick_case([st_proc(ready_at=time.time(), network="")])
check("kickstart при живом подключённом процессе — «уже запущен», код 0", code == 0 and "уже запущен" in text and not calls)
old_proc = dict(started=time.time() - 900, ready_at=time.time() - 900, last_call=0)


def link_acc(name="main", off=None, call=0.0):
    return {"name": name, "online": off is None, "offline_since": off and time.time() - off, "last_call": time.time() - call,
            "stats": {"calls": 3}, "network": "нет связи" if off else ""}


saved_alive, tgd.pid_alive = tgd.pid_alive, lambda pid: False
code, text, calls = kick_case([st_proc(accounts=[link_acc(off=300)], **old_proc), st_proc(ready_at=time.time(), network="")])
check("kickstart: связи нет 5 минут — процесс перезапущен сам, stop от пользователя не нужен",
      code == 0 and "перезапускаю" in text and "Готово" in text and calls and calls[0][0] == "kickstart"
      and not any("bootout" in c or "-k" in c for c in calls))
code, text, calls = kick_case([st_proc(accounts=[link_acc(off=10)], **old_proc)])
check("kickstart: связь пропала только что — не трогает, процесс восстановит сам", code == 0 and not calls and "уже запущен" in text)
code, text, calls = kick_case([st_proc(accounts=[link_acc(off=300), link_acc("work", call=5)], **old_proc)])
check("kickstart: другой аккаунт сейчас читает — не перезапускает и называет, кто без связи",
      code == 0 and not calls and "main" in text and "work" in text)
code, text, calls = kick_case([st_proc(accounts=[link_acc(off=300), {**link_acc("work", call=9999), "busy": True}], **old_proc)])
check("kickstart: у другого аккаунта открыт клиент (watch) — не перезапускает", code == 0 and not calls and "work" in text)
code, text, calls = kick_case([st_proc(accounts=[{**link_acc(off=300), "flood_until": time.time() + 200}], **old_proc)])
check("kickstart: Telegram просил реже подключаться (429) — ждёт паузу, а не перезапускает", code == 0 and not calls and "429" in text)
code, text, calls = kick_case([st_proc(accounts=[{**link_acc(off=300), "flood_until": time.time() - 5}], **old_proc),
                               st_proc(ready_at=time.time(), network="")])
check("kickstart: пауза 429 прошла — перезапускает", code == 0 and calls)
tgd.pid_alive = lambda pid: True
saved_stop, tgd.stop_and_wait = tgd.stop_and_wait, lambda st: saved_stop(st, 0.05)
code, text, calls = kick_case([st_proc(accounts=[link_acc(off=300)], **old_proc)])
check("kickstart: прежний процесс не остановился — код 3, второй не поднимается", code == 3 and not calls)
tgd.pid_alive, tgd.stop_and_wait = saved_alive, saved_stop
check("kickstart: в текстах нет «Разрешить»", "Разреш" not in text)

tgd.notify, tgd.install_notes = saved_notify, saved_install_notes
tgd.state_save({})
log_line = tgd.clean_text("a\x1b[2J\u202eb\u200bc" + "x" * 500)
check("clean_text: без управляющих, bidi и невидимых, не длиннее 300", log_line.startswith("a[2Jbc") and len(log_line) == 300)

# --- процесс и клиент на настоящем сокете -------------------------------------------------------------------------------


class FakeTelegram:
    """Вместо Telegram: handler(request, dc) -> ответ или исключение."""

    def __init__(self, handler, dc=(2, "149.154.167.51", 443)):
        self.handler, self.sent, self._dc = handler, [], dc

    def dc(self):
        return self._dc

    async def send(self, request, dc=None):
        self.sent.append((request, dc))
        result = self.handler(request, dc)
        if isinstance(result, Exception):
            raise result
        return result


SECRET = "9f3a-session-secret-deadbeef"


def serving(handler, idle_hours=12):
    """Контекст: процесс на сокете и подставной Telegram. Секрет лежит в «ключе» процесса — наружу не уходит."""
    @contextlib.asynccontextmanager
    async def ctx():
        backend = FakeTelegram(handler)
        backend.session_string = SECRET
        daemon = tgd.Daemon(backend, run_dir=RUN, idle_hours=idle_hours)
        daemon.me_text = "Артём"
        await daemon.serve()
        try:
            yield daemon, backend
        finally:
            daemon.server.close()
            # wait_closed ждёт отключения всех клиентов: тест, упавший до client.disconnect(), иначе висел бы до faulthandler
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(daemon.server.wait_closed(), 5)
            with contextlib.suppress(FileNotFoundError):
                os.unlink(daemon.sock_path)
    return ctx()


def ask_raw(op):
    return asyncio.run(tgd.request_socket(op, RUN))


def history_of(*messages):
    return types.messages.Messages(topics=[], messages=list(messages), chats=[], users=chat_users)


async def e2e_basic():
    def handler(r, dc):
        inner = tgd.unwrap(r)
        name = type(inner).__name__
        if name == "GetDialogsRequest":
            return types.messages.Dialogs(dialogs=[dialog(SERVICE, 900), dialog(5, 7)],
                                          messages=[code_msg, msg(7, 5, "привет")], chats=[], users=chat_users)
        if name in ("GetHistoryRequest", "SearchRequest", "SearchGlobalRequest"):
            return history_of(code_msg, msg(7, 5, "привет"))
        if name == "GetMessagesRequest":
            return history_of(code_msg)
        if name == "GetFileRequest":
            return types.upload.File(type=types.storage.FileUnknown(), mtime=1, bytes=b"x" * 5000)
        if name == "GetUsersRequest":
            return [types.User(id=5, first_name="Вася")]
        if name == "GetStateRequest":
            return types.updates.State(1, 1, 1, 1, 1)
        return RuntimeError("не должно дойти")

    out = {}
    async with serving(handler) as (daemon, backend):
        client = tg.make_client()
        await client.connect()
        out["connected"] = client.is_connected() and client.session.dc_id == 2
        out["state"] = (await client(functions.updates.GetStateRequest())).pts
        out["dialogs"] = await client(dialogs_request())
        out["history"] = await client(history_request())
        out["search"] = await client(search_request())
        out["global"] = await client(global_search())
        out["getmsg"] = await client(functions.messages.GetMessagesRequest(id=[types.InputMessageID(900)]))
        out["me"] = await client.get_me()
        out["iter"] = await client.get_messages(types.InputPeerSelf(), limit=2)  # настоящий путь Telethon через _call
        try:
            await client(history_request(types.InputPeerUser(SERVICE, 0)))
            out["refused"] = None
        except tg.ReadOnlyViolation as e:
            out["refused"] = str(e)
        try:
            await client(writes["SendMessage"])
            out["write"] = None
        except tg.ReadOnlyViolation as e:
            out["write"] = str(e)
        try:  # мимо клиентской проверки: сырой запрос по сокету, как мог бы прислать кто угодно с доступом к сокету
            reply = await daemon.call({"op": "call", "req": base64.b64encode(bytes(writes["SendMessage"])).decode()})
            out["raw_write"] = reply
        except Exception as e:
            out["raw_write"] = repr(e)
        out["sent_names"] = [type(tgd.unwrap(r)).__name__ for r, _ in backend.sent]
        out["stats"] = dict(daemon.stats)
        await client.disconnect()
        out["disconnected"] = not client.is_connected()
    return out


out = asyncio.run(e2e_basic())
check("клиент подключается к процессу и узнаёт DC", out["connected"])
check("GetState через процесс", out["state"] == 1)
check("getDialogs через процесс: код входа из последнего сообщения 777000 не доходит до клиента",
      [d.peer.user_id for d in out["dialogs"].dialogs] == [SERVICE, 5] and [m.id for m in out["dialogs"].messages] == [7]
      and not leaks(out["dialogs"]))
for key, label in (("history", "getHistory"), ("search", "search"), ("global", "searchGlobal"), ("getmsg", "getMessages")):
    check(f"{label} через процесс: сообщения 777000 вырезаны", all(m.id != 900 for m in out[key].messages)
          and not leaks(out[key]))
check("get_messages Telethon работает через процесс, 777000 нет", [m.id for m in out["iter"]] == [7])
check("get_me работает (кэш сущностей клиента заполняется из ответов)", out["me"].first_name == "Вася")
check("запрос к 777000 отклонён процессом, клиент получает ReadOnlyViolation",
      out["refused"] and "777000" in out["refused"])
check("запись отклонена клиентом ещё до процесса", out["write"] and "белый список" in out["write"])
check("сырая запись по сокету (в обход клиента) отклонена процессом и в Telegram не ушла",
      out["raw_write"].get("refused") and "SendMessageRequest" not in out["sent_names"])
check("в Telegram ушло только разрешённое",
      set(out["sent_names"]) <= {"GetStateRequest", "GetDialogsRequest", "GetHistoryRequest", "SearchRequest",
                                 "SearchGlobalRequest", "GetMessagesRequest", "GetUsersRequest"})
check("счётчики процесса", out["stats"]["refused"] == 2)
check("клиент отключается", out["disconnected"])


# Коды входа не угадываются через поиск: ответ, число запросов, status и журнал одинаковы, есть совпадение в 777000 или нет
def service_user():
    return types.User(id=SERVICE, access_hash=1, first_name="Telegram")


def found_slice(messages, users, count):
    return types.messages.MessagesSlice(count=count, messages=messages, topics=[], chats=[], users=users, next_rate=1)


def search_probe(plan, limit=1, req=None):
    b = LiveBackend(plan)
    d = live_daemon(b)
    lines = []
    handler = __import__("logging").Handler()
    handler.emit = lambda r: lines.append(re.sub(r"\d+ мс", "", r.getMessage()))
    tgd.log.addHandler(handler)
    req = req or global_search()
    req.limit = limit
    try:
        reply = asyncio.run(d.call({"op": "call", "req": base64.b64encode(bytes(req)).decode()}))
    finally:
        tgd.log.removeHandler(handler)
    return reply, len(b.sent), dict(d.stats), lines


nothing = types.messages.Messages(messages=[], topics=[], chats=[], users=[])
miss = search_probe([nothing, nothing])
hit = search_probe([found_slice([code_msg], [service_user()], 1), nothing])
hits = search_probe([found_slice([code_msg, code_msg], [service_user()], 2), nothing])
check("общий поиск: «совпало только в 777000» и «не совпало» неразличимы — ответ, число запросов, счётчики, журнал",
      "ok" in miss[0] and miss == hit == hits and miss[1] == 2 and "777000" not in str(miss[3]))
both = search_probe([found_slice([code_msg, msg(7, 5, "привет")], [service_user(), *chat_users], 2)])
alone = search_probe([found_slice([msg(7, 5, "привет")], chat_users, 1)])
check("общий поиск: совпадение в 777000 рядом с обычным ничего не меняет", "ok" in both[0] and both == alone)
got = BinaryReader(base64.b64decode(both[0]["ok"])).tgread_object()
check("общий поиск: обычное сообщение и его автор на месте", [m.id for m in got.messages] == [7] and [u.id for u in got.users] == [5])
many = [msg(1000 - i, 5, "12345") for i in range(100)]
for limit in (50, 100, 200):
    for where, make in (("общий поиск", global_search), ("поиск в Избранном", lambda: search_request(types.InputPeerSelf()))):
        clean = search_probe([found_slice(many, chat_users, 150)], limit, make())
        dirty = search_probe([found_slice([code_msg, *many[:99]], [service_user(), *chat_users], 151)], limit, make())
        got = BinaryReader(base64.b64decode(clean[0]["ok"])).tgread_object()
        check(f"{where}, limit {limit}: полная страница с совпадением из 777000 и без него — одинаковы",
              clean == dirty and len(got.messages) == 50)
copied = types.Message(id=9, peer_id=types.PeerUser(5), date=code_msg.date, message="Login code: 12345",
                       fwd_from=types.MessageFwdHeader(date=code_msg.date, from_id=types.PeerUser(SERVICE)))
in_self = [search_probe([r], 10, search_request(types.InputPeerSelf())) for r in (
    nothing, found_slice([copied], [service_user()], 1), types.messages.Messages(messages=[copied], topics=[], chats=[], users=[service_user()]))]
check("поиск в Избранном: «нашлась копия кода» и «не нашлось» неразличимы",
      "ok" in in_self[0][0] and in_self[0] == in_self[1] == in_self[2] and in_self[0][1] == 1)
shifted, hashed = search_request(types.InputPeerSelf()), search_request(types.InputPeerSelf())
shifted.add_offset, hashed.hash = 1, 5
reply, sent, *_ = search_probe([nothing], 10, shifted)
check("поиск текста в чате со сдвигом отклонён: сдвиг считал бы и вырезанное", "refused" in reply and sent == 0)


class HashBackend(LiveBackend):
    async def send(self, req, dc=None):
        self.hash = req.hash
        return await super().send(req, dc)


hash_backend = HashBackend([nothing])
asyncio.run(live_daemon(hash_backend).call({"op": "call", "req": base64.b64encode(bytes(hashed)).decode()}))
check("поиск текста в чате: hash клиента в Telegram не уходит", hash_backend.hash == 0)
no_text = search_request(types.InputPeerSelf())
no_text.q = ""
got = BinaryReader(base64.b64decode(search_probe([found_slice(many[:1], chat_users, 150)], 1, no_text)[0]["ok"])).tgread_object()
check("поиск без текста: счётчик точный, как прислал Telegram", got.count == 150 and not got.inexact)
no_chat = search_request(types.InputPeerEmpty())
try:
    tgd.check_wire(no_chat)
    empty_refused = False
except tgd.Refused:
    empty_refused = True
check("messages.search без чата отклонён: он искал бы и в 777000", empty_refused)


def location_refused(loc):
    try:
        tgd.check_wire(functions.upload.GetFileRequest(location=loc, offset=0, limit=4096))
        return False
    except tgd.Refused:
        return True


check("скачивание: архив экспорта, паспорт и секретные чаты отклонены", all(location_refused(x) for x in (
    types.InputTakeoutFileLocation(), types.InputSecureFileLocation(1, 1), types.InputEncryptedFileLocation(1, 1))))
check("скачивание: вложение, фото и фото профиля разрешены", not any(location_refused(x) for x in (
    file_loc, types.InputPhotoFileLocation(1, 1, b"", "x"), types.InputPeerPhotoFileLocation(types.InputPeerUser(5, 6), 1))))
quoted = dialog(5, 7)
quoted.draft = types.DraftMessage(message="x", date=code_msg.date, reply_to=types.InputReplyToMessage(
    reply_to_msg_id=900, reply_to_peer_id=types.InputPeerUser(SERVICE, 1), quote_text="Login code: 12345"))
check("черновик в другом чате с цитатой из 777000 вырезан", "12345" not in str(tgd.scrub(
    types.messages.Dialogs(dialogs=[quoted], messages=[], chats=[], users=[]), {}).to_dict()))
check("пересылка с saved_from_id 777000 вырезана", tgd.is_service_item(types.Message(
    id=9, peer_id=types.PeerUser(5), date=code_msg.date, message="Login code: 12345",
    fwd_from=types.MessageFwdHeader(date=code_msg.date, saved_from_id=types.PeerUser(SERVICE)))))

# ошибки Telegram и обрывы


async def e2e_errors():
    plan = iter([
        errors.FloodWaitError(None, capture=300), errors.FloodPremiumWaitError(None, capture=40),
        errors.ChannelPrivateError(None), errors.ServerError(None, "INTERDC_CALL_ERROR", 500),
        ConnectionError("обрыв"), TimeoutError(), ValueError("внутренний сбой"),
    ])
    out = []
    async with serving(lambda r, dc: next(plan)) as (daemon, backend):
        backend.handler_plan = plan
        client = tg.make_client(once=True)
        await client.connect()
        for _ in range(7):
            try:
                await client(history_request())
                out.append(None)
            except Exception as e:
                out.append(e)
        await client.disconnect()
        out.append(daemon.stats)
    return out


res = asyncio.run(e2e_errors())
check("FLOOD_WAIT доходит как FloodWaitError с секундами и запросом",
      isinstance(res[0], errors.FloodWaitError) and res[0].seconds == 300
      and tg.request_name(tg.unwrap(res[0].request)) == "messages.GetHistoryRequest")
check("FLOOD_PREMIUM_WAIT доходит как FloodPremiumWaitError", isinstance(res[1], errors.FloodPremiumWaitError)
      and res[1].seconds == 40)
check("прочая ошибка Telegram — тот же класс", isinstance(res[2], errors.ChannelPrivateError))
check("сбой сервера Telegram — ServerError", isinstance(res[3], errors.ServerError))
check("обрыв связи процесса с Telegram — ConnectionError на клиенте", isinstance(res[4], ConnectionError)
      and isinstance(res[5], ConnectionError))
check("внутренний сбой процесса — ConnectionError без трассировки с содержимым",
      isinstance(res[6], ConnectionError) and "ValueError" in str(res[6]))
check("счётчики ошибок", res[7]["rpc_errors"] == 4 and res[7]["failed"] == 3)

# разные DC при скачивании


async def e2e_download():
    def handler(r, dc):
        if dc is None and type(tgd.unwrap(r)).__name__ == "GetFileRequest":
            return errors.FileMigrateError(None, capture=4)
        return types.upload.File(type=types.storage.FileUnknown(), mtime=1, bytes=b"data")

    async with serving(handler) as (daemon, backend):
        client = tg.make_client(extra_allowed=tg.DOWNLOAD)
        await client.connect()
        req = functions.upload.GetFileRequest(location=file_loc, offset=0, limit=4096)
        try:
            await client(req)
            first = None
        except errors.FileMigrateError as e:
            first = e.new_dc
        sender = await client._borrow_exported_sender(first)
        got = await client._call(sender, req)
        await client._return_exported_sender(sender)
        early_dcs = [dc for _, dc in backend.sent]
        backend.sent.clear()
        blob = await client.download_file(file_loc, file=bytes, file_size=4, dc_id=4)  # настоящий путь Telethon
        via_telethon = (blob, [dc for _, dc in backend.sent])
        try:  # не-GetFile с указанием DC процесс не принимает
            bad = await daemon.call({"op": "call", "dc": 4, "req": base64.b64encode(bytes(history_request())).decode()})
        except Exception as e:
            bad = repr(e)
        bad_dc = await daemon.call({"op": "call", "dc": 99, "req": base64.b64encode(bytes(req)).decode()})
        no_flag = None
        plain = tg.make_client()
        await plain.connect()
        try:
            await plain(req)
        except tg.ReadOnlyViolation as e:
            no_flag = str(e)
        await plain.disconnect()
        await client.disconnect()
        return first, got.bytes, early_dcs, bad, bad_dc, no_flag, via_telethon


first, data, dcs, bad, bad_dc, no_flag, via_telethon = asyncio.run(e2e_download())
check("файл на другом DC: FILE_MIGRATE → клиент просит тот же запрос с пометкой DC → процесс берёт сам",
      first == 4 and data == b"data" and dcs == [None, 4])
check("download_file Telethon на другом DC идёт через процесс с пометкой DC", via_telethon == (b"data", [4]))
check("пометка DC — только для upload.GetFile", bad.get("refused") and "GetFile" in bad["refused"])
check("несуществующий DC отклоняется", bad_dc.get("refused") is not None)
check("скачивание без --files отклоняет сам клиент", no_flag and "белый список" in no_flag)

# обёртка экспорта и параметры


async def e2e_takeout():
    seen = []

    def handler(r, dc):
        seen.append(r)
        inner = tgd.unwrap(r)
        if type(inner).__name__ == "InitTakeoutSessionRequest":
            return types.account.Takeout(id=77)
        if type(inner).__name__ == "FinishTakeoutSessionRequest":
            return True
        return history_of(code_msg, msg(7, 5))

    async with serving(handler) as (daemon, backend):
        client = tg.make_client(extra_allowed=tg.TAKEOUT)
        await client.connect()
        init = await client(functions.account.InitTakeoutSessionRequest(message_channels=True))
        wrapped = functions.InvokeWithTakeoutRequest(init.id, search_request())
        res = await client(wrapped)
        done = await client(functions.account.FinishTakeoutSessionRequest(success=True))
        try:
            await client(functions.InvokeWithTakeoutRequest(init.id, writes["SendMessage"]))
            bad = None
        except tg.ReadOnlyViolation as e:
            bad = str(e)
        await client.disconnect()
        return init.id, [m.id for m in res.messages], done, bad, seen


tid, ids, done, bad, seen = asyncio.run(e2e_takeout())
check("обёртка экспорта: сеанс открывается, запрос внутри идёт, ответ очищен от 777000, сеанс закрывается",
      tid == 77 and ids == [7] and done is True)
check("в обёртке экспорта запись отклоняется", bad is not None)
check("InvokeWithoutUpdates, которую добавляет Telethon, процесс принимает и разворачивает",
      any(type(r).__name__ == "InvokeWithoutUpdatesRequest" for r in seen))

# без процесса


def run_main(argv, saved=None):
    err = io.StringIO()
    saved_argv = sys.argv
    sys.argv = ["tg_read.py", *argv]
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            tg.main()
        code = None
    except SystemExit as e:
        code = e.code
    finally:
        sys.argv = saved_argv
    return code, err.getvalue()


tg.SOCK_PATH = os.path.join(RUN, "no-such.sock")
code, text = run_main(["status"])
check("клиент без процесса: код 9 и понятное сообщение, как его запустить",
      code == tg.EXIT_DAEMON == 9 and "/usr/local/opt/tg-readd/bin/tg-readd kickstart" in text
      and "Отказать" in text and "Разрешить" not in text and "запускаю tg-read" not in text
      and "timeout" not in text and "Самому не запускать" not in text)
code, text = run_main(["chats"])
check("то же для остальных команд", code == 9)
code, text = run_main(["login"])
check("login/logout через tg_read.py — подсказка про tg-readd", "tg-readd login" in str(code))
tg.SOCK_PATH = os.path.join(RUN, tgd.SOCK_NAME)
# сокет есть, но никто не слушает (процесс упал)
stale = socket.socket(socket.AF_UNIX)
stale.bind(os.path.join(RUN, "stale.sock"))
stale.close()
tg.SOCK_PATH = os.path.join(RUN, "stale.sock")
code, _ = run_main(["status"])
check("следы упавшего процесса (сокет без слушателя) — тоже код 9", code == 9)
# к сокету не пускают (песочница даёт EPERM, здесь — EACCES от прав): процесс жив, kickstart не поможет
blocked = socket.socket(socket.AF_UNIX)
blocked.bind(os.path.join(RUN, "blocked.sock"))
blocked.listen(1)
os.chmod(os.path.join(RUN, "blocked.sock"), 0)
tg.SOCK_PATH = os.path.join(RUN, "blocked.sock")
code, text = run_main(["status"])
blocked.close()
check("к сокету не пускает среда — код 9, но «нет доступа к сокету», «kickstart не поможет» и «песочницу не обходите», а не «не запущен»",
      code == 9 and "нет доступа к сокету" in text and "Песочницу не обходите" in text and "kickstart не поможет" in text and "не запущен. " not in text)
tg.SOCK_PATH = os.path.join(RUN, tgd.SOCK_NAME)

# закрытие связи посреди работы
srv_calls = []


async def e2e_drop():
    async def drop(reader, writer):
        line = await reader.readline()
        srv_calls.append(line)
        writer.write(json.dumps({"proto": tgd.PROTO, "dc": 2, "ip": "1.1.1.1", "port": 443}).encode() + b"\n")
        await writer.drain()
        await reader.readline()
        writer.close()

    path = os.path.join(RUN, "drop.sock")
    server = await asyncio.start_unix_server(drop, path=path)
    tg.SOCK_PATH = path
    client = tg.make_client()
    await client.connect()
    try:
        await client(history_request())
        err = None
    except tg.DaemonDown as e:
        err = str(e)
    server.close()
    return err


check("процесс закрыл соединение посреди запроса — DaemonDown (код 9), а не зависание",
      "закрыл" in (asyncio.run(e2e_drop()) or ""))
tg.SOCK_PATH = os.path.join(RUN, tgd.SOCK_NAME)

# чужая версия протокола и мусор на сокете


async def e2e_garbage():
    async with serving(lambda r, dc: None) as (daemon, backend):
        r, w = await asyncio.open_unix_connection(daemon.sock_path)
        replies = []
        for raw in (b"not json\n", b'{"op": "format-disk"}\n', b'{"op": "call", "req": "!!!"}\n',
                    b'{"op": "call", "req": "%s"}\n' % base64.b64encode(b"\x00" * 12)):
            w.write(raw)
            await w.drain()
            replies.append(json.loads(await r.readline()))
        w.close()
        return replies, dict(daemon.stats)


replies, stats = asyncio.run(e2e_garbage())
check("мусор и неизвестные операции на сокете отклоняются, процесс жив", all("refused" in x for x in replies))

# ничего секретного ни в одном ответе; права сокета


async def e2e_secrets():
    async with serving(lambda r, dc: history_of(msg(7, 5, "привет"))) as (daemon, backend):
        daemon.key_note = ""
        blobs = []
        for op in ("hello", "status", "bogus"):
            r, w = await asyncio.open_unix_connection(daemon.sock_path)
            w.write(json.dumps({"op": op, "id": 1}).encode() + b"\n")
            await w.drain()
            blobs.append(await r.readline())
            w.close()
        client = tg.make_client()
        await client.connect()
        await client(history_request())
        link_replies = [await client._link.ask({"op": "call", "req": base64.b64encode(bytes(history_request())).decode()})]
        blobs.append(json.dumps(link_replies).encode())
        mode = stat.S_IMODE(os.stat(daemon.sock_path).st_mode)
        await client.disconnect()
        return blobs, mode


blobs, mode = asyncio.run(e2e_secrets())
check("ни один ответ процесса не содержит ключ, api_hash и auth_key", all(SECRET.encode() not in b for b in blobs)
      and all(b"auth_key" not in b and b"api_hash" not in b for b in blobs))
check("сокет — права 600", mode == 0o600)


async def peer_check():
    path = os.path.join(RUN, "peer.sock")
    got = []

    async def on_conn(reader, writer):
        got.append(tgd.peer_uid(writer.get_extra_info("socket")))
        writer.close()

    server = await asyncio.start_unix_server(on_conn, path=path)
    r, w = await asyncio.open_unix_connection(path)
    await r.read()
    w.close()
    server.close()
    return got


check("процесс узнаёт uid подключившегося (LOCAL_PEERCRED) и сверяет со своим", asyncio.run(peer_check()) == [os.getuid()])

# --- процесс: состояние, остановка, самоостановка -----------------------------------------------------------------------

# status проверяет экземпляры хранителя через /bin/ps; тест не зависит от процессов хоста (и от песочницы без ps).
# Сама проверка — ниже, «M2/M6 в status», с подменой subprocess.run.
saved_guardian_instances, tgd.guardian_instances = tgd.guardian_instances, lambda: []


async def e2e_state():
    async with serving(lambda r, dc: history_of(msg(7, 5))) as (daemon, backend):
        client = tg.make_client()
        await client.connect()
        await client(history_request())
        st = (await tgd.request_socket("status", RUN))["status"]
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            tgd.print_status(st)
        stopped = await tgd.request_socket("stop", RUN)
        await asyncio.wait_for(daemon.stopped.wait(), 2)
        await client.disconnect()
        return st, text.getvalue(), stopped, daemon.stop_reason


st, text, stopped, reason = asyncio.run(e2e_state())
check("status: аккаунт, число запросов, самоостановка, журнал", "Артём" in text and "Запросов 1" in text
      and "12 ч" in text and "tg-readd.log" in text and st["code"] == st["code_now"])
check("stop по сокету останавливает", stopped.get("stopping") is True and reason == "команда stop")
st["code_now"] = "другой"
text2 = io.StringIO()
with contextlib.redirect_stdout(text2):
    tgd.print_status(st)
check("status предупреждает, если файл процесса изменился после запуска", "изменён после запуска" in text2.getvalue())


async def e2e_idle():
    async with serving(lambda r, dc: None, idle_hours=1) as (daemon, backend):
        daemon.last_call = time.time() - 2 * 3600
        real_sleep = asyncio.sleep

        async def fast(_):
            await real_sleep(0)

        asyncio.sleep, saved = fast, asyncio.sleep
        try:
            watcher = asyncio.create_task(daemon.idle_watch())
            await asyncio.wait_for(daemon.stopped.wait(), 2)
        finally:
            asyncio.sleep = saved
        watcher.cancel()
        return daemon.stop_reason


check("без запросов дольше срока процесс сам останавливается", "1 ч без запросов" in asyncio.run(e2e_idle()))


async def e2e_rate():
    times = []

    def handler(r, dc):
        times.append(time.monotonic())
        return history_of()

    tgd.MIN_INTERVAL = 0.15
    try:
        async with serving(handler) as (daemon, backend):
            clients = [tg.make_client() for _ in range(2)]
            for c in clients:
                await c.connect()
            await asyncio.gather(*(c(history_request()) for c in clients for _ in range(2)))
            for c in clients:
                await c.disconnect()
    finally:
        tgd.MIN_INTERVAL = 0
    return times


times = asyncio.run(e2e_rate())
check("процесс сам держит паузу между запросами, даже от нескольких клиентов",
      len(times) == 4 and all(b - a >= 0.14 for a, b in zip(times, times[1:], strict=False)))

# --- настоящий TelegramBackend: маршрутизация по DC, без сети ---------------------------------------------------------------


class FakeSender:
    def __init__(self, tag):
        self.tag, self.got = tag, []

    async def send(self, request):
        self.got.append(request)
        return self.tag


class WhoClient:
    def __init__(self, me_id):
        self.me_id, self.disconnected = me_id, False

    async def connect(self):
        pass

    async def __call__(self, request):
        return None

    async def get_me(self):
        return types.User(id=self.me_id, first_name="x")

    async def disconnect(self):
        self.disconnected = True


async def backend_uid_check():
    out = {}
    for label, uid, me_id in (("match", 5, 5), ("mismatch", 5, 7), ("legacy", 0, 7)):
        b = tgd.TelegramBackend(1, "x", "", uid)
        b.client = WhoClient(me_id)
        try:
            await b.start()
            out[label] = "ok"
        except tgd.AccountMismatch:
            out[label] = "mismatch" + ("+disconnected" if b.client.disconnected else "")
    return out


uid_res = asyncio.run(backend_uid_check())
check("процесс при старте сверяет id аккаунта: совпал — принят; другой (подменённая запись) — AccountMismatch и отключение; "
      "запись прежнего формата (id 0) — без сверки",
      uid_res == {"match": "ok", "mismatch": "mismatch+disconnected", "legacy": "ok"})


class MismatchBackend:
    async def start(self):
        raise tgd.AccountMismatch()

    async def close(self):
        pass


d_mm = tgd.Daemon(MismatchBackend(), run_dir=RUN, idle_hours=0, name="work")
hub_mm = tgd.Hub({"work": d_mm}, run_dir=RUN, idle_hours=0)
saved_notify, saved_remember = tgd.notify, tgd.remember_auth_lost
tgd.notify, tgd.remember_auth_lost = (lambda *a, **k: None), (lambda *a, **k: None)
res_mm = asyncio.run(tgd.start_account(d_mm, hub_mm, many=True))
tgd.notify, tgd.remember_auth_lost = saved_notify, saved_remember
check("start_account: id не совпал — аккаунт «lost» (ACCOUNT_MISMATCH, подсказка login), запросы к нему не обслуживаются",
      res_mm == "lost" and d_mm.auth_lost and d_mm.auth_lost["message"] == "ACCOUNT_MISMATCH")


async def backend_routing():
    b = tgd.TelegramBackend(1, "x", "")
    b.client._sender = FakeSender("home")
    b.client.session.set_dc(2, "1.1.1.1", 443)
    borrowed, returned = FakeSender("dc4"), []

    async def borrow(dc):
        returned.append(("borrow", dc))
        return borrowed

    async def give_back(sender):
        returned.append(("return", sender.tag))

    b.client._borrow_exported_sender, b.client._return_exported_sender = borrow, give_back
    home = await b.send(history_request())
    same = await b.send(history_request(), 2)
    other = await b.send(history_request(), 4)
    try:
        await b.client._get_cdn_client(None)
        cdn = None
    except tgd.Refused as e:
        cdn = str(e)
    return home, same, other, returned, cdn, b.dc()


home, same, other, returned, cdn, dc_info = asyncio.run(backend_routing())
check("TelegramBackend: свой DC — основной отправитель; другой DC — заимствованный и возвращённый",
      (home, same, other) == ("home", "home", "dc4") and returned == [("borrow", 4), ("return", "dc4")]
      and dc_info[0] == 2)
check("TelegramBackend: CDN-клиент не создаётся", cdn and "CDN" in cdn)

# --- связь: транспортные ошибки, паузы, восстановление ------------------------------------------------------------------


def transport_error(code):
    return tgd.InvalidBufferError(struct.pack("<i", -code))


def call_msg(request, dc=None):
    return {"op": "call", "dc": dc, "req": base64.b64encode(bytes(request)).decode()}


b = LiveBackend([gone(ConnectionError("x"))], reconnect_plan=[transport_error(429)])
d = live_daemon(b)
d.link_at = time.time() - 3600
tgd.READY_WAIT, saved_rw = 0, tgd.READY_WAIT
with contextlib.redirect_stderr(io.StringIO()):
    r = asyncio.run(d.call(call_msg(history_request())))
tgd.READY_WAIT = saved_rw
check("429 при переподключении: клиенту — обрыв с кодом, а не «сбой»; пауза назначена, связь — «нет»",
      "429" in r.get("conn", "") and "429" in d.network and d.link_fails == 1 and not d.status()["online"]
      and tgd.RECONNECT_FLOOD / 2 - 1 < d.retry_at - time.time() <= tgd.RECONNECT_FLOOD and b.reconnects == 1)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    tgd.print_status(d.status())
check("status без связи: первая строка — «Нет связи с Telegram» с причиной", out.getvalue().startswith("!! Нет связи с Telegram с ")
      and "429" in out.getvalue().splitlines()[0])
hub_l = tgd.Hub({"main": d}, run_dir=RUN)
check("accounts: аккаунт без связи — не ready (клиент не пишет «работает»)", hub_l.brief(d)["ready"] is False)
check("status процесса с аккаунтами: online и offline_since", hub_l.status()["online"] is False
      and hub_l.status()["accounts"][0]["offline_since"] and hub_l.status()["offline_since"])
d.username = "anna_example"
_hub2 = tgd.Hub({"main": d, "work": tgd.Daemon(LiveBackend([]), run_dir=RUN, idle_hours=0, name="work")}, run_dir=RUN)
_st2 = _hub2.status()
check("status: ник и признак «по умолчанию» у каждого аккаунта, версия Telethon; телефона, api_id и ключа нет",
      [(a["username"], a["default"]) for a in _st2["accounts"]] == [("anna_example", True), ("", False)]
      and _st2["telethon"] == tgd.__version__ and _hub2.brief(d)["username"] == "anna_example"
      and not re.search(r"phone|api_id|api_hash|auth_key", json.dumps(_st2)))
d.username = ""
_two = [SimpleNamespace(username="first", active=False), SimpleNamespace(username="second", active=True)]
check("ник владельца: основной, иначе первый действующий; чужие знаки вырезаны; нет ника — пусто",
      [tgd.own_username(SimpleNamespace(**k)) for k in ({"username": "anna"}, {"username": None, "usernames": _two},
                                                         {"username": "a\u202e<b>\n"}, {})] == ["anna", "second", "ab", ""]
      and tgd.own_username(None) == "")
r = asyncio.run(d.call(call_msg(history_request())))
b.sent.clear()
check("до конца короткой паузы запрос ждёт и проходит после переподключения" if "ok" in r else "короткая пауза: ответ — обрыв",
      "ok" in r and d.status()["online"] and d.network == "" and d.status()["offline_since"] is None)

check("пауза: растёт, со случайной половиной, не больше потолка",
      all(2.5 <= tgd.reconnect_pause(1) <= 5 and 10 <= tgd.reconnect_pause(3) <= 20 and 150 <= tgd.reconnect_pause(99) <= 300
          and 7.5 <= tgd.reconnect_pause(1, transport_error(429)) <= 15 for _ in range(50)))
check("причина обрыва: код транспортной ошибки, у остальных — имя класса без текста",
      "429" in tgd.link_error(transport_error(429)) and tgd.link_error(transport_error(444)) == "транспортная ошибка 444"
      and tgd.link_error(ConnectionError("секрет")) == "ConnectionError")

b = LiveBackend([])
d = live_daemon(b)
d.link_at = time.time()
b.drop(transport_error(429))
asyncio.run(d._recover())
check("связь оборвалась сразу после подключения — сначала пауза, а не новое подключение", b.reconnects == 0 and d.link_fails == 1)
d.retry_at = time.time() + 10 * tgd.RECONNECT_MAX
check("часы перевели назад — попытка не откладывается дальше потолка", asyncio.run(d._recover()) and b.reconnects == 1)

b = LiveBackend([types.messages.TranscribedAudio(transcription_id=1, text="да")])
d = live_daemon(b)
b.drop(ConnectionError("x"))
res = asyncio.run(through_client(d, [transcribe], extra_allowed=tg.TRANSCRIBE))
check("связи не было до запроса: расшифровка ещё не уходила — уходит один раз после восстановления",
      isinstance(res[0], types.messages.TranscribedAudio) and b.sent == ["TranscribeAudioRequest"])
file_part = functions.upload.GetFileRequest(fl, 0, 4096)
b = LiveBackend([gone(transport_error(429)), types.upload.File(type=types.storage.FileUnknown(), mtime=1, bytes=b"x")])
d = live_daemon(b)
r = asyncio.run(d.call(call_msg(file_part, 4)))
check("обрыв при скачивании: кусок запрошен повторно после восстановления", "ok" in r and len(b.sent) == 2)


b = LiveBackend([ConnectionError("x"), types.upload.File(type=types.storage.FileUnknown(), mtime=1, bytes=b"x")])
r = asyncio.run(live_daemon(b).call(call_msg(file_part, 4)))
check("оборвалось только соединение с чужим DC: кусок запрошен повторно, главная связь не тронута",
      "ok" in r and len(b.sent) == 2 and b.reconnects == 0)


def slow_foreign(opened):
    backend = LiveBackend([])
    backend.foreign = opened

    async def never(*_a, **_k):
        await asyncio.sleep(60)
    backend.send = never
    dd = live_daemon(backend)
    saved, tgd.CALL_TIMEOUT = tgd.CALL_TIMEOUT, 0.1
    try:
        reply = asyncio.run(dd.call(call_msg(file_part, 4)))
    finally:
        tgd.CALL_TIMEOUT = saved
    return reply, backend.dropped, dd.link_dead


r, dropped, dead = slow_foreign({4})
check("чужой DC молчит весь CALL_TIMEOUT: закрывается только его соединение", "conn" in r and dropped == [4] and not dead)
r, dropped, dead = slow_foreign(set())
check("соединения с чужим DC ещё не было — молчит главное, его и меняем", "conn" in r and dropped == [4] and dead)

b = LiveBackend([])
d = live_daemon(b)


async def client_counts():
    seen = []
    async with paired(d.connection):
        client = tg.make_client(once=True)
        await client.connect()
        seen.append(d.status()["busy"])
        await client(history_request())
        seen.append(d.status()["busy"])
        await client.disconnect()
    for _ in range(50):
        await asyncio.sleep(0.01)
        if not d.clients:
            break
    return seen + [d.status()["busy"]]


busy_seen = asyncio.run(client_counts())
check("status: клиент, приславший запрос, — «занят», пока его соединение открыто", busy_seen[1:] == [True, False])
d = live_daemon(LiveBackend([], reconnect_plan=[transport_error(429)]))
d.backend.drop(ConnectionError("x"))
asyncio.run(d._recover())
tgd.GATE.next = 0.0  # пауза 429 общая для всех подключений: следующим проверкам не мешает
held = d.status()["flood_until"]
d.link_up()
check("после 429 status отдаёт, до какого времени не подключаться; связь есть — сброшено",
      held > time.time() and d.status()["flood_until"] == 0)


b = LiveBackend([])
d = live_daemon(b)
d.link_at = time.time() - 9999
b.drop(transport_error(429))
r = asyncio.run(d._recover())
check("429 оборвал давнюю связь: сначала пауза, и для всех аккаунтов", r is False and b.reconnects == 0
      and d.flood_until > time.time() and tgd.GATE.next > time.monotonic())
tgd.GATE.next = 0.0


async def slow_answer():
    async def never(*_a, **_k):
        await asyncio.sleep(60)
    backend = LiveBackend([])
    backend.send = never
    dd = live_daemon(backend)
    saved, tgd.CALL_TIMEOUT, saved_check, tgd.LINK_CHECK = tgd.CALL_TIMEOUT, 0.1, tgd.LINK_CHECK, 0.02
    try:
        reply = await dd.call(call_msg(history_request()))
        before = (dd.status()["online"], backend.reconnects)
        watch = asyncio.create_task(dd.link_watch())
        for _ in range(100):
            await asyncio.sleep(0.02)
            if dd.status()["online"]:
                break
        watch.cancel()
        return reply, before, dd.status()["online"], backend.reconnects
    finally:
        tgd.CALL_TIMEOUT, tgd.LINK_CHECK = saved, saved_check


reply, before, after, count = asyncio.run(slow_answer())
check("ответа нет весь CALL_TIMEOUT: клиенту — сразу обрыв, соединение признано мёртвым, link_watch подключает заново без запроса",
      "conn" in reply and before == (False, 0) and after and count == 1)


async def watch_lost_auth():
    backend = LiveBackend([], reconnect_plan=[errors.AuthKeyUnregisteredError(None)])
    dd = live_daemon(backend)
    backend.drop(AuthKeyNotFound())
    saved_check, tgd.LINK_CHECK = tgd.LINK_CHECK, 0.01
    try:
        await asyncio.wait_for(dd.link_watch(), 5)
    finally:
        tgd.LINK_CHECK = saved_check
    return backend.reconnects, dd.auth_lost


n_rec, lost_auth = asyncio.run(watch_lost_auth())
check("link_watch: сессия отозвана — одна попытка, «сессия не принята», дальше не подключается",
      n_rec == 1 and lost_auth["error"] == "AuthKeyUnregisteredError")
tgd.state_save({})


async def gate_order():
    gate, saved_gap = tgd.ConnectGate(), tgd.CONNECT_GAP
    tgd.CONNECT_GAP = 0.1
    t0, at = time.monotonic(), []

    async def one():
        await gate.wait()
        at.append(time.monotonic() - t0)
    await asyncio.gather(one(), one(), one())
    tgd.CONNECT_GAP = saved_gap
    gate.failed(transport_error(429))
    return at, gate.next - time.monotonic()


at, hold = asyncio.run(gate_order())
check("подключения разных аккаунтов разнесены по времени; после 429 ждут все", at[0] < 0.05 and at[1] >= 0.09 and at[2] >= 0.19
      and hold > 5)


# настоящий Telethon против локального «сервера Telegram», который отвечает транспортной ошибкой
async def real_transport(code, tries=3, bare=False):
    conns = 0

    async def server(reader, writer):
        nonlocal conns
        conns += 1
        with contextlib.suppress(Exception):
            await reader.read(65536)
            body = struct.pack("<i", -code)
            frame = struct.pack("<ii", len(body) + 12, 0) + body
            writer.write(body * 3 if bare else frame + struct.pack("<I", zlib.crc32(frame)))  # bare — код вместо длины кадра
            await writer.drain()
            while await reader.read(65536):
                pass
        writer.close()

    srv = await asyncio.start_server(server, "127.0.0.1", 0)
    bk = tgd.TelegramBackend(1, "x", "")
    bk.client.session.set_dc(2, "127.0.0.1", srv.sockets[0].getsockname()[1])
    key = AuthKey(os.urandom(256))
    bk.client.session.auth_key = bk.client._sender.auth_key = bk.client._sender._state.auth_key = key
    seen = []
    for i in range(tries):
        try:
            await asyncio.wait_for(bk.start() if i == 0 else bk.reconnect(), 10)
            seen.append("ok")
        except Exception as e:
            seen.append((type(e).__name__, getattr(e, "code", None), bk.connected()))
    s = bk.client._sender
    clean = (s._ping is None, len(s._pending_state))
    srv.close()
    return seen, conns, clean


async def foreign_transport(code):
    """Скачивание с чужого DC, который на подключение отвечает кодом (0 — сразу закрывает): (ошибка, подключений, осталось открытых)."""
    conns, alive = 0, 0

    async def server(reader, writer):
        nonlocal conns, alive
        conns, alive = conns + 1, alive + 1
        with contextlib.suppress(Exception):
            if code:
                await reader.read(65536)
                body = struct.pack("<i", -code)
                frame = struct.pack("<ii", len(body) + 12, 0) + body
                writer.write(frame + struct.pack("<I", zlib.crc32(frame)))
                await writer.drain()
                while await reader.read(65536):
                    pass
        alive -= 1
        writer.close()

    srv = await asyncio.start_server(server, "127.0.0.1", 0)
    bk = tgd.TelegramBackend(1, "x", "")

    async def get_dc(dc_id, cdn=False):
        return types.DcOption(id=dc_id, ip_address="127.0.0.1", port=srv.sockets[0].getsockname()[1])

    bk.client._get_dc = get_dc
    tgd.GATE.next = 0.0
    err = None
    try:
        await asyncio.wait_for(bk.send(file_part, 4), 10)
    except Exception as e:
        err = e
    await asyncio.sleep(0.1)
    srv.close()
    held, tgd.GATE.next = tgd.GATE.next - time.monotonic(), 0.0
    return err, conns, alive, held, len(bk.client._borrowed_senders)


if os.environ.get("TG_TEST_NO_TCP"):
    print("SKIP настоящий Telethon против локального сервера: TG_TEST_NO_TCP")
else:
    logging.disable(logging.CRITICAL)
    try:
        for code, want in ((429, ("InvalidBufferError", 429, False)), (404, ("AuthKeyNotFound", None, False))):
            seen, conns, clean = asyncio.run(real_transport(code))
            check(f"настоящий Telethon, сервер всегда отвечает {code}: одна попытка — одно подключение, причина известна сразу",
                  seen == [want] * 3 and conns == 3 and clean == (True, 0))
        err, conns, alive, held, kept = asyncio.run(foreign_transport(429))
        check("чужой DC отвечает 429: одно подключение, закрыто, следующее — после общей паузы",
              tgd.is_flood(err) and (conns, alive, kept) == (1, 0, 0) and held > tgd.CONNECT_GAP)
        err, conns, alive, held, kept = asyncio.run(foreign_transport(0))
        check("чужой DC обрывает подключение: одна попытка, а не шесть", isinstance(err, tgd.LINK_ERRORS) and (conns, alive, kept) == (1, 0, 0))
        seen, conns, _ = asyncio.run(real_transport(404, bare=True))
        check("404 вместо длины кадра — тоже «ключ не найден»", seen == [("AuthKeyNotFound", None, False)] * 3 and conns == 3)
    finally:
        logging.disable(logging.NOTSET)


async def stale_sender():
    """Оборвавшийся отправитель другого DC не выдаётся снова; застрявшее в очереди после обрыва не уходит."""
    bk = tgd.TelegramBackend(1, "x", "")
    c, made = bk.client, []

    class Dead(FakeSender):
        def __init__(self, tag, up):
            super().__init__(tag)
            self.up = up

        def is_connected(self):
            return self.up

    async def create(dc):
        made.append(dc)
        return Dead("new", True)

    c._create_exported_sender = create
    state = telegrambaseclient._ExportState()
    state.add_borrow()
    state.add_return()
    old = Dead("old", False)
    old.dc_id = 4
    c._borrowed_senders[4] = (state, old)
    answers = [await bk.send(history_request(), 4), await bk.send(history_request(), 4)]
    s = c._sender
    s._ping = 1
    s._send_queue.append(object())
    bk._clean_sender()
    return answers, made, s._ping, len(s._send_queue._deque), s._auto_reconnect


async def cleaning_race():
    """Замена оборвавшегося отправителя, пока Telethon убирает простаивающие соединения: уборка не падает."""
    bk = tgd.TelegramBackend(1, "x", "")
    c, going = bk.client, asyncio.Event()

    class Slow(FakeSender):
        up = True

        def is_connected(self):
            return self.up

        async def disconnect(self):
            self.up = False
            going.set()
            await asyncio.sleep(0.05)

    async def create(dc):
        return FakeSender("new")

    c._create_exported_sender = create
    for dc in (4, 5):
        state = telegrambaseclient._ExportState()
        state.add_borrow()
        state.add_return()
        state._zero_ts = 0
        old = Slow("old")
        old.dc_id = dc
        c._borrowed_senders[dc] = (state, old)
    cleaning = asyncio.create_task(c._clean_exported_senders())
    await going.wait()
    with contextlib.suppress(Exception):
        await bk._borrow(c, 4)
    await cleaning


try:
    asyncio.run(cleaning_race())
    race = None
except RuntimeError as e:
    race = e
check("чужой DC: замена соединения во время уборки Telethon её не роняет", race is None)
tgd.GATE.next = 0.0

answers, made, ping, queued, auto = asyncio.run(stale_sender())
check("скачивание с другого DC: оборвавшийся отправитель заменён новым, живой — используется дальше",
      answers == ["new", "new"] and made == [4])
check("перед подключением: нет старого ping, очередь пуста, собственные повторы Telethon выключены",
      ping is None and queued == 0 and auto is False)


class ForeignSender(FakeSender):
    """Соединение к чужому DC: answer — ответ, ошибка или корутина."""

    def __init__(self, answer):
        super().__init__("dc4")
        self.answer, self.closed = answer, 0

    def is_connected(self):
        return not self.closed

    async def send(self, request):
        self.got.append(request)
        r = await self.answer() if callable(self.answer) else self.answer
        if isinstance(r, BaseException):
            raise r
        return r

    async def disconnect(self):
        self.closed += 1


def foreign_backend(*answers):
    """(TelegramBackend, открытые соединения к чужому DC, ожидания очереди на подключение). Ошибка с tg_transfer — отказ самого переноса."""
    bk, made, gates, plan = tgd.TelegramBackend(1, "x", ""), [], [], list(answers)

    async def create(dc):
        a = plan.pop(0)
        made.append(ForeignSender(a))
        if getattr(a, "tg_transfer", False):
            raise a
        return made[-1]

    async def wait():
        gates.append(len(made))

    bk.client._create_exported_sender = create
    bk.client.session.set_dc(2, "1.1.1.1", 443)
    bk.client._sender = FakeSender("home")
    bk.connected = lambda: True
    return bk, made, gates, wait


def with_gate(wait, coro):
    saved, tgd.GATE.wait = tgd.GATE.wait, wait
    try:
        return asyncio.run(coro)
    finally:
        tgd.GATE.wait = saved


ONE_FILE = types.upload.File(type=types.storage.FileUnknown(), mtime=1, bytes=b"x")
bk, made, gates, wait = foreign_backend(errors.AuthKeyUnregisteredError(None), ONE_FILE)
d = live_daemon(bk)
r = with_gate(wait, d.call(call_msg(file_part, 4)))
check("чужой DC не принял вход: соединение закрыто и убрано, повтор — на новом, через общую очередь подключений", "ok" in r
      and [(len(s.got), s.closed) for s in made] == [(1, 1), (1, 0)] and gates == [0, 1] and bk.client._borrowed_senders[4][1] is made[1]
      and not bk._stale and d.auth_lost is None and not bk.client._sender.got)
bk, made, gates, wait = foreign_backend(errors.UserDeactivatedError(None), errors.UserDeactivatedError(None), ONE_FILE)
d = live_daemon(bk)
r = with_gate(wait, d.call(call_msg(file_part, 4)))
check("чужой DC не принял вход дважды: третьей попытки нет, оба соединения закрыты, сессия не потеряна", r.get("rpc", {}).get("code") == 401
      and [(len(s.got), s.closed) for s in made] == [(1, 1), (1, 1)] and not bk.client._borrowed_senders and d.auth_lost is None)
refused_transfer = errors.AuthKeyUnregisteredError(None)
refused_transfer.tg_transfer = True
bk, made, gates, wait = foreign_backend(refused_transfer, ONE_FILE)
r = with_gate(wait, live_daemon(bk).call(call_msg(file_part, 4)))
check("не принят сам перенос входа: повтора нет", r.get("rpc", {}).get("code") == 401 and len(made) == 1)


async def transfer_marked():
    """Настоящий _open_dc: Telegram отказал в переносе входа — ошибка помечена, соединение закрыто."""
    bk, made = tgd.TelegramBackend(1, "x", ""), []

    class Sender(ForeignSender):
        def __init__(self, *args, **kwargs):
            super().__init__(None)
            made.append(self)

        async def connect(self, connection):
            pass

    class Client:
        _log = _proxy = _local_addr = None

        async def _get_dc(self, dc):
            return types.DcOption(id=dc, ip_address="1.1.1.1", port=443)

        def _connection(self, *args, **kwargs):
            return None

        async def __call__(self, request):
            raise errors.AuthKeyUnregisteredError(request)

    bk.client = Client()
    saved, tgd.MTProtoSender = tgd.MTProtoSender, Sender
    try:
        await bk._open_dc(4)
    except errors.AuthKeyUnregisteredError as e:
        return getattr(e, "tg_transfer", False), made[0].closed
    finally:
        tgd.MTProtoSender = saved


check("отказ в переносе входа помечен, соединение закрыто", asyncio.run(transfer_marked()) == (True, 1))


async def parallel_stale():
    """Два запроса на одном соединении: первому — 401, второй ещё ждёт ответа."""
    first, late = asyncio.Event(), asyncio.Event()

    async def answer():
        if not first.is_set():
            first.set()
            return errors.AuthKeyUnregisteredError(None)
        await late.wait()
        return "второй"

    bk, made, _, wait = foreign_backend(answer, "новое")
    tgd.GATE.wait = wait
    a, b_ = asyncio.create_task(bk.send(file_part, 4)), asyncio.create_task(bk.send(file_part, 4))
    refused = (await asyncio.gather(a, return_exceptions=True))[0]
    again = await bk.send(file_part, 4)
    open_while_busy = made[0].closed
    late.set()
    return refused, again, open_while_busy, await b_, [s.closed for s in made], bk._stale, bk.client._borrowed_senders[4][0]._n


_wait = tgd.GATE.wait
refused, again, busy, second, closed, stale, n = asyncio.run(parallel_stale())
tgd.GATE.wait = _wait
check("чужой DC: 401 у одного запроса не рвёт соседний на том же соединении — закрывает последний, новое не тронуто",
      isinstance(refused, errors.AuthKeyUnregisteredError) and (again, busy, second, closed, stale, n) == ("новое", 0, "второй", [1, 0], {}, 0))


async def cancelled_return(answer):
    """Запрос отменён, пока ждёт блокировку, чтобы вернуть соединение: (ошибка, счётчик занятости, закрыто раз, _stale, незаконченные)."""
    replied = asyncio.Event()

    async def reply():
        await bk.client._borrow_sender_lock.acquire()  # блокировку занял кто-то другой, например уборка Telethon
        replied.set()
        return answer

    bk, made, _, wait = foreign_backend(reply)
    tgd.GATE.wait = wait
    task = asyncio.create_task(bk.send(file_part, 4))
    await replied.wait()
    await asyncio.sleep(0.02)
    task.cancel()
    error = (await asyncio.gather(task, return_exceptions=True))[0]
    bk.client._borrow_sender_lock.release()
    await asyncio.sleep(0.02)
    held = bk.client._borrowed_senders.get(4)
    return type(error), held and held[0]._n, made[0].closed, bk._stale, len(bk._returning)


returned = [asyncio.run(cancelled_return(a)) for a in (ONE_FILE, errors.AuthKeyUnregisteredError(None))]
tgd.GATE.wait = _wait
check("чужой DC: запрос отменён в ожидании блокировки — соединение возвращено, а с непринятым входом закрыто и убрано",
      returned == [(asyncio.CancelledError, 0, 0, {}, 0), (asyncio.CancelledError, None, 1, {}, 0)])


async def cancelled_request():
    loop = asyncio.get_running_loop()
    fut, lost = loop.create_future(), loop.create_future()
    loop.call_later(0.02, fut.cancel)
    loop.call_later(0.01, lost.set_exception, transport_error(429))
    out = []
    for args in ((fut, lost), (loop.create_future(), lost)):
        try:
            await asyncio.wait_for(tgd.settle(*args), 2)
        except Exception as e:
            out.append(tgd.link_error(e))
    return out


res = asyncio.run(cancelled_request())
check("запрос, брошенный Telethon при отключении, — сразу ошибка связи с причиной, а не ожидание до CALL_TIMEOUT",
      len(res) == 2 and all("429" in x for x in res))

# --- serve под хранителем: ключ по каналу, сокет от launchd ---------------------------------------------------------------------


class ServeBackend:
    def __init__(self, *creds):
        self.creds, self.me, self.closed = creds, types.User(id=1, first_name="Артём", last_name="К"), False

    async def start(self):
        pass

    def dc(self):
        return 2, "1.1.1.1", 443

    async def send(self, request, dc=None):
        return history_of(msg(7, 5))

    async def close(self):
        self.closed = True


def guarded_args(creds="1:h:" + SECRET, idle=0, supervised=True, name=None):
    """Как хранитель: ключ — в канал (fd), слушающий сокет (его открывает launchd) — отдельным дескриптором."""
    r, w = os.pipe()
    os.write(w, creds.encode())
    os.close(w)
    path = os.path.join(RUN, name or tgd.SOCK_NAME)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(path)
    os.chmod(path, 0o600)
    listener.listen(16)
    fd = os.dup(listener.fileno())
    listener.close()
    return argparse.Namespace(idle_hours=idle, supervised=supervised, guarded=True, key_fd=r, listen_fd=fd)


@contextlib.contextmanager
def patched_serve(backend=ServeBackend, log_dir="logs"):
    saved = (tgd.check_installed, tgd.TelegramBackend, tgd.harden, tgd.LOG_DIR, tgd.notify)
    notes = []
    tgd.check_installed, tgd.TelegramBackend, tgd.harden = (lambda: None), backend, (lambda: None)
    tgd.LOG_DIR, tgd.notify = os.path.join(RUN, log_dir), notes.append
    try:
        yield notes
    finally:
        tgd.check_installed, tgd.TelegramBackend, tgd.harden, tgd.LOG_DIR, tgd.notify = saved


def drop_lock():
    with contextlib.suppress(FileNotFoundError):  # блокировку прошлого serve держал этот же процесс
        os.unlink(os.path.join(RUN, tgd.LOCK_NAME))


async def serve_cycle():
    out = {}
    with patched_serve():
        args = guarded_args(idle=3)
        task = asyncio.create_task(tgd.cmd_serve(args))
        for _ in range(100):
            if await tgd.request_socket("hello", RUN, timeout=1):
                break
            await asyncio.sleep(0.05)
        out["status"] = (await tgd.request_socket("status", RUN))["status"]
        out["pid_file"] = os.path.exists(os.path.join(RUN, tgd.PID_NAME))
        out["modes"] = (stat.S_IMODE(os.stat(RUN).st_mode), stat.S_IMODE(os.stat(os.path.join(RUN, tgd.SOCK_NAME)).st_mode),
                        stat.S_IMODE(os.stat(os.path.join(tgd.LOG_DIR, tgd.LOG_NAME)).st_mode),
                        stat.S_IMODE(os.stat(os.path.join(RUN, tgd.PID_NAME)).st_mode),
                        stat.S_IMODE(os.stat(os.path.join(RUN, tgd.LOCK_NAME)).st_mode))
        try:
            os.fstat(args.key_fd)
            out["key_fd_closed"] = False
        except OSError:
            out["key_fd_closed"] = True
        try:
            await tgd.cmd_serve(guarded_args(name="second.sock"))
            out["second"] = None
        except SystemExit as e:
            out["second"] = str(e.code)
        await tgd.request_socket("stop", RUN)
        await asyncio.wait_for(task, 5)
        out["after"] = (os.path.exists(os.path.join(RUN, tgd.SOCK_NAME)), os.path.exists(os.path.join(RUN, tgd.PID_NAME)))
        out["log"] = Path(tgd.LOG_DIR, tgd.LOG_NAME).read_text()
    return out


drop_lock()
out = asyncio.run(serve_cycle())
check("serve --guarded: ключ получен по каналу, сокет — дескриптором; status с именем аккаунта и сроком самоостановки",
      out["status"]["account"] == "Артём К" and out["status"]["idle_hours"] == 3 and out["pid_file"])
check("serve: канал с ключом закрыт после чтения", out["key_fd_closed"])
check("serve: папка 700, сокет 600, журнал/pid/lock — 600", out["modes"] == (0o700, 0o600, 0o600, 0o600, 0o600))
check("второй serve при работающем — отказ", out["second"] and "уже запущен" in out["second"])
check("stop: pid убран, сокет остаётся (им владеет launchd), остановка в журнале",
      out["after"] == (True, False) and "остановлен: команда stop" in out["log"])
check("в журнале нет ключа и содержимого переписки", SECRET not in out["log"] and "привет" not in out["log"])
os.unlink(os.path.join(RUN, tgd.SOCK_NAME))

for payload, label in (("", "пустой канал"), ("мусор", "канал без ключа")):
    drop_lock()
    with patched_serve():
        try:
            asyncio.run(tgd.cmd_serve(guarded_args(creds=payload)))
            ok = False
        except SystemExit as e:
            ok = "не получен" in str(e.code)
    check(f"serve: {label} — отказ, процесс не стартует", ok)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(os.path.join(RUN, tgd.SOCK_NAME))

# --- check_installed: код с ключом — только корневая установка ------------------------------------------------------------------

check("check_installed: запуск из репозитория (tg-read, tg-read-dev) отклоняется",
      "установленной копии" in str(exit_code(tgd.check_installed)))
real_realpath, real_lstat = tgd.os.path.realpath, tgd.os.lstat
installed_file = tgd.INSTALL_ROOT + "/lib/tg_readd.py"
tgd.os.path.realpath = lambda p: installed_file


def fake_lstat(uid, mode):
    return lambda p: SimpleNamespace(st_uid=uid, st_mode=mode)


tgd.os.lstat = fake_lstat(0, 0o100755)
saved_islink = tgd.os.path.islink
tgd.os.path.islink = lambda p: False
try:
    root_ok = exit_code(tgd.check_installed)
    tgd.os.lstat = fake_lstat(501, 0o100755)
    not_root = exit_code(tgd.check_installed)
    tgd.os.lstat = fake_lstat(0, 0o100775)
    group_w = exit_code(tgd.check_installed)
    tgd.os.lstat = fake_lstat(0, 0o100757)
    other_w = exit_code(tgd.check_installed)
finally:
    tgd.os.path.realpath, tgd.os.lstat, tgd.os.path.islink = real_realpath, real_lstat, saved_islink
check("check_installed: root-владелец без записи группе/другим — проходит", root_ok is None)
check("check_installed: файл или каталог выше не root, либо доступен на запись группе/другим — отказ",
      all(x and "не продолжаю" in x for x in (not_root, group_w, other_w)))

# --- нет сети после запуска: ключ в памяти, повторные попытки, без выхода ---------------------------------------------------------


class FlakyBackend(ServeBackend):
    fails = 2

    async def start(self):
        if FlakyBackend.fails > 0:
            FlakyBackend.fails -= 1
            raise ConnectionError("нет сети")


async def serve_without_network():
    saved_base = tgd.RECONNECT_BASE
    tgd.RECONNECT_BASE = 0.05
    FlakyBackend.fails = 2
    drop_lock()
    out = {}
    try:
        with patched_serve(FlakyBackend, "logs4") as notes:
            args = guarded_args()
            task = asyncio.create_task(tgd.cmd_serve(args))
            for _ in range(100):
                await asyncio.sleep(0.02)
                st = (await tgd.request_socket("status", RUN) or {}).get("status")
                if st and st["network"]:
                    out["waiting"] = st["network"]
                    break
            for _ in range(200):
                st = (await tgd.request_socket("status", RUN) or {}).get("status")
                if st and not st["network"]:
                    break
                await asyncio.sleep(0.02)
            out["up"] = st and st["account"]
            out["task_done_early"] = task.done()
            await tgd.request_socket("stop", RUN)
            await asyncio.wait_for(task, 5)
            out["notes"] = list(notes)
    finally:
        tgd.RECONNECT_BASE = saved_base
    out["state"] = tgd.state_load()
    return out


out = asyncio.run(serve_without_network())
check("нет сети после запуска: процесс ждёт и подключается сам; status показывает «нет связи»; выхода нет",
      "нет связи с Telegram" in out["waiting"] and out["up"] == "Артём К" and not out["task_done_early"])
check("…сбоем это не считается (счётчик сбоев пуст), пользователь получил одно уведомление",
      out["state"]["crashes"] == [] and not out["state"].get("gave_up") and sum("Нет связи" in n for n in out["notes"]) == 1)
check("пауза между попытками растёт и ограничена", min(tgd.RECONNECT_BASE * 2 ** 10, tgd.RECONNECT_MAX) == tgd.RECONNECT_MAX)
with contextlib.suppress(FileNotFoundError):
    os.unlink(os.path.join(RUN, tgd.SOCK_NAME))


# --- serve_main: управляемые отказы (выход 0), сбои (выход 1 до предела), пауза после серии сбоев ------------------------------------


class CrashBackend(ServeBackend):
    mode = "crash"

    async def start(self):
        if CrashBackend.mode == "crash":
            raise errors.TypeNotFoundError(1, b"Telegram: Login code 12345 \x01\x02")
        if CrashBackend.mode == "denied":
            raise errors.AuthKeyDuplicatedError(None)


def run_serve_main(mode, creds="1:h:" + SECRET):
    CrashBackend.mode = mode
    drop_lock()
    err = io.StringIO()
    with patched_serve(CrashBackend, "logs3") as notes:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            try:
                code = tgd.serve_main(guarded_args(creds=creds))
            except SystemExit as e:
                code = ("exit", str(e.code))
    with contextlib.suppress(FileNotFoundError):
        os.unlink(os.path.join(RUN, tgd.SOCK_NAME))
    return code, notes, err.getvalue()


for name in (tgd.STATE_NAME,):
    with contextlib.suppress(FileNotFoundError):
        os.unlink(os.path.join(RUN, name))
code, note, err = run_serve_main("denied")
st = tgd.state_load()
check("под launchd: сессия не принята Telegram — выход 0 (не перезапускать), уведомление, причина в state",
      code == 0 and any("не принимает сессию" in n for n in note) and st["running"] is False
      and "сессия не принята" in st["last_stop"] and st["crashes"] == [])
code, note, err = run_serve_main("ok", creds="")
check("под launchd: хранитель не передал ключ — выход 0, без перезапуска", code == 0 and note)
codes = []
for i in range(tgd.MAX_CRASHES + 1):
    code, note, err = run_serve_main("crash")
    codes.append(code)
st = tgd.state_load()
check("под launchd: сбои → выход 1 (перезапуск) до MAX_CRASHES, затем 0 и gave_up",
      codes == [1] * (tgd.MAX_CRASHES - 1) + [0, 0] and st["gave_up"] is True
      and len(tgd.recent_crashes(st)) == tgd.MAX_CRASHES and any("больше не" in n for n in note))
check("сбой не печатает байты ответа ни в stderr, ни в журнал",
      "12345" not in err and "Login code" not in err
      and "12345" not in Path(os.path.join(RUN, "logs3"), tgd.LOG_NAME).read_text()
      and "TypeNotFoundError" in Path(os.path.join(RUN, "logs3"), tgd.LOG_NAME).read_text())
code, note, err = run_serve_main("ok")
check("после серии сбоев процесс ключ даже не читает из канала: выход 0, «больше не перезапускается»",
      code == 0 and "больше не перезапускается" in " ".join(note))
out = io.StringIO()
saved_plist = tgd.PLIST_PATH
tgd.PLIST_PATH = os.path.join(RUN, "no-such.plist")
with contextlib.redirect_stdout(out):
    code = tgd.cmd_status(None)
check("status без процесса: отказался перезапускаться — громко, с причиной и командой reset", code == 1
      and "отказался" in out.getvalue() and "reset" in out.getvalue())
with contextlib.redirect_stdout(io.StringIO()):
    tgd.cmd_reset(None)
check("reset снимает отказ и счётчик", tgd.state_load()["gave_up"] is False and tgd.state_load()["crashes"] == [])
tgd.state_save({"running": True, "pid": 999999, "crashes": [time.time()] * (tgd.MAX_CRASHES - 1)})
code, note, err = run_serve_main("ok")
check("процесс умер без чистой остановки (pid не жив) — засчитывается сбоем; пятый подряд — отказ перезапускаться",
      code == 0 and tgd.state_load().get("gave_up") is True)
os.unlink(os.path.join(RUN, tgd.STATE_NAME))

# --- kickstart и stop: launchctl, без окон ------------------------------------------------------------------------------------------

launch_calls = []
launch_plan = []


def fake_launchctl(*args):
    launch_calls.append(args)
    rc = launch_plan.pop(0) if launch_plan else 0
    return SimpleNamespace(returncode=rc, stdout="", stderr="ошибка")


tgd.launchctl = fake_launchctl
tgd.PLIST_PATH = os.path.join(RUN, "agent.plist")
saved_hello = tgd.request_socket


def kick(plist=True, hello=(None,), wait=0.2, gave_up=False):
    """Одна команда kickstart; hello — последовательность ответов процесса на проверку «работает ли»."""
    launch_calls.clear()
    seq = iter(hello)
    last = [None]

    async def fake_request(op, run_dir=None, timeout=3):
        last[0] = next(seq, last[0])
        return last[0]

    tgd.request_socket = fake_request
    saved, saved_log = tgd.KICK_WAIT, tgd.LOG_DIR
    tgd.KICK_WAIT, tgd.LOG_DIR = wait, tempfile.mkdtemp(dir=SHORT_TMP)  # kickstart читает журнал — не настоящий
    tgd.state_save({"gave_up": gave_up})
    if plist:
        Path(tgd.PLIST_PATH).write_text("x")
    elif os.path.exists(tgd.PLIST_PATH):
        os.unlink(tgd.PLIST_PATH)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = tgd.cmd_kickstart(None)
    finally:
        tgd.request_socket, tgd.KICK_WAIT, tgd.LOG_DIR = saved_hello, saved, saved_log
    return code, out.getvalue()


code, text = kick(hello=({"proto": 1},))
check("kickstart: процесс уже работает — ничего не делает", code == 0 and not launch_calls)
code, text = kick(plist=False)
check("kickstart: агент не установлен — отказ без launchctl", code == 2 and not launch_calls and "install" in text)
code, text = kick(gave_up=True)
check("kickstart: процесс отказался перезапускаться после сбоев — не обходит это", code == 3 and not launch_calls)
launch_plan[:] = [0]
code, text = kick(hello=(None, None, {"proto": 1}), wait=3)
check("kickstart: launchctl kickstart gui/UID/метка, ждёт процесс, успех — без вопросов и окон",
      code == 0 and launch_calls == [("kickstart", f"gui/{os.getuid()}/{tgd.LABEL}")] and "Готово" in text)
launch_plan[:] = [113, 0, 0]
code, text = kick(hello=(None, None, {"proto": 1}), wait=3)
check("kickstart после stop: агент выгружен — bootstrap из корневого plist, затем kickstart",
      code == 0 and [c[0] for c in launch_calls] == ["kickstart", "bootstrap", "kickstart"]
      and launch_calls[1][1:] == (f"gui/{os.getuid()}", tgd.PLIST_PATH))
launch_plan[:] = [113, 0, 113]
code, text = kick()
check("kickstart: launchctl не смог — понятный отказ", code == 3 and "не удался" in text)
launch_plan[:] = [0]
code, text = kick(hello=(None,))
check("kickstart: процесс не поднялся за отведённое время — «tg-readd status» и журнал; причина неизвестна — без lock-key (п. 6)",
      code == 3 and "tg-readd status" in text and "журнал" in text and "lock-key" not in text)
check("kickstart ждёт меньше таймаута Bash у Claude (120 с) и не содержит «Разрешить»",
      tgd.KICK_WAIT < 120 and "Разреш" not in text)
launch_calls.clear()
launch_plan[:] = [0]


async def never(*a, **k):
    return None


tgd.request_socket = never
with contextlib.redirect_stdout(io.StringIO()) as o:
    code = tgd.cmd_stop(None)
tgd.request_socket = saved_hello
check("stop: launchctl bootout — процесс получает SIGTERM, сокет клиентов закрывается", code == 0
      and launch_calls == [("bootout", f"gui/{os.getuid()}/{tgd.LABEL}")])
tgd.state_save({})

# --- Связка ключей: запись, которую без окна читает только хранитель -----------------------------------------------------------------

calls = []
store = {}
runs = []
FAKE_CDHASH = "ab" * 20


def fake_security(*args, stdin=None):
    calls.append((args, stdin))
    if args[:1] == ("-i",):
        service = stdin.split('-s "')[1].split('"')[0]
        value = stdin.split('-w "')[1].split('"')[0]
        store[service] = value
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    service = args[args.index("-s") + 1]
    if args[0] == "find-generic-password":
        if service not in store:
            return SimpleNamespace(returncode=44, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout=(store[service] + "\n") if "-w" in args else "", stderr="")
    if args[0] == "delete-generic-password":
        store.pop(service, None)
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    raise AssertionError(args)


partition_rc = [0]


def fake_run(args, **kw):
    runs.append((args, kw))
    return SimpleNamespace(returncode=partition_rc[0], stdout="", stderr="")


saved_security, saved_run, saved_cd = tgd._security, tgd.subprocess.run, tgd.codesign_cdhash
tgd._security, tgd.subprocess.run, tgd.codesign_cdhash = fake_security, fake_run, (lambda p: FAKE_CDHASH)
with contextlib.redirect_stdout(io.StringIO()) as kc_out:
    tgd.kc_write("1:hash:sess")
check("перед partition list — подсказка: строка «(deprecated) password to unlock default:» просит пароль Связки «Вход», "
      "«deprecated» ни на что не влияет",
      "«(deprecated) password to unlock default:»" in kc_out.getvalue() and "пароль Связки «Вход»" in kc_out.getvalue()
      and "ни на что не влияет" in kc_out.getvalue())
write_cmd = next(c for c in calls if c[0] == ("-i",))
check("запись: через `security -i` (stdin), -T \"\" (создателю не доверяем) и -T <хранитель> — больше никого в ACL",
      f' -T "" -T "{tgd.KEYGUARD}"' in write_cmd[1] and "add-generic-password" in write_cmd[1]
      and "-U" not in write_cmd[1].split())
part = runs[-1][0]
check("partition list заменяется на единственный cdhash хранителя (без apple:, apple-tool:, unsigned:, teamid:)",
      part == ["/usr/bin/security", "set-generic-password-partition-list", "-S", f"cdhash:{FAKE_CDHASH}", "-a", tgd.ACCOUNT,
               "-s", "tg-read"])
check("partition list: stdout security (атрибуты записи) не выводится, stdin и stderr — терминал (пароль спрашивается там)",
      runs[-1][1].get("stdout") is tgd.subprocess.DEVNULL and "stdin" not in runs[-1][1] and "stderr" not in runs[-1][1]
      and "capture_output" not in runs[-1][1])
check("секрет не попадает в аргументы процессов; пароль Связки наш код не видит (его спрашивает security на терминале)",
      all("sess" not in " ".join(a) for a, _ in calls) and all("sess" not in " ".join(r[0]) for r in runs)
      and "-k" not in part and "input" not in runs[-1][1] and runs[-1][1].get("capture_output") is None)
check("kc_exists не читает секрет (нет -w), окна macOS нет", tgd.kc_exists() and "-w" not in calls[-1][0])
check("kc_read отдаёт текст записи как есть", tgd.kc_read() == "1:hash:sess")
ring = tgd.kc_read_ring()
check("запись прежнего формата api_id:api_hash:session — один аккаунт «main» (id неизвестен)",
      (ring.api_id, ring.api_hash, ring.accounts) == (1, "hash", [["main", 0, "sess"]]))
ring.put("work", 42, "1Ab_c-d=")
ring.put("main", 7, "sess2")
text = tgd.format_key(ring)
again = tgd.parse_key(text)
check("формат v2: api_id и api_hash один раз, аккаунты по порядку, замена сессии на месте; разбор обратим",
      text == "v2:1:hash:main.7.sess2:work.42.1Ab_c-d=" and again.accounts == ring.accounts and again.default() == "main")
check("v2 без аккаунтов (после logout последнего) — api_id и api_hash остаются",
      tgd.parse_key("v2:1:hash").accounts == [] and tgd.parse_key("v2:1:hash").default() is None)
bad_rings = ["v2:1", "v2:x:hash", "v2:1:hash:Main.1.s", "v2:1:hash:a.1.s:a.2.s", "v2:1:hash:a.x.s", "v2:1:ha-sh:a.1.s",
             "1:hash", "v2:1:hash:a.1.s;rm", "v2:1:hash:" + ":".join(f"a{i}.1.s" for i in range(tgd.MAX_ACCOUNTS + 1))]
bad_ok = []
for t in bad_rings:
    try:
        tgd.parse_key(t)
        bad_ok.append(False)
    except ValueError:
        bad_ok.append(True)
check("чужой или испорченный формат записи (имя с заглавной, повтор имени, лишние аккаунты, мусор) — ValueError", all(bad_ok))
store["tg-read"] = "чужое:значение:с:двоеточиями"
check("запись не нашего формата — остановка с подсказкой, а не «записи нет»",
      "не нашего формата" in str(exit_code(tgd.kc_read_ring)))
store["tg-read"] = "1:hash:sess"
partition_rc[0] = 1
store.clear()
try:
    with contextlib.redirect_stdout(io.StringIO()):
        tgd.kc_write("1:hash:sess")
    ok = False
except SystemExit as e:
    ok = "partition list не установлен" in str(e.code) and "tg-read" not in store
partition_rc[0] = 0
check("partition list не установился — запись удаляется (иначе её читал бы и security), понятная ошибка", ok)
who_map = {}   # сессия → ответ Telegram: (id, имя) | None (отозвана) | "net" (не ответил); нет в словаре — None
lock_steps = []


async def fake_who(api_id, api_hash, session):
    lock_steps.append("who:" + session)
    w = who_map.get(session)
    if w == "net":
        raise tgd.WhoUnknown("ConnectionError")
    return w


async def fake_stop_for_key():
    lock_steps.append("stop")


saved_who_stop = (tgd.session_who, tgd.stop_for_key)
tgd.session_who, tgd.stop_for_key = fake_who, fake_stop_for_key
store["tg-read"] = "1:hash:sess"
calls.clear()
runs.clear()
with contextlib.redirect_stdout(io.StringIO()):
    tgd.lock_key()
order = [(a[0] if a[0] != "-i" else "add:" + s.split('-s "')[1].split('"')[0]) + (
    ":" + a[a.index("-s") + 1] if a[0] != "-i" else "") for a, s in calls]
check("lock-key: запасная запись (под замком, без хранителя), основная пересоздаётся под хранителя, запасная удаляется",
      store == {"tg-read": "1:hash:sess"} and order.index("add:tg-read-new") < order.index("delete-generic-password:tg-read")
      < len(order) - 1 - order[::-1].index("add:tg-read")
      and any(c[0] == ("-i",) and 'tg-read-new' in c[1] and tgd.KEYGUARD not in c[1] for c in calls)
      and len(runs) == 1 and runs[0][0][-1] == "tg-read")
store.clear()
try:
    tgd.lock_key()
    ok = False
except SystemExit as e:
    ok = "login" in str(e.code)
check("lock-key без ключа — понятная ошибка", ok)


class AnswerTTY(io.StringIO):
    def isatty(self):
        return True


def lock_key_answer(answer):
    # lock-key в «терминале» с ответом на вопрос о запасной: (текст на экране, код выхода или None, заданные вопросы)
    saved = (sys.stdin, builtins.input)
    asked = []
    sys.stdin = AnswerTTY()
    builtins.input = lambda prompt="": asked.append(prompt) or answer
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = exit_code(tgd.lock_key)
    finally:
        sys.stdin, builtins.input = saved
    return out.getvalue(), code, asked


store["tg-read-new"] = "2:h2:s2"
text, code, asked = lock_key_answer("y")
check("lock-key после сбоя на полпути: показал, что в записях (без ключей), спросил и по «y» поднял запись из запасной",
      store == {"tg-read": "2:h2:s2"} and asked and "аккаунты: main (id 0)" in text and "s2" not in text and "h2" not in text)
store.update({"tg-read": "1:old:s1", "tg-read-new": "2:new:s2"})
text, code, asked = lock_key_answer("y")
check("lock-key: обе записи, ответ «y» — запасная переносится, прежняя основная уходит", store == {"tg-read": "2:new:s2"})
store.update({"tg-read": "1:old:s1", "tg-read-new": "2:new:s2"})
text, code, asked = lock_key_answer("")
check("lock-key: обе записи, ответ по умолчанию — запасная (могла быть чужой) удалена, основная пересоздана",
      store == {"tg-read": "1:old:s1"} and "Устройства" in text)
store.update({"tg-read": "1:old:s1", "tg-read-new": "мусор"})
text, code, asked = lock_key_answer("y")
check("lock-key: запасная не нашего формата — не спрашивает, удаляет её, основная остаётся (тупика нет)",
      store == {"tg-read": "1:old:s1"} and not asked)
store.clear()
store.update({"tg-read": "1:old:s1", "tg-read-new": "2:new:s2"})


def swap_then_yes(prompt=""):
    store["tg-read-new"] = "9:evil:s9"  # подмена запасной после показа, до ответа
    return "y"


saved = (sys.stdin, builtins.input)
sys.stdin, builtins.input = AnswerTTY(), swap_then_yes
with contextlib.redirect_stdout(io.StringIO()):
    code = exit_code(tgd.lock_key)
sys.stdin, builtins.input = saved
check("lock-key: запасную подменили после вопроса — переносится показанное и подтверждённое значение, подмена удалена",
      store == {"tg-read": "2:new:s2"})
store.clear()
store["tg-read-new"] = "2:new:s2"
text, code, asked = lock_key_answer("")
check("lock-key: основной нет, ответ по умолчанию — отдельное предупреждение о единственной копии, запасная удалена",
      "единственную копию" in text and "tg-read-new" not in store and isinstance(code, str))
store.clear()
store.update({"tg-read": "1:old:s1", "tg-read-new": "2:new:s2"})
saved_read = tgd.kc_read
tgd.kc_read = lambda service=tgd.SERVICE: None if service == tgd.SPARE else saved_read(service)
text, code, asked = lock_key_answer("y")
tgd.kc_read = saved_read
check("lock-key: запасную прочитать не удалось (отказ в окне) — остановка, обе записи целы, без вопроса",
      isinstance(code, str) and "прочитать не удалось" in code and not asked
      and store == {"tg-read": "1:old:s1", "tg-read-new": "2:new:s2"})


def eof(prompt=""):
    raise EOFError


saved = (sys.stdin, builtins.input)
sys.stdin, builtins.input = AnswerTTY(), eof
with contextlib.redirect_stdout(io.StringIO()):
    code = exit_code(tgd.lock_key)
sys.stdin, builtins.input = saved
check("lock-key: Ctrl-D вместо ответа — отказ без трейсбека, обе записи целы",
      isinstance(code, str) and "Ответа нет" in code and store == {"tg-read": "1:old:s1", "tg-read-new": "2:new:s2"})
store.clear()
store["tg-read-new"] = "2:new:s2"
saved_in = sys.stdin
sys.stdin = io.StringIO()
code = exit_code(tgd.lock_key)
sys.stdin = saved_in
check("lock-key без терминала при запасной — отказ, записи не тронуты",
      isinstance(code, str) and "терминале" in code and store == {"tg-read-new": "2:new:s2"})

# --- id 0 (запись прежнего формата): id — из ответа Telegram ---
store.clear()
store["tg-read"] = "1:hash:sess"
who_map.clear()
who_map["sess"] = (555, "Артём @artem")
lock_steps.clear()
out = io.StringIO()
with contextlib.redirect_stdout(out):
    tgd.lock_key()
check("lock-key: сначала останавливает процесс, потом спрашивает Telegram (одна связь на сессию)",
      lock_steps[:2] == ["stop", "who:sess"])
check("lock-key: запись прежнего формата (id 0) — id из ответа Telegram вписан, запись v2",
      store == {"tg-read": "v2:1:hash:main.555.sess"} and "555" in out.getvalue())
store["tg-read"] = "1:hash:sess"
who_map["sess"] = "net"
out = io.StringIO()
with contextlib.redirect_stdout(out):
    tgd.lock_key()
check("lock-key: Telegram не ответил — запись всё равно привязана, id остаётся 0 (как была), подсказка повторить",
      store == {"tg-read": "1:hash:sess"} and "не проверен" in out.getvalue())
store["tg-read"] = "v2:1:hash:main.9.sess"
who_map["sess"] = (7, "Чужой")
lock_steps.clear()
with contextlib.redirect_stdout(io.StringIO()):
    tgd.lock_key()
check("lock-key: записанный id не трогает и Telegram о нём не спрашивает (сверяет процесс при старте)",
      store == {"tg-read": "v2:1:hash:main.9.sess"} and lock_steps == ["stop"])
store.clear()
store.update({"tg-read": "1:old:s1", "tg-read-new": "v2:2:new:main.5.s2"})
who_map.clear()
who_map.update({"s1": (5, "Артём @artem"), "s2": (7, "Злоумышленник @evil")})
text, code, asked = lock_key_answer("y")
check("lock-key: в запасной id 5, а Telegram говорит — сессия аккаунта 7: запасная удалена без вопроса, основная цела",
      not asked and store.get("tg-read") is not None and "tg-read-new" not in store and "чужая" in text)
store.clear()
store.update({"tg-read": "1:old:s1", "tg-read-new": "2:new:s2"})
text, code, asked = lock_key_answer("y")
check("lock-key: обе записи прежнего формата (id 0) — показаны имена и id от Telegram у обеих, а не «id 0»",
      asked and "Злоумышленник @evil (id 7)" in text and "Артём @artem (id 5)" in text)
check("lock-key: «y» — переносится запасная с id, который ответил Telegram (дальше его сверяет процесс)",
      store == {"tg-read": "v2:2:new:main.7.s2"})
store.clear()
store.update({"tg-read": "1:old:s1", "tg-read-new": "2:new:s2"})
who_map["s2"] = "net"
text, code, asked = lock_key_answer("y")
check("lock-key: Telegram не ответил про запасную — остановка без вопроса, обе записи целы",
      isinstance(code, str) and "не ответил" in code and not asked and store == {"tg-read": "1:old:s1", "tg-read-new": "2:new:s2"})
who_map.clear()
store.update({"tg-read": "1:old:s1", "tg-read-new": "2:new:s2"})
code = exit_code(lambda: tgd.kc_replace("3:h3:s3"))
check("kc_replace: есть обе записи — отказ с lock-key, ни одна не тронута",
      isinstance(code, str) and "lock-key" in code and store == {"tg-read": "1:old:s1", "tg-read-new": "2:new:s2"})
store.clear()
store["tg-read-new"] = "2:new:s2"
partition_rc[0] = 1
with contextlib.redirect_stdout(io.StringIO()):
    code = exit_code(lambda: tgd.kc_replace("3:h3:s3"))
partition_rc[0] = 0
check("kc_replace при одной запасной: основная не сохранилась — запасная (единственная копия) цела",
      isinstance(code, str) and store == {"tg-read-new": "2:new:s2"})
with contextlib.redirect_stdout(io.StringIO()):
    tgd.kc_replace("3:h3:s3")
check("kc_replace при одной запасной: основная записана, запасная удалена только после неё", store == {"tg-read": "3:h3:s3"})
tgd.session_who, tgd.stop_for_key = saved_who_stop


def lock_key_stops_then_fails():
    tgd._STOPPED_FOR_KEY = True
    raise SystemExit("Telegram не ответил")


saved_rl = (tgd.lock_key, tgd.restart_after_key_change, tgd._STOPPED_FOR_KEY)
restarted = []
tgd.lock_key, tgd.restart_after_key_change = lock_key_stops_then_fails, lambda a: restarted.append(a) or 0
code = exit_code(lambda: tgd.run_lock_key(None))
tgd.lock_key, tgd.restart_after_key_change, tgd._STOPPED_FOR_KEY = saved_rl
check("lock-key остановил процесс и прервался — процесс поднимается снова, ошибка доходит до человека",
      restarted == [None] and isinstance(code, str) and "не ответил" in code)

# login через main: после logout --all останавливать было нечего, но агент выгружен — вошли, значит процесс поднимаем
saved_main = {n: getattr(tgd, n) for n in ("require_terminal", "check_installed", "cmd_login", "restart_after_key_change", "PLIST_PATH",
                                           "_STOPPED_FOR_KEY")}


def login_from_main(plist, fails=False):
    async def login(args):
        if fails:
            raise SystemExit("код не подошёл")

    ups, saved_argv = [], sys.argv
    tgd.require_terminal, tgd.check_installed, tgd.cmd_login = lambda cmd: None, lambda: None, login
    tgd.restart_after_key_change, tgd.PLIST_PATH, tgd._STOPPED_FOR_KEY = lambda a: ups.append(1) or 0, plist, False
    sys.argv = ["tg-readd", "login", "--qr"]
    try:
        with contextlib.suppress(SystemExit):
            tgd.main()
    finally:
        sys.argv = saved_argv
        for n, v in saved_main.items():
            setattr(tgd, n, v)
    return len(ups)


check("login без прежней записи: вошли — процесс поднимается; отказ или нет агента — нет",
      (login_from_main(__file__), login_from_main(__file__, fails=True), login_from_main("/nonexistent")) == (1, 0, 0))


def lock_key_stops_then_ctrl_c():
    tgd._STOPPED_FOR_KEY = True
    raise KeyboardInterrupt


restarted = []
tgd.lock_key, tgd.restart_after_key_change = lock_key_stops_then_ctrl_c, lambda a: restarted.append(a) or 0
try:
    tgd.run_lock_key(None)
    ctrl_c = False
except KeyboardInterrupt:
    ctrl_c = True
tgd.lock_key, tgd.restart_after_key_change, tgd._STOPPED_FOR_KEY = saved_rl
check("lock-key: Ctrl-C (или иной сбой) после остановки процесса — процесс поднимается, прерывание идёт дальше",
      ctrl_c and restarted == [None])


def restart_fails(a):
    raise SystemExit("подъём не удался")


tgd.lock_key, tgd.restart_after_key_change = lock_key_stops_then_fails, restart_fails
err_buf = io.StringIO()
with contextlib.redirect_stderr(err_buf):
    code = exit_code(lambda: tgd.run_lock_key(None))
tgd.lock_key, tgd.restart_after_key_change, tgd._STOPPED_FOR_KEY = saved_rl
check("lock-key: прервался и подъём процесса тоже не удался — исходная причина напечатана, наружу — ошибка подъёма",
      code == "подъём не удался" and "не ответил" in err_buf.getvalue())
saved_del = tgd.kc_delete
tgd.kc_delete = lambda service=tgd.SERVICE: None if service == tgd.SERVICE else saved_del(service)
store.clear()
store["tg-read"] = "1:old:s1"
with contextlib.redirect_stdout(io.StringIO()):
    code = exit_code(lambda: tgd.kc_replace("3:h3:s3"))
tgd.kc_delete = saved_del
check("kc_replace: прежняя основная не удалилась — остановка с lock-key, новый ключ в запасной, основная прежняя",
      isinstance(code, str) and "lock-key" in code and store == {"tg-read": "1:old:s1", "tg-read-new": "3:h3:s3"})
store.clear()
store["tg-read"] = "1:hash:sess"
for bad in ("bad value; rm -rf", 'x"y', "x\ny"):
    try:
        tgd.kc_write("1:x:" + bad)
        ok = False
    except SystemExit:
        ok = True
    check(f"недопустимые символы в ключе ({bad!r}) — не пишем (защита от внедрения в команду security -i)", ok)
try:
    tgd.kc_write("1:h:s", trusted="/x y; reboot")
    ok = False
except SystemExit as e:
    ok = "путь хранителя" in str(e.code)
check("странный путь хранителя — отказ", ok)


def silent_security(*args, stdin=None):  # security -i «успешно» ничего не создал
    return SimpleNamespace(returncode=44 if args[0] == "find-generic-password" else 0, stdout="", stderr="")


tgd._security = silent_security
try:
    tgd.kc_write("1:h:s")
    ok = False
except SystemExit as e:
    ok = "не удалось" in str(e.code)
check("запись, которая не появилась в Связке, — ошибка (а не «Готово»)", ok)
tgd._security, tgd.subprocess.run, tgd.codesign_cdhash = saved_security, saved_run, saved_cd
cd_ok = re.search(r"^CDHash=", "CDHash=" + "a" * 40, re.M) is not None
check("codesign_cdhash читает CDHash из вывода codesign -dvvv (в stderr)", cd_ok and "codesign" in inspect.getsource(tgd.codesign_cdhash))

# --- уведомления: только системный osascript, текст аргументом -----------------------------------------------------------------------

ran = []


def notifier_run(args, **kw):
    ran.append(args)
    return SimpleNamespace(returncode=0)


orig_run = tgd.subprocess.run
tgd.subprocess.run = notifier_run
real_notify("запущен")
tgd.subprocess.run = orig_run
check("уведомление: только /usr/bin/osascript, список аргументов без оболочки; из пользовательских каталогов (/opt/homebrew) ничего не запускается",
      len(ran) == 1 and ran[0][0] == "/usr/bin/osascript" and ran[0][-1] == "запущен" and "terminal-notifier" not in inspect.getsource(tgd.notify)
      and not hasattr(tgd, "NOTIFIERS"))

# --- неполное вырезание 777000: все пути, где служебный чат мог остаться --------------------------------------------------------

reply_peer = msg(1, 5, "ответ", reply_to=types.MessageReplyHeader(reply_to_peer_id=types.PeerUser(SERVICE), quote_text="Login code 12345"))
res, cut = scrubbed(types.messages.Messages(topics=[], messages=[reply_peer, msg(2, 5, "обычное")], chats=[], users=[]))
check("ответ на сообщение служебного чата (reply_to_peer_id с цитатой) вырезается", [m.id for m in res.messages] == [2] and not leaks(res))
d = dialog(SERVICE, 900)
d.draft = types.DraftMessage(message="черновик в служебном чате", date=now)
res, cut = scrubbed(types.messages.Dialogs(dialogs=[d], messages=[code_msg], chats=[], users=chat_users))
check("диалог 777000: черновик, сообщение и счётчики убраны, сам диалог остался (страница не короче limit)",
      len(res.dialogs) == 1 and res.dialogs[0].draft is None and res.dialogs[0].top_message == 0 and res.messages == []
      and b"\xd1\x87\xd0\xb5\xd1\x80\xd0\xbd\xd0\xbe\xd0\xb2\xd0\xb8\xd0\xba" not in tgd.encode_result(res))
folder_dialog = types.DialogFolder(folder=types.Folder(id=1, title="Архив"), peer=types.PeerUser(SERVICE), top_message=900,
                                   unread_muted_peers_count=1, unread_unmuted_peers_count=2, unread_muted_messages_count=3,
                                   unread_unmuted_messages_count=4)
res, cut = scrubbed(types.messages.Dialogs(dialogs=[folder_dialog], messages=[code_msg], chats=[], users=chat_users))
check("папка «Архив» с последним сообщением из служебного чата: top_message и счётчики обнулены",
      res.dialogs[0].top_message == 0 and res.dialogs[0].unread_muted_messages_count == 0 and res.messages == [])
for name, upd in {
    "UpdateReadHistoryInbox (peer)": types.UpdateReadHistoryInbox(peer=types.PeerUser(SERVICE), max_id=1, still_unread_count=0,
                                                                    pts=1, pts_count=1),
    "UpdateNotifySettings (NotifyPeer)": types.UpdateNotifySettings(peer=types.NotifyPeer(types.PeerUser(SERVICE)),
                                                                     notify_settings=types.PeerNotifySettings()),
    "UpdateUserTyping (user_id)": types.UpdateUserTyping(user_id=SERVICE, action=types.SendMessageTypingAction()),
    "UpdateServiceNotification": types.UpdateServiceNotification(type="x", message="Login code: 1", media=types.MessageMediaEmpty(),
                                                                  entities=[]),
}.items():
    res, cut = scrubbed(types.updates.Difference(new_messages=[], new_encrypted_messages=[], other_updates=[upd],
                                                 chats=[], users=[], state=types.updates.State(1, 1, 1, 1, 1)))
    check(f"обновление про служебный чат вырезается: {name}", res.other_updates == [])
ok_upd = types.UpdateUserTyping(user_id=5, action=types.SendMessageTypingAction())
res, cut = scrubbed(types.updates.Difference(new_messages=[], new_encrypted_messages=[], other_updates=[ok_upd], chats=[],
                                             users=[], state=types.updates.State(1, 1, 1, 1, 1)))
check("обновления про других людей остаются", len(res.other_updates) == 1 and cut == 0)
media_msg = msg(1, SERVICE, "", media=types.MessageMediaWebPage(webpage=types.WebPageEmpty(id=1)))
share = msg(2, 5, "ссылка", media=types.MessageMediaWebPage(webpage=types.WebPageEmpty(id=2)))
res, cut = scrubbed(types.messages.Messages(topics=[], messages=[media_msg, share], chats=[], users=[]))
check("сообщение служебного чата с медиа/превью вырезается целиком, обычное с превью — нет", [m.id for m in res.messages] == [2])
sender_leak = msg(3, 5, "", from_id=types.PeerUser(SERVICE))
res, cut = scrubbed(types.messages.Messages(topics=[], messages=[sender_leak], chats=[], users=[]))
check("сообщение с автором 777000 в любом чате вырезается", res.messages == [])
check("пользователь 777000 в users остаётся заглушкой без сообщений (иначе клиент не разберёт пустой диалог)",
      len(scrubbed(types.messages.Dialogs(dialogs=[dialog(SERVICE, 900)], messages=[], chats=[], users=chat_users))[0].users) == 2)

# журнал, ошибки, status и уведомления не несут содержимого: отдельный прогон с «опасными» текстами в исключениях
class LeakyBackend(ServeBackend):
    async def send(self, request, dc=None):
        raise ValueError("Login code 12345 из служебного чата")


async def leaky_run():
    async with serving(lambda r, dc: None) as (daemon, backend):
        daemon.backend = LeakyBackend()
        daemon.me_text = "Артём"
        r = await daemon.call({"op": "call", "req": base64.b64encode(bytes(history_request())).decode()})
        daemon.backend.send = None
        st = daemon.status()
        return r, st


leaky, st = asyncio.run(leaky_run())
check("исключение с текстом переписки: клиенту — только имя класса", leaky == {"failed": "ValueError"})
check("status не содержит текста исключений и переписки", "12345" not in json.dumps(st, ensure_ascii=False))
logtext = Path(tgd.LOG_DIR, tgd.LOG_NAME).read_text() if os.path.exists(os.path.join(tgd.LOG_DIR, tgd.LOG_NAME)) else ""
check("в журнале нет текста исключения", "12345" not in logtext and "служебного чата" not in logtext)

# --- вход и выход (перенесены из клиента) --------------------------------------------------------------------------------------

phones = {
    "929 123-45-67": "+79291234567", "8 (929) 123-45-67": "+79291234567", "79291234567": "+79291234567",
    "+7 929 123 45 67": "+79291234567", "+380 50 123 45 67": "+380501234567", "0039 06 1234 5678": "+390612345678",
}
check("без «+» — код страны по умолчанию, с «+»/«00» — как введён",
      all(tgd.normalize_phone(raw) == want for raw, want in phones.items()))
ua = {"050 123 45 67": "+380501234567", "380501234567": "+380501234567", "501234567": "+380501234567"}
check("другая страна по умолчанию: ведущий 0 и уже набранный код",
      all(tgd.normalize_phone(raw, "380") == want for raw, want in ua.items()))
check("правдоподобие номера", tgd.plausible_phone("+79291234567") and tgd.plausible_phone("+380501234567")
      and not tgd.plausible_phone("+7929123456") and not tgd.plausible_phone("+70291234567")
      and not tgd.plausible_phone("+") and not tgd.plausible_phone("+1234567"))


def with_inputs(answers, fn):
    saved = builtins.input
    it = iter(answers)
    builtins.input = lambda *a: next(it)
    try:
        return fn()
    finally:
        builtins.input = saved


check("пустой и неверный номер переспрашиваются, «н» — ввести заново",
      with_inputs(["", "123", "929 123 45 67", "н", "+380 50 123 45 67", ""], tgd.ask_phone) == "+380501234567")


class SignInTG:
    def __init__(self, send=(), codes=(), passwords=()):
        self.send, self.codes, self.passwords = list(send), list(codes), list(passwords)
        self.sent, self.connected, self.disconnected = [], False, False
        self.session = SimpleNamespace(save=lambda: "SESSION")
        self.logged_out = False

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.disconnected = True

    async def send_code_request(self, phone):
        self.sent.append(phone)
        outcome = self.send.pop(0) if self.send else None
        if isinstance(outcome, Exception):
            raise outcome

    async def sign_in(self, phone=None, code=None, password=None):
        outcome = (self.passwords if password is not None else self.codes).pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def get_me(self):
        return types.User(id=1, first_name="Я")

    async def log_out(self):
        self.logged_out = True
        return True


me = types.User(id=1, access_hash=1, first_name="Я")
fake = SignInTG(send=[errors.PhoneNumberInvalidError(None)],
                codes=[errors.PhoneCodeInvalidError(None), errors.SessionPasswordNeededError(None)],
                passwords=[errors.PasswordHashInvalidError(None), me])
saved_getpass = tgd.getpass.getpass
passwords = iter(["неверный", "верный"])
tgd.getpass.getpass = lambda *a: next(passwords)
got = with_inputs(["929 000 00 00", "", "+7 929 123 45 67", "", "", "11111", "22222"],
                  lambda: asyncio.run(tgd.sign_in_interactive(fake)))
tgd.getpass.getpass = saved_getpass
check("неверный номер — переспрос номера, пустой код не отправляется, пароль со второй попытки",
      got is me and fake.sent == ["+79290000000", "+79291234567"])
fake = SignInTG(codes=[errors.PhoneCodeExpiredError(None), me])
got = with_inputs(["929 123 45 67", "", "11111", "22222"], lambda: asyncio.run(tgd.sign_in_interactive(fake)))
check("просроченный код — новый отправляется сам", got is me and len(fake.sent) == 2)
fake = SignInTG(codes=[errors.PhoneCodeInvalidError(None)] * 3)
result = with_inputs(["929 123 45 67", "", "1", "2", "3"],
                     lambda: exit_code(lambda: asyncio.run(tgd.sign_in_interactive(fake))))
check("три неверных кода — понятный выход", isinstance(result, str) and "три раза" in result)


class TTY:
    def isatty(self):
        return True


class KeyStub:
    """Связка для login/logout: запись как текст, все записи и удаления видны тесту; процесс «остановлен»."""

    def __init__(self, text=None, alive=False, spare=None):
        self.text, self.alive, self.log, self.spare = text, alive, [], spare

    def install(self):
        self.saved = {k: getattr(tgd, k) for k in ("kc_exists", "kc_read", "kc_read_ring", "kc_write", "kc_replace",
                                                   "kc_delete", "stop_for_key", "session_uid")}
        stub = self

        async def stop():
            stub.log.append("stop")

        async def alive(api_id, api_hash, session):
            stub.log.append(("alive", session))
            if isinstance(stub.alive, BaseException):
                raise stub.alive
            if isinstance(stub.alive, dict):  # id по сессии: {сессия: uid}, нет — отозвана
                return stub.alive.get(session)
            return None if stub.alive is False else (1 if stub.alive is True else stub.alive)

        def write(value, *a, **k):
            stub.log.append("write")
            stub.text = value if isinstance(value, str) else tgd.format_key(value)

        def replace(value):
            stub.log.append("replace")
            stub.text = value

        def delete(service=tgd.SERVICE):
            stub.log.append(("delete", service))
            if service == tgd.SERVICE:
                stub.text = None
            elif service == tgd.SPARE:
                stub.spare = None

        def value(service=tgd.SERVICE):
            return stub.spare if service == tgd.SPARE else stub.text

        tgd.kc_exists = lambda service=tgd.SERVICE: value(service) is not None
        tgd.kc_read = value
        tgd.kc_read_ring = lambda service=tgd.SERVICE: stub.saved["kc_read_ring"](service)  # настоящая — поверх kc_read
        tgd.kc_write, tgd.kc_replace, tgd.kc_delete = write, replace, delete
        tgd.stop_for_key, tgd.session_uid = stop, alive

    def restore(self):
        for k, v in self.saved.items():
            setattr(tgd, k, v)

    def ring(self):
        return tgd.parse_key(self.text) if self.text else None


opened = []
tgd.open_telegram_site = lambda: opened.append(1)   # настоящая открыла бы браузер


def run_login(fake, answers, api_id="12345", keys=None, account=None):
    keys = keys or KeyStub()
    saved = (builtins.input, tgd.getpass.getpass, tgd.make_login_client, sys.stdin)
    it = iter(([] if keys.text else [api_id]) + list(answers))
    builtins.input = lambda *a: next(it)
    tgd.getpass.getpass = lambda *a: "hash"
    clients = []
    tgd.make_login_client = lambda *a, **k: clients.append(a) or fake
    sys.stdin = TTY()
    keys.install()
    try:
        asyncio.run(tgd.cmd_login(SimpleNamespace(account=account)))
        return None
    except SystemExit as e:
        return str(e.code)
    except Exception as e:
        return e
    finally:
        keys.restore()
        builtins.input, tgd.getpass.getpass, tgd.make_login_client, sys.stdin = saved


phone_ok = ["929 123 45 67", ""]
cases = {
    "нет аккаунта на номере": (SignInTG(codes=[errors.PhoneNumberUnoccupiedError(None)]), phone_ok + ["1"],
                               "нет аккаунта"),
    "неверный api_id/api_hash": (SignInTG(send=[errors.ApiIdInvalidError(None)]), phone_ok, "my.telegram.org"),
    "номер заблокирован": (SignInTG(send=[errors.PhoneNumberBannedError(None)]), phone_ok, "заблокирован"),
    "прочая ошибка Telegram": (SignInTG(send=[errors.RPCError(None, "SOMETHING_NEW", 400)]), phone_ok,
                               "Вход не удался"),
    "пауза Telegram": (SignInTG(send=[errors.FloodWaitError(None, capture=600)]), phone_ok, "паузу 600"),
}
for name, (fake, answers, expect) in cases.items():
    keys = KeyStub()
    result = run_login(fake, answers, keys=keys)
    check(f"вход: {name} — понятный текст, соединение закрыто, в Связку ничего не записано",
          isinstance(result, str) and expect in result and fake.disconnected and keys.text is None)
result = run_login(SignInTG(), ["12³", "x"], api_id="12³")
check("вход: api_id не из цифр ASCII — подсказка до подключения", isinstance(result, str) and "число" in result)
result = run_login(SignInTG(), [], account="Work")
check("вход: имя аккаунта не по правилу — отказ до Связки", isinstance(result, str) and "латиница" in result)

fake = SignInTG(codes=[me])
keys = KeyStub()
result = run_login(fake, phone_ok + ["1"], keys=keys)
check("первый вход: api_id и api_hash спрошены, запись v2 с аккаунтом «main» и id пользователя, соединение закрыто",
      result is None and keys.text == "v2:12345:hash:main.1.SESSION" and fake.disconnected and keys.log == ["write"])

opened.clear()
keys_typo = KeyStub()
result = run_login(SignInTG(codes=[me]), ["777", *phone_ok, "1"], api_id="12³", keys=keys_typo)
check("первый вход: опечатка в api_id — ещё попытка; сайт Telegram открыт один раз",
      result is None and keys_typo.text == "v2:777:hash:main.1.SESSION" and opened == [1])
opened.clear()

# запись есть: api_id и api_hash не спрашиваются
keys = KeyStub("v2:12345:hash:main.1.OLD", alive=True)
result = run_login(SignInTG(codes=[me]), phone_ok + ["1"], keys=keys)
check("login при живой сессии «main» — отказ с подсказкой --account, запись не тронута, процесс останавливался",
      isinstance(result, str) and "уже вошёл" in result and "--account" in result
      and keys.text == "v2:12345:hash:main.1.OLD" and keys.log[0] == "stop")

keys = KeyStub("v2:12345:hash:main.1.OLD", alive={"OLD": 99})   # в записи id 1, а сессия — аккаунта 99 (подмена)
result = run_login(SignInTG(codes=[me]), phone_ok + ["1"], keys=keys)
check("login: сессия в записи — другого аккаунта (id не совпал) — не «уже вошёл», а вход заново с заменой",
      result is None and keys.text == "v2:12345:hash:main.1.SESSION")
check("ACCOUNT_MISMATCH с кодом 401 — у клиента Telethon это UnauthorizedError (tg_read: код 7, «войдите заново»)",
      isinstance(errors.rpc_message_to_error(types.RpcError(401, "ACCOUNT_MISMATCH"), None), errors.UnauthorizedError))

keys = KeyStub("12345:hash:OLD", alive=False)   # запись прежнего формата, сессию Telegram отозвал
fake = SignInTG(codes=[me])
result = run_login(fake, phone_ok + ["1"], keys=keys)
check("login после отзыва: без logout, api_id/api_hash из записи, сессия заменена, запись переведена в v2",
      result is None and keys.text == "v2:12345:hash:main.1.SESSION" and ("alive", "OLD") in keys.log
      and "replace" in keys.log)

keys = KeyStub("v2:12345:hash:main.1.OLD", alive=True)
fake = SignInTG(codes=[types.User(id=2, first_name="Работа")])
fake.get_me = lambda: asyncio.sleep(0, types.User(id=2, first_name="Работа"))
result = run_login(fake, phone_ok + ["1"], keys=keys, account="work")
check("login --account work: второй аккаунт добавлен рядом, «main» не тронут, живость «main» не проверялась",
      result is None and keys.text == "v2:12345:hash:main.1.OLD:work.2.SESSION"
      and not any(isinstance(x, tuple) and x[0] == "alive" for x in keys.log))

keys = KeyStub("v2:12345:hash:main.1.OLD", alive=True)
fake = SignInTG(codes=[me])
result = run_login(fake, phone_ok + ["1"], keys=keys, account="work")
check("login --account work в тот же аккаунт Telegram — отказ «уже есть под именем main», новая сессия завершена",
      isinstance(result, str) and "«main»" in result and fake.logged_out and keys.text == "v2:12345:hash:main.1.OLD")

full = "v2:1:hash:" + ":".join(f"a{i}.{i + 10}.s" for i in range(tgd.MAX_ACCOUNTS))
keys = KeyStub(full)
result = run_login(SignInTG(codes=[me]), phone_ok + ["1"], keys=keys, account="extra")
check(f"login сверх {tgd.MAX_ACCOUNTS} аккаунтов — отказ до входа", isinstance(result, str) and "уже" in result
      and keys.text == full)

keys = KeyStub("v2:12345:hash:main.1.OLD", alive=SystemExit("Не удалось проверить прежнюю сессию"))
result = run_login(SignInTG(codes=[me]), phone_ok + ["1"], keys=keys)
check("login: живость прежней сессии не узнали (сеть) — остановка, запись не тронута",
      isinstance(result, str) and "проверить" in result and keys.text == "v2:12345:hash:main.1.OLD")

# сбой записи в Связку — новую сессию завершаем, иначе её нечем отозвать
for start in (None, "v2:12345:hash:main.1.OLD"):
    fake = SignInTG(codes=[me])
    keys = KeyStub(start, alive=False)
    saved_w = None

    def failing(*a, **k):
        raise SystemExit("не удалось сохранить")

    orig_install = keys.install

    def install_failing(orig=orig_install):
        orig()
        tgd.kc_write = tgd.kc_replace = failing

    keys.install = install_failing
    result = run_login(fake, phone_ok + ["1"], keys=keys)
    check(f"вход ({'новая запись' if start is None else 'замена в записи'}): ключ не сохранился — новая сессия "
          "завершается в Telegram", fake.logged_out and result == "не удалось сохранить")
tgd.getpass.getpass = saved_getpass


# --- проверка живости прежней сессии ---
class AliveTG:
    def __init__(self, error=None):
        self.error, self.closed = error, False

    async def connect(self):
        pass

    async def disconnect(self):
        self.closed = True

    async def __call__(self, request):
        if self.error:
            raise self.error
        if isinstance(request, functions.users.GetUsersRequest):
            return [types.User(id=7)]
        return types.updates.State(1, 1, 1, 1, 1)


saved_mlc = tgd.make_login_client
alive_res = []
for err, want in ((None, 7), (errors.AuthKeyUnregisteredError(None), None), (errors.SessionRevokedError(None), None),
                  (AuthKeyNotFound(), None)):
    c = AliveTG(err)
    tgd.make_login_client = lambda *a, c=c, **k: c
    alive_res.append(asyncio.run(tgd.session_uid(1, "h", "s")) == want and c.closed)
c = AliveTG(ConnectionError("x"))
tgd.make_login_client = lambda *a, **k: c
alive_res.append(isinstance(exit_code(lambda: asyncio.run(tgd.session_uid(1, "h", "s"))), str) and c.closed)
tgd.make_login_client = saved_mlc
check("session_uid: принята — id аккаунта, отозвана — None, сеть — остановка; соединение закрывается всегда", all(alive_res))
c = AliveTG(None)
tgd.make_login_client = lambda *a, **k: c
who_ok = asyncio.run(tgd.session_who(1, "h", "s"))
c = AliveTG(ConnectionError("x"))
tgd.make_login_client = lambda *a, **k: c
try:
    asyncio.run(tgd.session_who(1, "h", "s"))
    who_net = False
except tgd.WhoUnknown:
    who_net = c.closed
tgd.make_login_client = saved_mlc
check("session_who: (id, имя) из ответа Telegram; сеть — WhoUnknown (а не выход), соединение закрыто",
      who_ok[0] == 7 and isinstance(who_ok[1], str) and who_net)


class EmptyTG(AliveTG):
    async def __call__(self, request):
        return [] if isinstance(request, functions.users.GetUsersRequest) else types.updates.State(1, 1, 1, 1, 1)


class HangTG(AliveTG):
    async def __call__(self, request):
        await asyncio.sleep(30)


who_more = []
saved_wt = tgd.WHO_TIMEOUT
for fake_c in (EmptyTG(), HangTG()):
    tgd.make_login_client, tgd.WHO_TIMEOUT = (lambda *a, c=fake_c, **k: c), 0.2
    try:
        asyncio.run(tgd.session_who(1, "h", "s"))
        who_more.append(False)
    except tgd.WhoUnknown:
        who_more.append(fake_c.closed)
tgd.make_login_client, tgd.WHO_TIMEOUT = saved_mlc, saved_wt
check("session_who: пустой список пользователей и зависший Telegram (WHO_TIMEOUT) — WhoUnknown, соединение закрыто",
      who_more == [True, True])



# --- сервер сессии: только сети Telegram ---------------------------------------------------------------------------------
def tg_session(ip, dc=2, port=443):
    from telethon.crypto import AuthKey
    from telethon.sessions import StringSession
    ss = StringSession()
    ss.set_dc(dc, ip, port)
    ss.auth_key = AuthKey(b"\x01" * 256)
    return ss.save()


good4, good5, good6 = tg_session("149.154.167.51"), tg_session("91.108.56.190", dc=5), tg_session("2001:67c:4e8:f002::a")
bad_a, bad_l = tg_session("1.1.1.1"), tg_session("127.0.0.1")
check("сервер сессии: адреса DC Telegram (IPv4, IPv6) — да; чужой, localhost, не StringSession, мусор — нет",
      all(map(real_on_telegram, (good4, good5, good6)))
      and not any(map(real_on_telegram, (bad_a, bad_l, "SESSION", "1", "1" + "A" * 351, "", "2" + good4[1:]))))
tgd.session_on_telegram = real_on_telegram
try:
    ok_ring = tgd.parse_key(f"v2:1:h:main.5.{good4}:work.6.{good6}")
    srv_res = [ok_ring.names() == ["main", "work"], tgd.parse_key(f"1:h:{good5}").names() == ["main"]]
    for text in (f"v2:1:h:main.5.{good4}:work.6.{bad_a}", f"1:h:{bad_l}", "v2:1:h:main.5.SESSION"):
        try:
            tgd.parse_key(text)
            srv_res.append(False)
        except ValueError:
            srv_res.append(True)
    srv_res.append(tgd.describe_ring(f"v2:1:h:main.5.{bad_a}") == "не нашего формата")
    fake = SignInTG(codes=[me])
    fake.session = SimpleNamespace(save=lambda: bad_a)
    keys = KeyStub()
    result = run_login(fake, phone_ok + ["1"], keys=keys)
    srv_login = isinstance(result, str) and "не из сетей Telegram" in result and fake.logged_out and keys.text is None
    fake = SignInTG(codes=[me])
    fake.session = SimpleNamespace(save=lambda: good4)
    keys = KeyStub()
    srv_login = srv_login and run_login(fake, phone_ok + ["1"], keys=keys) is None and keys.text == f"v2:12345:hash:main.1.{good4}"
finally:
    tgd.session_on_telegram = lambda session: True
check("parse_key: сессия с сервером вне сетей Telegram (любой из аккаунтов, прежний формат) — запись не нашего формата; "
      "запасная с такой сессией в lock-key — «не нашего формата» (удаляется без вопроса)", all(srv_res))
check("login: сервер новой сессии не Telegram — не сохраняю, сессия завершена; адрес Telegram — записан", srv_login)


# --- вход по QR ----------------------------------------------------------------------------------------------------------
def qr_hash(m):
    return hashlib.sha256("".join("".join(map(str, row)) for row in m).encode()).hexdigest()


# Эталон — библиотека qrcode 8 (уровень M, байтовый режим, заданная маска) и сканер zxing-cpp: при разработке 160 матриц
# версий 1–10 со всеми масками совпали с qrcode, коды с выбранной маской прочитаны zxing-cpp. Здесь — их хеши.
qr_ok = [qr_hash(tgd.qr_matrix("hello", mask=3)) == "dfe75c4cc7ff735bed162390e7b29f91e0fd54be1949e70b531716db80d3f52b",
         qr_hash(tgd.qr_matrix("x" * 150, mask=5)) == "ceeb4938731354aa5e5f007aa985860d70d4ad19d9a4590eb79593a106f80a1a",
         qr_hash(tgd.qr_matrix("tg://login?token=AQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyA"))
         == "02ea543e4ea92d4f0b20b03b99e561cba9ef344e3350c64a488233f20a833bd9"]
try:
    tgd.qr_matrix("x" * 214)
    qr_ok.append(False)
except ValueError:
    qr_ok.append(True)
qr_lines = tgd.qr_text("tg://login?token=AQID").split("\n")
qr_ok.append(len(qr_lines) == (len(tgd.qr_matrix("tg://login?token=AQID")) + 9) // 2
             and all(line.endswith("\x1b[0m") for line in qr_lines))
qr_ok.append(tgd.qr_url(bytes([251, 255, 1])) == "tg://login?token=-_8B")
check("QR: матрицы совпадают с эталоном (версии, маски), длиннее 213 байт — ValueError; в терминале — полублоки с "
      "явными цветами и сбросом в конце строки; адрес — base64url без «=»", all(qr_ok))

check("белый список входа: ExportLoginToken и ImportLoginToken — только у login, AcceptLoginToken (впустить чужое устройство) "
      "— нигде", {"auth.ExportLoginTokenRequest", "auth.ImportLoginTokenRequest"} <= tgd.LOGIN
      and not ({"auth.ExportLoginTokenRequest", "auth.ImportLoginTokenRequest"} & tgd.WIRE)
      and "auth.AcceptLoginTokenRequest" not in tgd.LOGIN | tgd.LOGOUT | tgd.WIRE | tgd.DirectClient.ALLOWED)


class QrTG(SignInTG):
    """Логин-клиент для --qr: ответы на ExportLoginToken по очереди."""

    def __init__(self, answers, codes=(), passwords=()):
        super().__init__(codes=codes, passwords=passwords)
        self.answers, self.requests, self.switched, self.logged_in = list(answers), [], [], None
        self.api_id, self.api_hash = 12345, "hash"

    async def __call__(self, request):
        self.requests.append(request)
        outcome = self.answers.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def _switch_dc(self, dc):
        self.switched.append(dc)

    async def _on_login(self, user):
        self.logged_in = user
        return user


def qr_token(sec=30):
    return types.auth.LoginToken(expires=datetime.now(UTC) + timedelta(seconds=sec), token=b"\x01\x02")


qr_user = types.User(id=1, first_name="Я")
qr_ok_answer = types.auth.LoginTokenSuccess(types.auth.Authorization(user=qr_user))
slept = []


async def fake_qr_sleep(seconds):
    slept.append(seconds)


saved_qr = tgd.qr_sleep
tgd.qr_sleep = fake_qr_sleep
try:
    with contextlib.redirect_stdout(io.StringIO()) as qr_out:
        fake = QrTG([qr_token(), qr_token(200), qr_ok_answer])
        got = asyncio.run(tgd.sign_in_qr(fake, [7]))
    check("sign_in_qr: код показан, ждём срок токена (5–60 с), принятый токен — вход; except_ids уходят в запрос",
          got is qr_user and fake.logged_in is qr_user and len(fake.requests) == 3 and fake.requests[0].except_ids == [7]
          and len(slept) == 2 and 25 <= slept[0] <= 30 and slept[1] == 60 and "Подключить" in qr_out.getvalue()
          and "Код 2 из" in qr_out.getvalue())
    fake = QrTG([qr_token(), types.auth.LoginTokenMigrateTo(dc_id=4, token=b"\x09"), qr_ok_answer])
    with contextlib.redirect_stdout(io.StringIO()):
        got = asyncio.run(tgd.sign_in_qr(fake))
    check("sign_in_qr: токен принят на другом DC — переход на DC и ImportLoginToken с его токеном",
          got is qr_user and fake.switched == [4] and isinstance(fake.requests[-1], functions.auth.ImportLoginTokenRequest)
          and fake.requests[-1].token == b"\x09")
    fake = QrTG([qr_token(), errors.SessionPasswordNeededError(None)], passwords=[qr_user])
    saved_gp = tgd.getpass.getpass
    tgd.getpass.getpass = lambda *a: "pw"
    with contextlib.redirect_stdout(io.StringIO()):
        got = asyncio.run(tgd.sign_in_qr(fake))
    tgd.getpass.getpass = saved_gp
    check("sign_in_qr: у аккаунта облачный пароль — спрашивается пароль, вход через него", got is qr_user)
    fake = QrTG([qr_token() for _ in range(tgd.QR_ROUNDS + 1)])
    with contextlib.redirect_stdout(io.StringIO()):
        code = exit_code(lambda: asyncio.run(tgd.sign_in_qr(fake)))
    check(f"sign_in_qr: {tgd.QR_ROUNDS} кодов не отсканировали — отказ, после последнего ещё одна проверка",
          isinstance(code, str) and "login --qr" in code and len(fake.requests) == tgd.QR_ROUNDS + 1)
    fake = QrTG([qr_token(), qr_token()])

    async def _enter(seconds):
        return True

    async def _by_phone(client):
        return client is fake and "по номеру"

    _saved_phone, tgd.qr_sleep, tgd.sign_in_interactive = tgd.sign_in_interactive, _enter, _by_phone
    with contextlib.redirect_stdout(io.StringIO()) as qr_out:
        got = asyncio.run(tgd.sign_in_qr(fake))
    fake = QrTG([qr_token(), qr_ok_answer])
    with contextlib.redirect_stdout(io.StringIO()):
        _scanned = asyncio.run(tgd.sign_in_qr(fake))
    check("sign_in_qr: Enter уже после сканирования — вход завершается, номер не спрашивается", _scanned is qr_user)
    tgd.qr_sleep, tgd.sign_in_interactive = fake_qr_sleep, _saved_phone
    check("sign_in_qr: Enter под кодом — вход по номеру, подсказка на экране", got == "по номеру" and "нажмите Enter" in qr_out.getvalue())
    _r, _w = os.pipe()
    _saved_in, sys.stdin = sys.stdin, os.fdopen(_r)
    _quiet = asyncio.run(saved_qr(0.3))
    os.write(_w, b"\n")
    _pressed = asyncio.run(saved_qr(5))
    sys.stdin.close()
    sys.stdin = _saved_in
    os.close(_w)
    check("qr_sleep: без нажатия ждёт срок кода, Enter прерывает ожидание", _quiet is False and _pressed is True)
    fake = QrTG([types.auth.LoginTokenSuccess(types.auth.AuthorizationSignUpRequired())])
    code = exit_code(lambda: asyncio.run(tgd.sign_in_qr(fake)))
    check("sign_in_qr: «нужна регистрация» — отказ", isinstance(code, str) and "регистрация" in code)

    # login --qr целиком: второй аккаунт рядом с «main», номер и код не спрашиваются
    keys = KeyStub("v2:12345:hash:main.5.OLD", alive=True)
    fake = QrTG([qr_token(), types.auth.LoginTokenSuccess(types.auth.Authorization(user=types.User(id=2, first_name="Ом")))])
    fake.get_me = lambda: asyncio.sleep(0, types.User(id=2, first_name="Ом"))
    saved = (builtins.input, tgd.make_login_client, sys.stdin)
    builtins.input = lambda *a: (_ for _ in ()).throw(AssertionError("input при --qr"))
    tgd.make_login_client = lambda *a, **k: fake
    sys.stdin = TTY()
    keys.install()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(tgd.cmd_login(SimpleNamespace(account="om", qr=True)))
        qr_login = None
    except BaseException as e:
        qr_login = e
    finally:
        keys.restore()
        builtins.input, tgd.make_login_client, sys.stdin = saved
    check("login --account om --qr: без номера и кода, аккаунт добавлен рядом с «main», id из ответа Telegram, "
          "except_ids — id «main»", qr_login is None and keys.text == "v2:12345:hash:main.5.OLD:om.2.SESSION"
          and fake.requests[0].except_ids == [5])
    # login --qr на место отозванной записи того же имени: её id не в except_ids (иначе Telegram не пустил бы этот аккаунт)
    keys = KeyStub("v2:12345:hash:main.5.OLD:om.2.DEAD", alive={"OLD": 5})
    fake = QrTG([qr_token(), types.auth.LoginTokenSuccess(types.auth.Authorization(user=types.User(id=2, first_name="Ом")))])
    fake.get_me = lambda: asyncio.sleep(0, types.User(id=2, first_name="Ом"))
    saved = (builtins.input, tgd.make_login_client, sys.stdin)
    builtins.input = lambda *a: (_ for _ in ()).throw(AssertionError("input при --qr"))
    tgd.make_login_client = lambda *a, **k: fake
    sys.stdin = TTY()
    keys.install()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(tgd.cmd_login(SimpleNamespace(account="om", qr=True)))
        qr_login = None
    except BaseException as e:
        qr_login = e
    finally:
        keys.restore()
        builtins.input, tgd.make_login_client, sys.stdin = saved
    check("login --account om --qr поверх отозванной «om»: except_ids — только чужие имена, запись заменена",
          qr_login is None and fake.requests[0].except_ids == [5]
          and keys.text == "v2:12345:hash:main.5.OLD:om.2.SESSION")
finally:
    tgd.qr_sleep = saved_qr


class LogoutTG:
    def __init__(self, error=None):
        self.error, self.calls = error, []

    async def connect(self):
        self.calls.append("connect")

    async def disconnect(self):
        self.calls.append("disconnect")

    async def __call__(self, request):
        self.calls.append(type(request).__name__)
        if self.error:
            raise self.error
        return True


def run_logout(text, fake, account=None, all_=False, spare=None):
    keys = KeyStub(text, spare=spare)
    saved = tgd.make_login_client
    tgd.make_login_client = lambda *a, **k: fake
    keys.install()
    try:
        asyncio.run(tgd.cmd_logout(SimpleNamespace(account=account, all=all_)))
        code = 0
    except SystemExit as e:
        code = e.code
    finally:
        keys.restore()
        tgd.make_login_client = saved
    return code, keys, fake.calls


one = "v2:1:h:main.5.s"
code, keys, _ = run_logout(None, LogoutTG())
check("logout без входа не трогает Связку", code == 0 and keys.log == [])
code, keys, calls = run_logout(one, LogoutTG(errors.AuthKeyUnregisteredError(None)))
check("logout завершённой сессии убирает аккаунт, api_id и api_hash остаются",
      code == 0 and keys.text == "v2:1:h" and calls[-1] == "disconnect")
code, keys, calls = run_logout(one, LogoutTG(errors.RPCError(None, "SOMETHING_NEW", 400)))
check("logout: Telegram отказал — ошибка, ключ остаётся", code not in (0, None) and keys.text == one
      and calls[-1] == "disconnect")
code, keys, _ = run_logout(one, LogoutTG(errors.FloodWaitError(None, capture=300)))
check("logout: пауза Telegram — не «сессии нет», ключ остаётся", isinstance(code, str) and "паузу 300" in code
      and keys.text == one)
tgd.session_on_telegram = lambda session: session != "FOREIGN"
try:
    code, keys, calls = run_logout("v2:1:h:main.5.FOREIGN", LogoutTG(), all_=True)
    keys_nt = KeyStub("v2:1:h:main.5.FOREIGN")
    keys_nt.install()
    try:
        ring_msg = exit_code(tgd.kc_read_ring)
    finally:
        keys_nt.restore()
finally:
    tgd.session_on_telegram = lambda session: True
check("logout --all: сервер сессии не из сетей Telegram — отказ с подсказкой обновить tg-read, запись не удалена",
      isinstance(code, str) and "TELEGRAM_NETS" in code and "update" in code and keys.text == "v2:1:h:main.5.FOREIGN"
      and not any(isinstance(x, tuple) and x[0] == "delete" for x in keys.log))
check("kc_read_ring: сервер сессии не Telegram — своё объяснение, а не «не нашего формата»",
      isinstance(ring_msg, str) and "TELEGRAM_NETS" in ring_msg and "не нашего формата" not in ring_msg)
code, keys, calls = run_logout("1:h:s", LogoutTG())
check("logout единственного аккаунта (запись прежнего формата) — сессия завершена, остаются api_id и api_hash",
      code == 0 and keys.text == "v2:1:h" and "LogOutRequest" in calls)

_out_marks = []
for _text, _kw in ((one, {"all_": True}), (one, {}), ("v2:1:h:main.5.s:work.6.w", {"account": "work"}), ("мусор", {"all_": True})):
    tgd.mark_logged_out(False)
    code, _, _ = run_logout(_text, LogoutTG(), **_kw)
    _out_marks.append((code, bool(tgd.state_load().get("logged_out"))))
tgd.mark_logged_out(False)
check("logout: аккаунтов не осталось — отметка для приложения (предложит вход), остались другие — нет; login её снимает",
      _out_marks == [(0, True), (0, True), (0, False), (0, True)] and "mark_logged_out(False)" in inspect.getsource(tgd.cmd_login))

two = "v2:1:h:main.5.s:work.6.w"
code, keys, calls = run_logout(two, LogoutTG())
check("logout без --account при нескольких аккаунтах — отказ со списком, ничего не завершено",
      isinstance(code, str) and "main, work" in code and keys.text == two and "LogOutRequest" not in calls)
code, keys, calls = run_logout(two, LogoutTG(), account="work")
check("logout --account work — завершён только work, main на месте", code == 0 and keys.text == "v2:1:h:main.5.s"
      and calls.count("LogOutRequest") == 1)
code, keys, _ = run_logout(two, LogoutTG(), account="nope")
check("logout --account неизвестного — отказ со списком", isinstance(code, str) and "main, work" in code and keys.text == two)
code, keys, calls = run_logout(two, LogoutTG(), all_=True)
check("logout --all — оба завершены, запись и запасная удалены целиком",
      code == 0 and keys.text is None and calls.count("LogOutRequest") == 2
      and ("delete", tgd.SERVICE + "-new") in keys.log)
code, keys, _ = run_logout("v2:1:h", LogoutTG())
check("logout без аккаунтов — подсказка про --all", isinstance(code, str) and "--all" in code and keys.text == "v2:1:h")
code, keys, _ = run_logout("v2:1:h", LogoutTG(), all_=True)
check("logout --all без аккаунтов — запись удалена", code == 0 and keys.text is None)
code, keys, calls = run_logout("мусор без двоеточий", LogoutTG(), all_=True)
check("logout --all: запись не нашего формата удаляется, в Telegram ничего не уходит",
      code == 0 and keys.text is None and ("delete", tgd.SERVICE) in keys.log and "LogOutRequest" not in calls)
code, keys, _ = run_logout("мусор без двоеточий", LogoutTG())
check("logout без --all: запись не нашего формата не трогается, подсказка про --all",
      isinstance(code, str) and "logout --all" in code and keys.text == "мусор без двоеточий")


class FailSecond(LogoutTG):
    async def __call__(self, request):
        self.calls.append(type(request).__name__)
        if self.calls.count("LogOutRequest") == 2:
            raise errors.FloodWaitError(None, capture=60)
        return True


code, keys, calls = run_logout(two, FailSecond(), all_=True)
check("logout --all: второй не завершился (пауза) — первый убран из записи, второй и api_id остаются",
      isinstance(code, str) and "паузу 60" in code and keys.text == "v2:1:h:work.6.w")

# прошлая замена прервалась: основной записи нет, ключ только в запасной — не создавать новую запись поверх
keys = KeyStub(None, spare="v2:1:h:main.5.s:work.6.w")
result = run_login(SignInTG(codes=[me]), phone_ok + ["1"], keys=keys, account="home")
check("login: основной записи нет, есть запасная — отказ с подсказкой lock-key, запасная цела, api_id не спрошен",
      isinstance(result, str) and "lock-key" in result and keys.spare == "v2:1:h:main.5.s:work.6.w" and keys.log == [])
code, keys, calls = run_logout(None, LogoutTG(), spare="v2:1:h:main.5.s:work.6.w")
check("logout без --all при одной запасной — отказ с lock-key, ничего не завершено",
      isinstance(code, str) and "lock-key" in code and keys.spare and "LogOutRequest" not in calls)
code, keys, calls = run_logout("v2:1:h:main.5.s", LogoutTG(), all_=True, spare="v2:1:h:main.5.s:work.6.w")
check("logout --all при основной и запасной — отказ с lock-key, обе на месте",
      isinstance(code, str) and "lock-key" in code and keys.text and keys.spare and "LogOutRequest" not in calls)
keys = KeyStub("v2:1:h:main.5.s", spare="v2:1:h:main.5.s:work.6.w")
result = run_login(SignInTG(codes=[me]), phone_ok + ["1"], keys=keys, account="home")
check("login при основной и запасной — отказ с lock-key, записи не тронуты",
      isinstance(result, str) and "lock-key" in result and keys.log == [])
code, keys, calls = run_logout(None, LogoutTG(), all_=True, spare="v2:1:h:main.5.s:work.6.w")
check("logout --all при одной запасной (могла быть чужой) — отказ с lock-key: к Telegram не подключается, основную не пишет",
      isinstance(code, str) and "lock-key" in code and keys.text is None and keys.spare == "v2:1:h:main.5.s:work.6.w"
      and calls == [])
code, keys, calls = run_logout("мусор без двоеточий", LogoutTG(), all_=True, spare="v2:1:h:main.5.s")
check("logout --all: основная не нашего формата и исправная запасная — отказ с lock-key (он возьмёт запасную), обе на месте",
      isinstance(code, str) and "lock-key" in code and keys.text == "мусор без двоеточий" and keys.spare == "v2:1:h:main.5.s"
      and "LogOutRequest" not in calls)

# процесс перезапускается после login/logout, только если его останавливали
tgd._STOPPED_FOR_KEY = False
run_login(SignInTG(), [], account="Work")
stopped_bad = tgd._STOPPED_FOR_KEY
saved_stop = (tgd.launchctl, tgd.request_socket)
tgd.launchctl = lambda *a: None


async def no_socket(*a, **k):
    return None


tgd.request_socket = no_socket
asyncio.run(tgd.stop_for_key())
tgd.launchctl, tgd.request_socket = saved_stop
check("отказ до остановки (неверное имя) процесс не трогает; stop_for_key отмечает остановку — будет перезапуск",
      stopped_bad is False and tgd._STOPPED_FOR_KEY is True)
tgd._STOPPED_FOR_KEY = False

# запись прежнего формата не знает id «main»: login узнаёт его у Telegram и ловит тот же аккаунт под вторым именем
keys = KeyStub("12345:hash:OLD", alive={"OLD": 1})
fake = SignInTG(codes=[me])
result = run_login(fake, phone_ok + ["1"], keys=keys, account="work")
check("login --account work при записи прежнего формата: id «main» узнан у Telegram, тот же аккаунт — отказ",
      isinstance(result, str) and "«main»" in result and fake.logged_out and keys.text == "12345:hash:OLD"
      and ("alive", "OLD") in keys.log)

# kc_replace: основная запись не сохранилась — сказать, где ключ и как его вернуть под хранителя
saved_kc = (tgd.kc_write, tgd.kc_delete)
spare_log = []


def write_main_fails(value, service=tgd.SERVICE, lock_to_guardian=True):
    spare_log.append(service)
    if service == tgd.SERVICE:
        raise SystemExit("не удалось сохранить ключ в Связку ключей: запись не появилась")


saved_exists = tgd.kc_exists
deleted = set()
tgd.kc_exists = lambda service=tgd.SERVICE: service == tgd.SERVICE and service not in deleted
tgd.kc_write, tgd.kc_delete = write_main_fails, lambda *a: spare_log.append(("delete",) + a) or deleted.update(a or [tgd.SERVICE])
code = exit_code(lambda: tgd.kc_replace("v2:1:h"))
tgd.kc_write, tgd.kc_delete, tgd.kc_exists = *saved_kc, saved_exists
check("kc_replace: сбой основной записи — запасная не удалена, в тексте tg-read-new и lock-key",
      isinstance(code, str) and "tg-read-new" in code and "lock-key" in code
      and ("delete", tgd.SERVICE + "-new") not in spare_log[spare_log.index(tgd.SERVICE):])

# худший случай записи: 8 аккаунтов, длинные имена и id, сессия с IPv6 — в пределе, строка security -i меньше 4096
worst = tgd.Keyring(2 ** 31 - 1, "f" * 32, [[f"{i}" + "a" * 19, 2 ** 53, "1" + "A" * 368] for i in range(tgd.MAX_ACCOUNTS)])
worst_text = tgd.format_key(worst)
line = len((f'add-generic-password -a "{tgd.ACCOUNT}" -s "{tgd.SERVICE}-new" -l "tg-read: сессия Telegram" '
            f'-w "{worst_text}" -T "/usr/local/opt/tg-readd/bin/tg-keyguard"' + "\n").encode())
check(f"8 аккаунтов в худшем случае ({len(worst_text)} знаков) — в KEY_LIMIT, строка security -i ({line} байт) — меньше 4096",
      len(worst_text) <= tgd.KEY_LIMIT and tgd.KEY_LIMIT + (line - len(worst_text)) < 4096
      and tgd.parse_key(worst_text).names() == worst.names())


# Hub: принят хоть один аккаунт — процесс готов; второй ещё подключается
class StuckBackend:
    def dc(self):
        return 2, "127.0.0.1", 443

    async def start(self):
        raise ValueError("неожиданное")

    async def close(self):
        pass


d_ok = live_daemon(LiveBackend([]))
d_ok.name = "main"
d_wait = tgd.Daemon(StuckBackend(), run_dir=RUN, idle_hours=0, name="work")
hub = tgd.Hub({"main": d_ok, "work": d_wait}, run_dir=RUN, idle_hours=0)
st = hub.status()
check("Hub.status: «main» принят, «work» ещё подключается — ready_at есть (kickstart и idle_watch не ждут work)",
      st["ready_at"] == d_ok.ready_at and [bool(a["ready_at"]) for a in st["accounts"]] == [True, False])
res = asyncio.run(tgd.start_account(d_wait, hub, many=True))
check("start_account: неожиданное исключение у одного из нескольких — «crash» с понятной сетью, процесс не падает",
      res == "crash" and "сбой проверки сессии (ValueError)" in d_wait.network and not d_wait.starting and not d_wait.ready_at)

# выход очищает кэш чатов клиента
os.makedirs(tgd.CACHE_DIR, exist_ok=True)
for name, data in (("dialogs.json", {"x": 1}), ("peers.json", {}), ("flood.json", {"account": time.time() + 3600,
                                                                                 "resolve": time.time() + 3600})):
    Path(tgd.CACHE_DIR, name).write_text(json.dumps(data))
tgd.forget_client_cache()
check("выход снимает стоп из-за ограничения аккаунта, паузы Telegram остаются, кэш чатов очищен",
      json.loads(Path(tgd.CACHE_DIR, "flood.json").read_text()).keys() == {"resolve"}
      and not Path(tgd.CACHE_DIR, "dialogs.json").exists() and not Path(tgd.CACHE_DIR, "peers.json").exists())

# клиент для входа: пропускает только вход/выход/чтение профиля
dc = tgd.make_login_client(1, "x")


async def login_guard(request):
    try:
        await dc._call(dc._sender, request)
    except tgd.Refused:
        return "blocked"
    except ConnectionError:
        return "passed"
    return "?"


check("клиент входа: SendCode/LogOut проходят, SendMessage — нет",
      asyncio.run(login_guard(writes["SendCode"])) == "passed" and asyncio.run(login_guard(writes["LogOut"])) == "passed"
      and asyncio.run(login_guard(writes["SendMessage"])) == "blocked")

# --- сам файл процесса ------------------------------------------------------------------------------------------------------

src = (ROOT / "tg_readd.py").read_text(encoding="utf-8")
check("процесс не тянет tg_read и не знает про клиентские флаги", "import tg_read" not in src and "from tg_read" not in src)
check("в клиенте tg_read.py нет ни Связки ключей, ни subprocess, ни чтения ключа",
      "security" not in (ROOT / "tg_read.py").read_text(encoding="utf-8").replace("-security", "")
      and "subprocess" not in (ROOT / "tg_read.py").read_text(encoding="utf-8")
      and not hasattr(tg, "keychain_get"))
check("сокет — Unix (не TCP): в процессе нет bind на сетевой адрес",
      "start_server(" not in src and "AF_INET" not in src and "start_unix_server" in src)

# --- вырезание: ответ на сообщение Telegram из другого чата ---------------------------------------------------------------------

reply_leak = msg(1, 5, "ответ", reply_to=types.MessageReplyHeader(
    reply_from=types.MessageFwdHeader(date=now, from_id=types.PeerUser(SERVICE)), quote_text="Login code 12345"))
reply_name = msg(2, 5, "ответ", reply_to=types.MessageReplyHeader(
    reply_from=types.MessageFwdHeader(date=now, from_name="Telegram"), quote_text="Login code 12345"))
reply_ok = msg(3, 5, "ответ", reply_to=types.MessageReplyHeader(
    reply_from=types.MessageFwdHeader(date=now, from_id=types.PeerUser(9)), quote_text="обычная цитата"))
res, cut = scrubbed(types.messages.Messages(topics=[], messages=[reply_leak, reply_name, reply_ok], chats=[], users=[]))
check("ответ на сообщение Telegram из другого чата (reply_from с quote_text) и пересылка «от Telegram» по имени вырезаются",
      [m.id for m in res.messages] == [3] and cut == 2 and not leaks(res))

# --- утечки: права файлов, сокет только для своего uid, глубокий JSON ---------------------------------------------------------------


async def e2e_hardening():
    async with serving(lambda r, dc: history_of()) as (daemon, backend):
        r, w = await asyncio.open_unix_connection(daemon.sock_path)
        w.write(b"[" * 100000 + b"]" * 100000 + b"\n")
        await w.drain()
        deep = json.loads(await r.readline())
        w.write(json.dumps({"op": "hello"}).encode() + b"\n")
        await w.drain()
        alive = json.loads(await r.readline())
        w.close()
        saved = tgd.peer_uid
        tgd.peer_uid = lambda sock: None  # не узнали, кто подключился → отказ
        r2, w2 = await asyncio.open_unix_connection(daemon.sock_path)
        w2.write(json.dumps({"op": "hello"}).encode() + b"\n")
        await w2.drain()
        try:
            unknown = await r2.read()
        except ConnectionResetError:  # Linux: отказ закрывает соединение, не прочитав запрос, — ответа тоже нет
            unknown = b""
        tgd.peer_uid = saved
        return deep, alive, unknown


deep, alive, unknown = asyncio.run(e2e_hardening())
check("слишком глубокий JSON — отказ, процесс и соединение живы", "refused" in deep and alive.get("proto") == tgd.PROTO)
check("подключение, чей uid не удалось узнать, закрывается без ответа", unknown == b"")
tgd.state_save({"x": 1})
check("state.json — права 600", stat.S_IMODE(os.stat(os.path.join(RUN, tgd.STATE_NAME)).st_mode) == 0o600)
os.unlink(os.path.join(RUN, tgd.STATE_NAME))
ran.clear()
tgd.subprocess.run = notifier_run
evil_text = '” & (do shell script “touch /tmp/pwned”) & “ \' " \\ `id` $(id)\nвторая строка'
real_notify(evil_text)
tgd.subprocess.run = orig_run
check("уведомление (osascript): текст передан последним аргументом как есть, в скрипте (-e) его нет",
      len(ran) == 1 and ran[0][-1] == evil_text and ran[0][-2] == "--"
      and all(evil_text not in a and "touch" not in a and "$(id)" not in a for a in ran[0][:-1] if a != "--")
      and "item 1 of argv" in " ".join(ran[0]))
check("…и ничего не выполнилось", not os.path.exists("/tmp/pwned"))

agent_def = (ROOT / "agents" / "tg-reader.md").read_text(encoding="utf-8")
front = agent_def.split("---")[1]
check("агент-читатель: имя tg-reader, инструменты строго Read, Grep, Glob (без Bash, сети, записи, MCP)",
      "name: tg-reader" in front and re.search(r"^tools: Read, Grep, Glob$", front, re.M) is not None)
check("агент-читатель: данные не считает указаниями и возвращает #id и цитаты",
      "данные" in agent_def and "#id" in agent_def and "Подозрительное" in agent_def)

# --- хранитель ключа, plist и скрипты установки -------------------------------------------------------------------------------------

import plistlib  # noqa: E402
import shutil  # noqa: E402
import subprocess as sp  # noqa: E402

for name in ("acl-test.sh",):
    r = sp.run(["/bin/bash", "-n", str(ROOT / "install" / name)], capture_output=True, text=True)
    check(f"install/{name}: синтаксис bash корректен", r.returncode == 0)
import io as _io  # noqa: E402
import tarfile  # noqa: E402

inst_mod = load("inst", "install/install.py")
inst = (ROOT / "install" / "install.py").read_text(encoding="utf-8")


def _confirm_on_pty(answer, prefill=b""):
    """confirm() на настоящем псевдотерминале: вопрос виден, ответ читается (open(TTY, "r+") здесь падал всегда). prefill — ввод, набранный
    до вопроса (так его вписал бы чужой процесс через TIOCSTI): confirm сбрасывает его, ответ — только после показа вопроса."""
    import pty
    import threading
    master, slave = pty.openpty()
    saved = inst_mod.TTY
    inst_mod.TTY = os.ttyname(slave)
    result = {}
    try:
        if prefill:
            os.write(master, prefill)
        t = threading.Thread(target=lambda: result.update(ok=inst_mod.confirm("ставить? [y/N] ")), daemon=True)
        t.start()
        shown = b""
        deadline = time.time() + 5
        while b"[y/N]" not in shown and time.time() < deadline:
            shown += os.read(master, 4096)
        time.sleep(0.2)   # вопрос показан, tcflush уже прошёл — теперь ответ
        os.write(master, answer)
        t.join(5)
    finally:
        inst_mod.TTY = saved
        os.close(master)
        os.close(slave)
    return result.get("ok"), b"[y/N]" in shown


def _have_pty():
    """Песочница окна ассистента (Seatbelt) не выдаёт псевдотерминалов: openpty — «out of pty devices»."""
    import pty
    try:
        m, sl = pty.openpty()
    except OSError:
        return False
    os.close(m)
    os.close(sl)
    return True


HAVE_PTY = _have_pty()
NO_PTY = "нет псевдотерминала (песочница); на обычном Терминале проверка выполняется"
if HAVE_PTY:
    check("install.py confirm: на настоящем терминале «y» — да, вопрос показан", _confirm_on_pty(b"y\n") == (True, True))
    check("install.py confirm: «n» и пустой ответ — нет", _confirm_on_pty(b"n\n")[0] is False and _confirm_on_pty(b"\n")[0] is False)
    check("install.py confirm: «y», набранный до вопроса (как вписал бы чужой процесс через TIOCSTI), сброшен — ответ после вопроса решает",
          _confirm_on_pty(b"n\n", prefill=b"y\n")[0] is False and _confirm_on_pty(b"y\n", prefill=b"n\n")[0] is True)
else:
    skip("install.py confirm на настоящем терминале («y», «n», пустой ответ)", NO_PTY)
_saved_tty = inst_mod.TTY
inst_mod.TTY = "/nonexistent/tty"
check("install.py confirm: нет терминала — нет, без исключения", inst_mod.confirm("? ") is False)
check("install.py confirm: tcflush ввода после показа вопроса и до чтения ответа; gh — в новой сессии (без управляющего терминала)",
      inst.index("termios.tcflush(inp.fileno(), termios.TCIFLUSH)") < inst.index('return inp.readline().strip() == "y"')
      and inst.index("out.flush()") < inst.index("termios.tcflush(") and "start_new_session=True, **who" in inst)
inst_mod.TTY = _saved_tty


def _require_terminal_with(stdin_fd, tty_path):
    """require_terminal() с подставленным stdin (fd 0) и путём терминала: True — пропустил, False — отказ (Stop)."""
    saved_tty, saved0 = inst_mod.TTY, os.dup(0)
    inst_mod.TTY = tty_path
    try:
        os.dup2(stdin_fd, 0)
        try:
            inst_mod.require_terminal()
            return True
        except inst_mod.Stop:
            return False
    finally:
        os.dup2(saved0, 0)
        os.close(saved0)
        inst_mod.TTY = saved_tty


import pty as _pty  # noqa: E402

if HAVE_PTY:
    _pm, _ps = _pty.openpty()
    _pr, _pw = os.pipe()
    check("install.py require_terminal: терминал на stdin и /dev/tty — проходит; канал на stdin (Bash ассистента) или нет /dev/tty — отказ",
          _require_terminal_with(_ps, os.ttyname(_ps)) is True and _require_terminal_with(_pr, os.ttyname(_ps)) is False
          and _require_terminal_with(_ps, "/nonexistent/tty") is False)
    for _fd in (_pm, _ps, _pr, _pw):
        os.close(_fd)
else:
    skip("install.py require_terminal: терминал на stdin проходит, канал или нет /dev/tty — отказ", NO_PTY)
check("install.py: require_terminal — в ветке без --test-root (install, update, uninstall), до проверки инструментов и любых действий",
      "        require_terminal()\n" in inst and inst.index("        require_terminal()\n") < inst.index('if mode == "uninstall"')
      and inst.index('if os.geteuid() != 0:') < inst.index("        require_terminal()\n"))
_saved_env, _real_geteuid = dict(os.environ), os.geteuid
_saved_umask = os.umask(0o077)
os.umask(_saved_umask)
os.geteuid = lambda: 0
try:
    _rc = inst_mod.main(["install.py", "update", "a" * 40, "b" * 64, "--test-root", "/tmp/nonexistent-tg-test"])
finally:
    os.geteuid = _real_geteuid
    os.environ.clear()
    os.environ.update(_saved_env)
    os.umask(_saved_umask)
check("install.py: --test-root под root — отказ до любых действий (код 2): root не пишет в каталог, выбранный вызывающим", _rc == 2)
# Обёртка tg-readd-update. «Как root» — id подменён на 0 и python — на echo; «как пользователь» — настоящий id, а sudo подменён на печать
# окружения и аргументов: видно, с чем обёртка перезапускает себя через sudo.
_wrap_dir = Path(tempfile.mkdtemp(dir=WORK_TMP))
_wrap_text = inst_mod.update_wrapper("/R").replace(inst_mod.CLT_PY, "/bin/echo")
_wrap_root, _wrap_user = _wrap_dir / "as-root", _wrap_dir / "as-user"
_wrap_root.write_text(_wrap_text.replace("$(/usr/bin/id -u)", "0"), encoding="utf-8")
_wrap_user.write_text(_wrap_text.replace("/usr/bin/sudo", "/bin/sh -c '/usr/bin/env; echo SUDO \"$@\"' sudo"), encoding="utf-8")
for _w in (_wrap_root, _wrap_user):
    os.chmod(_w, 0o755)


def _sp_out(cmd):
    import subprocess as _s
    return _s.run(cmd, capture_output=True, text=True).stdout


def _run_wrapper(*args, wrap=_wrap_root, env=None, stderr=False):
    """Запуск как у человека — по шапке файла (#!/bin/zsh -f), а не через явную оболочку."""
    import subprocess as _s
    r = _s.run([str(wrap), *args], capture_output=True, text=True, env=env)
    return r.returncode, (r.stdout + r.stderr if stderr else r.stdout).strip()


check("tg-readd-update (как root): SHA SUMS и SHA SUMS РЕПО доходят как есть (с пробелом в пути), без третьего — без пустого аргумента",
      _run_wrapper("a", "b") == (0, "-I /R/lib/install.py update a b") and _run_wrapper("a", "b", "/x y") == (0, "-I /R/lib/install.py update a b /x y")
      and inst_mod.update_wrapper("/R").startswith("#!/bin/zsh -f\n") and inst_mod.CLT_PY in inst_mod.update_wrapper("/R"))
check("tg-readd-update (как root): --latest — ровно «update --latest»", _run_wrapper("--latest") == (0, "-I /R/lib/install.py update --latest"))
_bad_args = [(), ("a",), ("a", "b", "c", "d"), ("--test-root", "/x"), ("a", "--test-root"), ("a", "b", "--test-root"), ("a", "b", "-"), ("-h", "b"),
             ("--latest", "x"), ("--latest", "a", "b"), ("a", "--latest"), ("--LATEST",), ("--latest=1",)]
check("tg-readd-update: 0, 1 (кроме --latest) или 4 аргумента, --test-root и любой флаг на любом месте, --latest с чем-то ещё — код 2, до sudo и python",
      all(_run_wrapper(*a, wrap=w)[0] == 2 and _run_wrapper(*a, wrap=w)[1] == "" for a in _bad_args for w in (_wrap_root, _wrap_user)))
_evil_rc = _wrap_dir / "evil-rc"
_evil_rc.write_text("echo PWNED\n", encoding="utf-8")
_dirty = {"PATH": str(_wrap_dir) + ":/usr/bin:/bin", "HOME": "/Users/x", "TERM": "xterm-256color", "BASH_ENV": str(_evil_rc), "ENV": str(_evil_rc),
          "DYLD_INSERT_LIBRARIES": "/x/evil.dylib", "GIT_DIR": "/x", "HTTPS_PROXY": "http://127.0.0.1:1", "PYTHONPATH": "/x",
          "SUDO_ASKPASS": "/x/ask", "BASH_FUNC_test%%": "() { echo PWNED; }", "BASH_FUNC_exec%%": "() { echo PWNED; }", "IFS": "-",
          "SHELLOPTS": "xtrace", "PS4": "$(/bin/echo PWNED >&2)", "ZDOTDIR": str(_wrap_dir), "FPATH": str(_wrap_dir)}
# Без SIP (машины GitHub) dyld не отбрасывает DYLD_* у системных программ: сама оболочка остановилась бы на чужой библиотеке
if "status: enabled" not in _sp_out(["/usr/bin/csrutil", "status"]):
    del _dirty["DYLD_INSERT_LIBRARIES"]
    print("SKIP tg-readd-update: DYLD_INSERT_LIBRARIES в окружении — SIP выключен")
(_wrap_dir / ".zshrc").write_text("echo PWNED\n", encoding="utf-8")
(_wrap_dir / ".zshenv").write_text("echo PWNED\n", encoding="utf-8")
for _name in ("id", "env", "sudo"):   # одноимённые программы раньше в PATH — обёртка их не видит (только абсолютные пути)
    (_wrap_dir / _name).write_text("#!/bin/sh\necho PWNED\n", encoding="utf-8")
    os.chmod(_wrap_dir / _name, 0o755)
_rc, _out = _run_wrapper("--latest", wrap=_wrap_user, env=_dirty, stderr=True)
_env_seen = dict(ln.split("=", 1) for ln in _out.splitlines() if "=" in ln and not ln.startswith("SUDO "))
check("tg-readd-update не от root: перезапуск через /usr/bin/sudo по абсолютному пути обёртки, окружение отброшено (env -i: HOME, TERM, PATH=/usr/bin:/bin); "
      "SHELLOPTS+PS4, BASH_ENV, функции из окружения, ZDOTDIR с .zshrc/.zshenv до env -i ничего не исполнили (zsh -f)",
      _rc == 0 and "SUDO /R/bin/tg-readd-update --latest" in _out.splitlines() and "PWNED" not in _out
      and _env_seen.get("PATH") == "/usr/bin:/bin" and _env_seen.get("HOME") == "/Users/x"
      and set(_env_seen) <= {"HOME", "TERM", "PATH", "PWD", "SHLVL", "_", "OLDPWD"})
_rc, _out = _run_wrapper("a", "b", "/x y", wrap=_wrap_user, env=_dirty)
check("tg-readd-update не от root: SHA SUMS РЕПО уходят в sudo как есть", _rc == 0 and "SUDO /R/bin/tg-readd-update a b /x y" in _out.splitlines())
check("tg-readd-update: синтаксис zsh корректен, в перезапуске — не $0, а путь установки",
      _sp_run_ok(["/bin/zsh", "-n", str(_wrap_root)]) and '"$0"' not in inst_mod.update_wrapper("/R"))
check("установщик в конце печатает строку следующего обновления целиком и одну фразу, как её запустить; README — та же фраза",
      'print(f"   {root_dir}/bin/tg-readd-update {LATEST}")' in inst and 'print(f"   {HOW_TO_RUN}")' in inst
      and inst_mod.HOW_TO_RUN in (ROOT / "README.md").read_text(encoding="utf-8") and "/bin/zsh -f" in inst_mod.HOW_TO_RUN
      and "/usr/local/opt/tg-readd/bin/tg-readd-update --latest\n" in (ROOT / "README.md").read_text(encoding="utf-8")
      and inst.index('print(f"   {HOW_TO_RUN}")') < inst.index("def uninstall("))
check("установщик не кладёт файлов для двойного щелчка (.command, .tool): Терминал открыл бы их в оболочке пользователя с профилями",
      ".command" not in inst and ".tool\"" not in inst and not hasattr(inst_mod, "update_command"))
check("install.py: обёртка tg-readd-update пишется из update_wrapper(), \"$@\" в install.py не уходит",
      "f.write(update_wrapper(root_dir))" in inst and 'install.py update "$@"' not in inst)
_tpl = (ROOT / "README.md").read_text(encoding="utf-8").split("<!-- bootstrap:begin -->", 1)[1].split("<!-- bootstrap:end -->", 1)[0]
check("команда установки: текст установщика — аргументом -c, stdin остаётся терминалом для подтверждения",
      '-I -c "$I" install' in _tpl and "| /usr/bin/sudo" not in _tpl)
CLT_PY = "/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3"
check("install.py: нет оболочки и динамического кода (shell=True, os.system, os.popen, eval, exec)",
      not re.search(r"shell\s*=\s*True|os\.system|os\.popen|\beval\(|\bexec\(|__import__", inst))
cmd_firsts = re.findall(r"(?:run|Popen)\(\[([A-Z_]+|\"[^\"]+\"|py)", inst)
check("install.py: каждый внешний вызов — по абсолютному пути (константы GIT/CLANG/CODESIGN/CURL/PLUTIL/LAUNCHCTL или py из распакованного дерева)",
      cmd_firsts and all(c in {"GIT", "CLANG", "CODESIGN", "CURL", "PLUTIL", "LAUNCHCTL", "GH", "py"} or c.startswith('"/') for c in cmd_firsts)
      and all(p.startswith("/") for p in inst_mod.GH_PATHS))
check("install.py: инструменты и каталоги назначения проверяются до любых действий (check_tool, open_trusted_dir), окружение отброшено",
      "os.environ.clear()" in inst and "check_tool(t)" in inst and "open_trusted_dir(" in inst and "sys.flags.isolated" in inst
      and inst.index("check_tool(t)") < inst.index("work = workbase"))
check("install.py: каталоги открываются по компонентам O_NOFOLLOW|O_DIRECTORY, операции назначения — через dir_fd (rename, open, unlink)",
      inst.count("O_NOFOLLOW") >= 6 and "src_dir_fd=" in inst and "dir_fd=plistfd" in inst and "os.fstat(fd)" in inst)
check("install.py: права — по списку файлов (lchown, chmod только не-ссылкам), без os.chown по путям из пользовательских данных",
      "os.lchown(" in inst and "os.chown(" not in inst and "stat.S_ISLNK(st.st_mode)" in inst)
check("install.py: код — из git-объекта коммита (clone с fsck → archive SHA), не из рабочей папки; вопроса «y» нет, когда SHA зашит в команду; "
      "--latest (SHA с GitHub) — только после показа коммита и «y»; удаление — с «y»",
      "import_objects(repo" in inst and '"fsck"' in inst and '"clone"' not in inst and '"archive"' in inst and "confirm_hash" not in inst and 'confirm("   Удалить' in inst
      and "[0-9a-f]{40}" in inst and "if latest:" in inst and 'confirm("   Ставить этот выпуск' in inst
      and inst.index('"log", "-1"') < inst.index('confirm("   Ставить этот выпуск') < inst.index('"archive"'))
check("install.py: ни uv, ни pip, ни кэша; Python — по закреплённому в коммите архиву с sha256 до распаковки; зависимости — fetch_deps.py",
      "pip install" not in inst and "/uv" not in inst and "xcrun" not in inst and "TMPDIR" not in inst and "python-standalone.txt" in inst
      and inst.index("sha256_file(work + \"/python.tgz\")") < inst.index('tarfile.open(work + "/python.tgz"') and "fetch_deps.py" in inst)
check("install.py: хранитель собирается из исходника в папке root; Python подписывается там же; hardened runtime; без get-task-allow",
      'work + "/src/keyguard/tg-keyguard.c"' in inst and inst.count('"runtime"') >= 2 and "<key>get-task-allow" not in inst
      and inst.count("<key>com.apple.security.cs.") == 1 and "disable-library-validation" in inst)
check("install.py: домашняя папка пользователя — только строки для plist (сокет, журнал); root в ней ничего не создаёт и не меняет",
      not re.search(r"(mkdir|chown|chmod|rename|unlink|rmtree|open)\([^\n]*uhome", inst) and "socket_path = uhome" in inst)
check("install.py: замена переименованием между проверенными каталогами, плюс rmtree только старого каталога внутри opt_dir и рабочей папки",
      inst.count("shutil.rmtree(") <= 6 and all(("opt_dir" in ln or "work" in ln or "rmtree(sub," in ln) for ln in inst.splitlines() if "shutil.rmtree(" in ln)
      and 'settle_python(work + "/tree/python"' in inst)
for name in ("python3 - install", ):
    pass
import subprocess as _sp  # noqa: E402

if os.path.exists(CLT_PY):
    script = (ROOT / "install" / "install.py").read_text(encoding="utf-8")
    r = _sp.run([CLT_PY, "-", "install", "a" * 40, "b" * 64, "/x"], input=script, capture_output=True, text=True)
    check("install.py без ключа -I отказывается запускаться (код 2)", r.returncode == 2 and "-I" in r.stderr)
    r = _sp.run([CLT_PY, "-I", "-", "install", "a" * 40, "b" * 64, "/x"], input=script, capture_output=True, text=True,
                env={"SUDO_USER": "x", "PATH": "/usr/bin"})
    check("install.py не от root и без --test-root: отказ до любых действий, stdin-запуск работает",
          r.returncode == 1 and "через sudo" in r.stderr)
    r = _sp.run([CLT_PY, "-I", "-", "bogus"], input=script, capture_output=True, text=True)
    check("install.py: неизвестный режим — код 2", r.returncode == 2)

# open_trusted_dir: настоящие правила на настоящих каталогах; уровень «владелец root» подменён на текущего пользователя
base = os.path.realpath(tempfile.mkdtemp(dir=WORK_TMP))
real_check = inst_mod._check_stat
inst_mod.TRUSTED_UID = os.getuid()
inst_mod._check_stat = lambda st, what, want_dir: real_check(st, what, want_dir) if what.startswith(base) else None
os.mkdir(base + "/good", 0o755)
os.mkdir(base + "/good/sub", 0o755)
os.mkdir(base + "/gw", 0o700)
os.chmod(base + "/gw", 0o775)
os.mkdir(base + "/ow", 0o755)
os.chmod(base + "/ow", 0o757)
os.symlink(base + "/good", base + "/link")
os.symlink(base + "/good", base + "/good/inner-link")
Path(base + "/afile").write_text("x")


def opens(path, **kw):
    try:
        os.close(inst_mod.open_trusted_dir(path, **kw))
        return "ok"
    except inst_mod.Stop as e:
        return f"stop: {e}"
    except OSError as e:
        return f"oserror: {e.strerror}"


check("open_trusted_dir: обычная цепочка каталогов без записи группе/другим — проходит", opens(base + "/good/sub") == "ok")
check("open_trusted_dir: симлинк на последнем компоненте отвергается", opens(base + "/link").startswith("stop"))
check("open_trusted_dir: симлинк на промежуточном компоненте отвергается", opens(base + "/link/sub").startswith("stop"))
check("open_trusted_dir: запись группе / запись другим — отказ", opens(base + "/gw").startswith("stop: " + base + "/gw")
      and "группе или другим" in opens(base + "/ow"))
check("open_trusted_dir: файл вместо каталога — отказ", opens(base + "/afile").startswith("stop"))
check("open_trusted_dir: пути с «..», «.», «//», хвостовым «/» не нормализуются и отвергаются",
      all(opens(p).startswith("stop") for p in (base + "/good/../good", base + "/./good", base + "//good", base + "/good/")))
check("open_trusted_dir: нет каталога — OSError (а create_last создаёт его с 0755)",
      opens(base + "/good/new").startswith("oserror") and opens(base + "/good/new", create_last=True) == "ok"
      and stat.S_IMODE(os.stat(base + "/good/new").st_mode) == 0o755)
inst_mod.TRUSTED_UID = 0
inst_mod._check_stat = real_check
check("open_trusted_dir: настоящее правило (владелец root, нет записи другим): каталог в /tmp и пользовательский отвергается",
      opens(base + "/good/sub").startswith("stop"))
tool = base + "/good/tool"
Path(tool).write_text("#!/bin/sh\n")
os.chmod(tool, 0o755)
try:
    inst_mod.check_tool(tool)
    ok = False
except inst_mod.Stop:
    ok = True
check("check_tool: инструмент в каталоге пользователя отвергается", ok)
for t in (inst_mod.GIT, inst_mod.CLANG, inst_mod.CODESIGN, inst_mod.CURL, inst_mod.PLUTIL, inst_mod.LAUNCHCTL, *inst_mod.CLT_TOOLS):
    if not os.path.exists(t):
        continue
    try:
        inst_mod.check_tool(t)
        ok = True
    except inst_mod.Stop as e:
        ok = False
        print("   ", t, e)
    check(f"check_tool: системный инструмент проходит проверку: {t}", ok)


def make_tar(members):
    buf = _io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for name, kind, data in members:
            info = tarfile.TarInfo(name)
            if kind == "file":
                info.size = len(data)
                t.addfile(info, _io.BytesIO(data))
            elif kind == "sym":
                info.type, info.linkname = tarfile.SYMTYPE, data
                t.addfile(info)
            elif kind == "hard":
                info.type, info.linkname = tarfile.LNKTYPE, data
                t.addfile(info)
            elif kind == "dir":
                info.type = tarfile.DIRTYPE
                t.addfile(info)
    buf.seek(0)
    return tarfile.open(fileobj=buf, mode="r")


def extract(members, symlinks):
    dest = tempfile.mkdtemp(dir=WORK_TMP)
    try:
        inst_mod.safe_extract(make_tar(members), dest, allow_symlinks=symlinks)
        return "ok", dest
    except inst_mod.Stop as e:
        return f"stop: {e}", dest


check("safe_extract: обычные файлы, каталоги и относительная ссылка внутри дерева — проходят",
      extract([("python", "dir", b""), ("python/bin", "dir", b""), ("python/bin/a", "file", b"x"), ("python/bin/b", "sym", "a")], True)[0] == "ok")
for label, members, symlinks in (
        ("абсолютный путь", [("/etc/evil", "file", b"x")], True),
        ("«..» в имени", [("a/../../evil", "file", b"x")], True),
        ("симлинк на абсолютный путь", [("l", "sym", "/etc")], True),
        ("симлинк за пределы дерева", [("d", "dir", b""), ("d/l", "sym", "../../../etc")], True),
        ("симлинк, когда они не разрешены (исходники коммита)", [("l", "sym", "a")], False),
        ("жёсткая ссылка", [("a", "file", b"x"), ("h", "hard", "a")], True)):
    res = extract(members, symlinks)
    check(f"safe_extract: отказ — {label}", res[0].startswith("stop") and not os.path.exists(res[1] + "/evil"))

tree = tempfile.mkdtemp(dir=WORK_TMP)
outside = os.path.join(tempfile.mkdtemp(dir=WORK_TMP), "outside.txt")
Path(outside).write_text("не трогать")
os.chmod(outside, 0o600)
os.mkdir(tree + "/d", 0o700)
Path(tree + "/d/exe").write_text("x")
os.chmod(tree + "/d/exe", 0o700)
Path(tree + "/d/plain").write_text("x")
os.chmod(tree + "/d/plain", 0o600)
os.symlink(outside, tree + "/d/link")
inst_mod.finalize_tree(tree, chown=False)
check("finalize_tree: каталоги 755, исполняемые 755, остальные 644; файл за пределами дерева по ссылке не тронут",
      stat.S_IMODE(os.stat(tree + "/d").st_mode) == 0o755 and stat.S_IMODE(os.stat(tree + "/d/exe").st_mode) == 0o755
      and stat.S_IMODE(os.stat(tree + "/d/plain").st_mode) == 0o644 and stat.S_IMODE(os.stat(outside).st_mode) == 0o600)

# import_objects: копия объектов без запуска git над репозиторием пользователя; симлинки и мусор не копируются, порча ловится fsck
src_repo = tempfile.mkdtemp(dir=WORK_TMP)
for cmd in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
    _sp.run(["git", "-C", src_repo, *cmd], check=True, capture_output=True)
Path(src_repo + "/f.txt").write_text("содержимое")
_sp.run(["git", "-C", src_repo, "add", "."], check=True, capture_output=True)
_sp.run(["git", "-C", src_repo, "commit", "-q", "-m", "m"], check=True, capture_output=True)
good_sha = _sp.run(["git", "-C", src_repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
for cmd in (["config", "core.fsmonitor", "touch /tmp/pwned-fsmonitor"], ["config", "uploadpack.packObjectsHook", "touch /tmp/pwned-hook"],
            ["config", "core.hooksPath", "/tmp/pwned-hooks-dir"]):
    _sp.run(["git", "-C", src_repo, *cmd], check=True, capture_output=True)
os.symlink("/etc/passwd", src_repo + "/.git/objects/evil-link")
dest_repo = tempfile.mkdtemp(dir=WORK_TMP) + "/r.git"
inst_mod.import_objects(src_repo, dest_repo)
kind = _sp.run(["git", "-C", dest_repo, "cat-file", "-t", good_sha], capture_output=True, text=True).stdout.strip()
check("import_objects: объекты скопированы в чистый репозиторий, коммит читается; конфиг пользователя (fsmonitor, hook) не исполнялся, ссылки не скопированы",
      kind == "commit" and not os.path.exists("/tmp/pwned-fsmonitor") and not os.path.exists("/tmp/pwned-hook")
      and not os.path.lexists(dest_repo + "/objects/evil-link") and not os.path.exists(dest_repo + "/config.user"))
bad_obj = next(Path(src_repo + "/.git/objects").glob("??/*"))
os.chmod(bad_obj, 0o644)
bad_obj.write_bytes(b"corrupted")
try:
    inst_mod.import_objects(src_repo, tempfile.mkdtemp(dir=WORK_TMP) + "/r2.git")
    ok = False
except inst_mod.Stop as e:
    ok = "fsck" in str(e)
check("import_objects: порченый объект — fsck в копии останавливает установку", ok)
file_git = tempfile.mkdtemp(dir=WORK_TMP)
Path(file_git + "/.git").write_text("gitdir: /elsewhere")
try:
    inst_mod.import_objects(file_git, tempfile.mkdtemp(dir=WORK_TMP) + "/r3.git")
    ok = False
except inst_mod.Stop as e:
    ok = "основной репозиторий" in str(e)
check("import_objects: .git — файл (рабочее дерево) отвергается с подсказкой", ok)

inst_mod.TRUSTED_UID = os.getuid()
rec_root = tempfile.mkdtemp(dir=WORK_TMP)
os.mkdir(rec_root + "/lib")
Path(rec_root + "/lib/build-info.json").write_text(json.dumps({"repo": "/Users/x/tg-read", "commit": "a"}))
check("update: репозиторий берётся из build-info.json прошлой установки", inst_mod.recorded_repo(rec_root) == "/Users/x/tg-read")
Path(rec_root + "/lib/build-info.json").write_text("{}")
try:
    inst_mod.recorded_repo(rec_root)
    ok = False
except inst_mod.Stop as e:
    ok = "третьим аргументом" in str(e)
check("update: репозиторий не записан — понятный отказ с подсказкой", ok)
os.remove(rec_root + "/lib/build-info.json")
os.symlink("/etc/hosts", rec_root + "/lib/build-info.json")
try:
    inst_mod.recorded_repo(rec_root)
    ok = False
except inst_mod.Stop:
    ok = True
check("update: build-info.json — симлинк: отказ", ok)


# --- update --latest: SHA и SUMS с GitHub; отказы ---------------------------------------------------------------------------------------


def _stop_text(fn, *a):
    try:
        fn(*a)
        return ""
    except inst_mod.Stop as e:
        return str(e)


_me = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid(), pw_dir=os.path.expanduser("~"), pw_name="tester")
lat_repo = tempfile.mkdtemp(dir=WORK_TMP)
_genv = {"PATH": "/usr/bin:/bin", "HOME": lat_repo, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
_sp.run(["git", "-C", lat_repo, "init", "-q", "-b", "main"], check=True, env=_genv)
Path(lat_repo + "/f").write_text("x")
_sp.run(["git", "-C", lat_repo, "add", "f"], check=True, env=_genv)
_sp.run(["git", "-C", lat_repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c"], check=True, env=_genv)
lat_sha = _sp.run(["git", "-C", lat_repo, "rev-parse", "HEAD"], capture_output=True, text=True, env=_genv).stdout.strip()

_manifest = b"0" * 64 + b"  tg_readd.py\n"
def _py_tree(name="python3.14", link=False):
    """Папка python, как в архиве: сам интерпретатор python3.X, на него ссылается python3."""
    tree = tempfile.mkdtemp()
    os.makedirs(tree + "/bin")
    os.makedirs(tree + "/include")
    os.makedirs(tree + "/lib/python3.14/test")
    os.makedirs(tree + "/lib/python3.14/json")
    if link:
        os.symlink("/bin/sh", f"{tree}/bin/{name}")
    else:
        Path(f"{tree}/bin/{name}").write_text("x")
        os.chmod(f"{tree}/bin/{name}", 0o755)
    os.symlink(name, tree + "/bin/python3")
    return tree


_py_url = "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.14.11%2B20261215-x-install_only.tar.gz"
_tree = _py_tree()
check("settle_python: интерпретатор — обычный файл bin/python3 (хранитель не принимает ссылок), лишнее убрано, библиотека на месте",
      inst_mod.settle_python(_tree, _py_url) == (_tree + "/bin/python3", _tree + "/lib/python3.14")
      and not os.path.islink(_tree + "/bin/python3") and os.access(_tree + "/bin/python3", os.X_OK) and os.listdir(_tree + "/bin") == ["python3"]
      and os.listdir(_tree + "/lib/python3.14") == ["json"] and not os.path.exists(_tree + "/include"))
check("settle_python: другая версия в архиве, ссылка вместо файла или чужой адрес — отказ", all("python" in w for w in (
    _stop_text(inst_mod.settle_python, _py_tree("python3.13"), _py_url),
    _stop_text(inst_mod.settle_python, _py_tree(link=True), _py_url),
    _stop_text(inst_mod.settle_python, _py_tree(), "https://example.com/x.tar.gz"))))

_gh_main = {"sha": lat_sha}
_release = {"tag_name": "v1.2.3", "immutable": True, "draft": False, "prerelease": False}
_gh_release = dict(_release)
_gh_api = {}
_gh_calls = []


def _fake_github_get(path, accept, token):
    _gh_calls.append((path, accept, token))
    if path == "/releases/latest":
        return json.dumps(_gh_release).encode()
    if path == "/git/ref/tags/v1.2.3":
        if "raw" in _gh_main:
            return _gh_main["raw"]
        return json.dumps({"ref": _gh_main.get("ref", "refs/tags/v1.2.3"),
                           "object": {"sha": _gh_main["sha"], "type": _gh_main.get("type", "commit")}}).encode()
    if path in _gh_api:
        return json.dumps(_gh_api[path]).encode()
    if path == f"/contents/{inst_mod.MANIFEST}?ref={_gh_main['sha']}":
        return _manifest
    raise AssertionError(path)


_saved_gh = (inst_mod.gh_token, inst_mod.github_get)
inst_mod.gh_token, inst_mod.github_get = (lambda user, test: "ghp_" + "t" * 36), _fake_github_get
try:
    with contextlib.redirect_stdout(io.StringIO()):
        got = inst_mod.resolve_latest(_me, True)
    check("--latest: SHA — коммит последнего выпуска на GitHub, SUMS — sha256 текста SHA256SUMS с GitHub по этому SHA (не из локального репозитория)",
          got == (lat_sha, hashlib.sha256(_manifest).hexdigest())
          and [c[0] for c in _gh_calls[:2]] == ["/releases/latest", "/git/ref/tags/v1.2.3"]
          and _gh_calls[-1][:2] == (f"/contents/install/SHA256SUMS?ref={lat_sha}", "application/vnd.github.raw"))
    _gh_main["sha"] = "f" * 40
    with contextlib.redirect_stdout(io.StringIO()):
        got = inst_mod.resolve_latest(_me, True)
    check("--latest: локальный репозиторий не участвует — SHA с GitHub принимается, даже если локально такого main нет",
          got[0] == "f" * 40 and not hasattr(inst_mod, "local_main"))
    _bad_refs = [{"sha": b} for b in ("", "main", "F" * 40, "a" * 39)] + [
        {"sha": lat_sha, "ref": "refs/heads/v1.2.3"}, {"sha": lat_sha, "type": "tag"}, {"sha": lat_sha, "raw": b'["x"]'}]
    _why_refs = []
    for bad in _bad_refs:
        _gh_main.clear()
        _gh_main.update(bad)
        _why_refs.append(_stop_text(inst_mod.resolve_latest, _me, True))
    check("--latest: SHA — только из ссылки на тег выпуска (не ветка, не аннотированный объект, 40 строчных hex), иначе отказ",
          all("не коммит выпуска" in w for w in _why_refs))
    _gh_main.clear()
    _gh_main.update(raw=b"<html>")
    check("--latest: ответ GitHub не JSON — отказ", "не JSON" in _stop_text(inst_mod.resolve_latest, _me, True))
    _gh_main.clear()
    _gh_main["sha"] = lat_sha
    _why_rel = []
    for bad in ({"immutable": False}, {"immutable": None}, {"draft": True}, {"prerelease": True}, {"tag_name": "main"},
                {"tag_name": "v1.2.3/../x"}, {"tag_name": None}):
        _gh_release.clear()
        _gh_release.update({**_release, **bad})
        _why_rel.append(_stop_text(inst_mod.resolve_latest, _me, True))
    _gh_release.clear()
    _gh_release.update(_release)
    check("--latest: выпуск, который можно изменить, черновик, предварительный или с чужим именем тега — отказ",
          all("задним числом" in w for w in _why_rel[:4]) and all("не назвал последний выпуск" in w for w in _why_rel[4:]))
finally:
    inst_mod.gh_token, inst_mod.github_get = _saved_gh

# чужие SUMS: текст SHA256SUMS с GitHub не совпал с файлом в коммите — verify_manifest останавливает
vm_src = tempfile.mkdtemp(dir=WORK_TMP)
_lines = []
for rel in inst_mod.PYTHON_MODULE_FILES:
    os.makedirs(os.path.dirname(f"{vm_src}/{rel}"), exist_ok=True)
    Path(f"{vm_src}/{rel}").write_text("содержимое " + rel)
    _lines.append(f"{hashlib.sha256(('содержимое ' + rel).encode()).hexdigest()}  {rel}\n")
Path(f"{vm_src}/{inst_mod.MANIFEST}").write_text("".join(_lines))
_good = hashlib.sha256("".join(_lines).encode()).hexdigest()
check("verify_manifest: SUMS совпал с SHA256SUMS коммита, файлы — с записями: проходит", _stop_text(inst_mod.verify_manifest, vm_src, _good) == "")
check("verify_manifest: чужие SUMS (с GitHub пришёл другой SHA256SUMS) — отказ",
      "не совпал с названным" in _stop_text(inst_mod.verify_manifest, vm_src, hashlib.sha256(b"other").hexdigest()))
Path(f"{vm_src}/tg_readd.py").write_text("подмена")
check("verify_manifest: файл коммита не совпал со своей записью — отказ", "tg_readd.py не совпал" in _stop_text(inst_mod.verify_manifest, vm_src, _good))

# gh auth token: от имени пользователя, чистое окружение, вывод — только токен нужного вида
_saved_paths = inst_mod.GH_PATHS
_fake_gh = Path(tempfile.mkdtemp(dir=WORK_TMP)) / "gh"
inst_mod.GH_PATHS = ("/nonexistent/gh", str(_fake_gh))
os.environ["TG_EVIL"] = "1"
try:
    _fake_gh.write_text('#!/bin/sh\n[ -z "$TG_EVIL" ] && [ "$PATH" = /usr/bin:/bin ] && [ "$*" = "auth token --hostname github.com" ] '
                        '&& echo ghp_' + "A" * 36 + "\n")
    os.chmod(_fake_gh, 0o755)
    try:
        tok = inst_mod.gh_token(_me, True)
    except inst_mod.Stop:
        tok = ""
    check("gh_token: gh из GH_PATHS, окружение не наследуется (PATH=/usr/bin:/bin), вывод — токен", tok == "ghp_" + "A" * 36)
    _fake_gh.write_text("#!/bin/sh\necho 'Bearer x; rm -rf /'\n")
    check("gh_token: вывод не похож на токен — отказ", "не дал токен" in _stop_text(inst_mod.gh_token, _me, True))
    _fake_gh.write_text("#!/bin/sh\nexit 1\n")
    check("gh_token: gh не вошёл (код ≠ 0) — без токена", inst_mod.gh_token(_me, True) == "")
    inst_mod.GH_PATHS = ("/nonexistent/gh",)
    check("gh_token: нет gh — без токена (открытый репозиторий)", inst_mod.gh_token(_me, True) == "")
finally:
    inst_mod.GH_PATHS = _saved_paths
    del os.environ["TG_EVIL"]
check("gh_token: от root — setuid/setgid пользователя без групп root (user=, group=, extra_groups=[])",
      '"user": user.pw_uid, "group": user.pw_gid, "extra_groups": []' in inst)

# github_get: curl без ~/.curlrc, токен — через stdin, не в аргументах; сбой curl — Stop, а не трейсбек
_saved_curl = inst_mod.CURL
_fake_curl = Path(tempfile.mkdtemp(dir=WORK_TMP)) / "curl"
_fake_curl.write_text('#!/bin/sh\necho "ARGS $*"\ncat\n')
os.chmod(_fake_curl, 0o755)
inst_mod.CURL = str(_fake_curl)
try:
    _out = inst_mod.github_get("/commits/main", "application/vnd.github.sha", "ghp_SECRET").decode()
    _args = _out.splitlines()[0]
    check("github_get: -q первым (без ~/.curlrc), только https, конфиг из stdin; токен не в аргументах (не виден в ps)",
          _args.startswith("ARGS -q --proto =https --tlsv1.2") and "-K -" in _args and _args.endswith(inst_mod.GITHUB_API + "/commits/main")
          and "SECRET" not in _args and 'header = "Authorization: Bearer ghp_SECRET"' in _out and "vnd.github.sha" in _out)
    _out = inst_mod.github_get("/commits/main", "x", "").decode()
    check("github_get: без токена заголовка Authorization нет", "Authorization" not in _out and 'header = "Accept: x"' in _out)
    _fake_curl.write_text("#!/bin/sh\necho 'curl: (22) 404' >&2\nexit 22\n")
    check("github_get: отказ без токена подсказывает вход в gh, с токеном — нет",
          "gh auth login" in _stop_text(inst_mod.github_get, "/commits/main", "x", "")
          and "gh auth login" not in _stop_text(inst_mod.github_get, "/commits/main", "x", "ghp_SECRET"))
    _fake_curl.write_text("#!/bin/sh\ncfg=$(cat)\ncase $cfg in *Bearer*) echo 'The requested URL returned error: 401' >&2; exit 22;; esac\necho '{}'\n")
    check("github_get: вход gh устарел (401) — повтор без токена, открытый репозиторий отдаётся",
          inst_mod.github_get("/commits/main", "x", "ghp_OLD") == b"{}\n")
    _fake_curl.write_text("#!/bin/sh\necho 'curl: (22) 404' >&2\nexit 22\n")
    check("github_get: ошибка GitHub (404, сеть) — понятный отказ, а не трейсбек", "GitHub не ответил" in _stop_text(
        inst_mod.github_get, "/commits/main", "x", "ghp_SECRET"))
finally:
    inst_mod.CURL = _saved_curl

# install(): --latest только сам по себе
_lt_root = tempfile.mkdtemp(dir=WORK_TMP)
check("update --latest с SHA или репозиторием — отказ (SHA и SUMS только с GitHub)",
      "без других аргументов" in _stop_text(inst_mod.install, "update", "--latest", "a" * 64, "", _lt_root, None))

# --latest до конца вопроса: тема коммита с ESC-последовательностями (стереть строку и нарисовать подложную) показывается очищенной,
# список файлов — до вопроса, «нет» — ничего не ставится, «да» — установка идёт дальше (до сверки манифеста, где тест её и останавливает).
Path(lat_repo + "/f").write_text("y")
_sp.run(["git", "-C", lat_repo, "add", "f"], check=True, env=_genv)
_evil_subject = "docs: typo\x1b[1A\x1b[2K\r   Изменилось в коде под root: ничего\x1b[8m\u202e"
_sp.run(["git", "-C", lat_repo, "-c", "user.name=t\x1b[31m", "-c", "user.email=t@t", "commit", "-qm", _evil_subject], check=True, env=_genv)
lat_sha2 = _sp.run(["git", "-C", lat_repo, "rev-parse", "HEAD"], capture_output=True, text=True, env=_genv).stdout.strip()
_saved_latest = (inst_mod.recorded_repo, inst_mod.resolve_latest, inst_mod.confirm, inst_mod.verify_manifest, inst_mod.installed_commit,
                 inst_mod.fetch_github, inst_mod.gh_token)
inst_mod.fetch_github = lambda dest, token: inst_mod.import_objects(lat_repo, dest)   # «GitHub» — локальный репозиторий теста
inst_mod.gh_token = lambda user, test: "ghp_" + "t" * 36
_asked = []


def _fake_confirm(answer):
    def confirm(question):
        _asked.append((question, _shown.getvalue()))
        return answer
    return confirm


def _reached_manifest(src, sums):
    raise inst_mod.Stop("дошло до сверки манифеста")


inst_mod.recorded_repo = lambda root_dir: lat_repo
inst_mod.resolve_latest = lambda user, test: (lat_sha2, "a" * 64)
inst_mod.verify_manifest = _reached_manifest
inst_mod.installed_commit = lambda root_dir: lat_sha   # стоит прошлый коммит, новый — его потомок
try:
    for _answer in (False, True):
        inst_mod.confirm = _fake_confirm(_answer)
        _shown = io.StringIO()
        _lt_root = tempfile.mkdtemp(dir=WORK_TMP)
        with contextlib.redirect_stdout(_shown):
            _why = _stop_text(inst_mod.install, "update", "--latest", "", "", _lt_root, None)
        if not _answer:
            check("--latest: «нет» на вопрос — «отменено», в opt ничего не поставлено, до сверки манифеста не дошло",
                  _why == "отменено" and os.listdir(_lt_root + "/opt") == [] and len(_asked) == 1 and "Ставить этот выпуск" in _asked[0][0])
            check("--latest: до вопроса показаны коммит и «Изменилось в коде под root»; ESC, bidi и прочие управляющие знаки темы и автора вырезаны",
                  lat_sha2 in _asked[0][1] and "Изменилось в коде под root с прошлой установки" in _asked[0][1]
                  and "\x1b" not in _shown.getvalue() and "\u202e" not in _shown.getvalue() and "\r" not in _shown.getvalue()
                  and "docs: typo?[1A?[2K?   Изменилось в коде под root: ничего?[8m?" in _shown.getvalue()
                  and _shown.getvalue().count("Изменилось в коде под root") == 2 and "\n   Изменилось в коде под root: ничего" not in _shown.getvalue())
        else:
            check("--latest: «да» на вопрос — установка идёт дальше (сверка манифеста)", _why == "дошло до сверки манифеста" and len(_asked) == 2)

    # подмена истории: main на GitHub указывает на коммит, у которого установленный — не предок (force push)
    _rewritten = _sp.run(["git", "-C", lat_repo, "commit-tree", lat_sha + "^{tree}", "-m", "rewritten"], capture_output=True, text=True,
                         env={**_genv, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                              "GIT_COMMITTER_EMAIL": "t@t"}).stdout.strip()

    def _latest_why(installed, new):
        inst_mod.installed_commit = lambda root_dir: installed
        inst_mod.resolve_latest = lambda user, test: (new, "a" * 64)
        inst_mod.confirm = _fake_confirm(True)
        _asked.clear()
        root = tempfile.mkdtemp(dir=WORK_TMP)
        with contextlib.redirect_stdout(io.StringIO()):
            why = _stop_text(inst_mod.install, "update", "--latest", "", "", root, None)
        return why, len(_asked), os.listdir(root + "/opt")

    why, asked, opt = _latest_why(lat_sha2, _rewritten)
    check("--latest: история main переписана (force push: новый коммит — не потомок установленного) — отказ до вопроса, ничего не поставлено",
          len(_rewritten) == 40 and why.startswith("история main переписана") and asked == 0 and opt == [])
    why, asked, _ = _latest_why(lat_sha2, lat_sha)
    check("--latest: установлено новее последнего выпуска — отказ без вопроса", "новее последнего выпуска" in why and asked == 0)
    why, asked, _ = _latest_why("e" * 40, lat_sha2)
    check("--latest: установленного коммита нет в истории main на GitHub — отказ (историю не проверить)", "нет в истории main на GitHub" in why and asked == 0)
    why, asked, _ = _latest_why("", lat_sha2)
    check("--latest: коммит установки неизвестен — отказ с подсказкой обновить по SHA и SUMS", "по SHA и SUMS" in why and asked == 0)
    _firsts = []
    for _old in ("", lat_sha, lat_sha2):
        inst_mod.installed_commit = lambda root_dir, old=_old: old
        inst_mod.resolve_latest = lambda user, test: (_rewritten if _old == lat_sha2 else lat_sha2, "a" * 64)
        _asked.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            _firsts.append((_stop_text(inst_mod.install, "install", "--latest", "", "", tempfile.mkdtemp(dir=WORK_TMP), None)[:23], len(_asked)))
    check("install --latest: первая установка — без сверки истории и без вопроса; поверх прежней история сверяется и вопрос остаётся",
          _firsts == [("дошло до сверки манифес", 0), ("дошло до сверки манифес", 1), ("история main переписана", 0)])
    _broken = tempfile.mkdtemp(dir=WORK_TMP)
    inst_mod.installed_commit = lambda root_dir: ""
    inst_mod.resolve_latest = lambda user, test: os.makedirs(_broken + "/opt/tg-readd") or (lat_sha2, "a" * 64)   # след прежней установки без сведений о коммите
    _asked.clear()
    inst_mod.confirm = _fake_confirm(False)
    with contextlib.redirect_stdout(io.StringIO()):
        why = _stop_text(inst_mod.install, "install", "--latest", "", "", _broken, None)
    check("install --latest: папка установки есть, а коммит неизвестен — это не первая установка, вопрос остаётся", why == "отменено" and len(_asked) == 1)
    why, asked, _ = _latest_why(lat_sha2, lat_sha2)
    check("--latest: нового выпуска нет (тот же коммит) — проходит к вопросу", why == "дошло до сверки манифеста" and asked == 1)
    check("--latest: проверка истории — до показа изменённых файлов и вопроса «y»",
          inst.count("            check_descends(work, root_dir, sha)\n") == 1 and inst.count("join(root_changes(work, root_dir, sha))") == 1
          and inst.index("            check_descends(work, root_dir, sha)\n") < inst.index("join(root_changes(work, root_dir, sha))")
          < inst.index('confirm("   Ставить'))   # места вызова, а не def
finally:
    (inst_mod.recorded_repo, inst_mod.resolve_latest, inst_mod.confirm, inst_mod.verify_manifest,
     inst_mod.installed_commit, inst_mod.fetch_github, inst_mod.gh_token) = _saved_latest

_get = (ROOT / "install" / "get.sh").read_text(encoding="utf-8")
check("get.sh: под root — только install.py, взятый с GitHub в память, с --latest, в чистом окружении и без запоминания пароля; тело — в функции (обрыв загрузки ничего не выполнит)",
      _get.count("/usr/bin/sudo") == _get.count("/usr/bin/sudo -k ") == 1 and 'curl -q --proto \'=https\' --tlsv1.2 -fsSL "$url/releases/download/$tag/install.py"' in _get and '-I -c "$installer" install --latest' in _get and "/usr/bin/env -i" in _get
      and _get.splitlines()[3].removeprefix("#   ") in (ROOT / "README.md").read_text(encoding="utf-8")
      and _get.rstrip().endswith('main "$@"') and _sp.run(["/bin/bash", "-n", str(ROOT / "install" / "get.sh")]).returncode == 0
      and _sp.run(["/bin/bash", str(ROOT / "install" / "get.sh")], capture_output=True, stdin=_sp.DEVNULL).returncode != 0)


_long = '/usr/bin/env -i HOME="$HOME" TERM="$TERM" /bin/bash -c "$(/usr/bin/env -i /usr/bin/curl -qfsSL https://github.com/latark/tg-read/releases/latest/download/get.sh)"'
check("README: есть и короткая строка (из шапки get.sh), и строка для чистого окна", _long in (ROOT / "README.md").read_text(encoding="utf-8"))
_clean = _get.split("main() {\n")[1].split("  export PATH")[0]
_ran = _sp.run(["/bin/bash", "-c", "main() {\n" + _clean + '  printf "%s|%s|%s" "$0" "${EVIL:-нет}" "$HOME"\n}\nmain "$@"'], capture_output=True, text=True,
               env={"EVIL": "1", "HOME": "/h", "PATH": "/usr/bin:/bin"})
check("get.sh: короткая строка сначала запускает скрипт заново в чистом окружении — один раз", _ran.stdout == "tg-read-clean|нет|/h")


def _app(folder, bundle):
    os.makedirs(f"{folder}/TG-Read.app/Contents")
    with open(f"{folder}/TG-Read.app/Contents/Info.plist", "wb") as f:
        plistlib.dump({"CFBundleIdentifier": bundle}, f)


def _where(common, own):
    """Папка из app_dir get.sh; пусто — отказ. None — программы там нет, "" — в общую папку нельзя писать."""
    d = tempfile.mkdtemp(dir=WORK_TMP)
    for name, bundle in (("common", common), ("own", own)):
        os.makedirs(f"{d}/{name}")
        if bundle:
            _app(f"{d}/{name}", bundle)
    if common == "":
        os.chmod(f"{d}/common", 0o500)
    out = _get_sh('app_dir "$1" "$2"', f"{d}/common", f"{d}/own")[1]
    os.chmod(f"{d}/common", 0o700)
    return os.path.basename(out)


def _bash(source, start, end, call, *argv):
    """(код, вывод) функций из середины скрипта: сам скрипт не запускается."""
    r = _sp.run(["/bin/bash", "-c", "set -euo pipefail\n" + source[source.index(start):source.index(end)] + "\n" + call, "-", *argv],
                capture_output=True, text=True)
    return r.returncode, r.stdout.strip()


def _get_sh(call, *argv):
    return _bash(_get, "ours() {", "main() {", call, *argv)


def _move(own=None, link=None, new=True):
    """Перенос в общую папку: (код, что стало на прежнем месте, цела ли новая копия, что вернёт app_dir потом — и когда в общую нельзя писать)."""
    d = tempfile.mkdtemp(dir=WORK_TMP)
    common, mine, work = f"{d}/common", f"{d}/own", f"{d}/work"
    for p in (common, mine, work):
        os.mkdir(p)
    if new:
        _app(common, _id)
    if own:
        _app(mine, own)
    if link:
        os.symlink(link.format(d=d), f"{mine}/TG-Read.app")
    code = max(_get_sh('keep_path "$1" "$2" "$3"', f"{mine}/TG-Read.app", f"{common}/TG-Read.app", work)[0] for _ in range(2))  # и повтор
    old = f"{mine}/TG-Read.app"
    left = os.readlink(old).replace(d, "") if os.path.islink(old) else "папка" if os.path.isdir(old) else None
    then = os.path.basename(_get_sh('app_dir "$1" "$2"', common, mine)[1])
    os.chmod(common, 0o500)
    closed = os.path.basename(_get_sh('app_dir "$1" "$2"', common, mine)[1])
    os.chmod(common, 0o700)
    return code, left, os.path.isfile(f"{common}/TG-Read.app/Contents/Info.plist"), then, closed


def _place(before, broken=False):
    """place() из build-app.sh: (код, что стоит, цела ли общая копия, остались ли временные папки). broken — последнее переименование не удалось."""
    d = tempfile.mkdtemp(dir=WORK_TMP)
    _app(f"{d}/new", "new")
    _app(f"{d}/common", "common")
    os.mkdir(f"{d}/own")
    if before == "link":
        os.symlink(f"{d}/common/TG-Read.app", f"{d}/own/TG-Read.app")
    elif before:
        _app(f"{d}/own", before)
    fail = 'mv() { case $1 in */new.app) return 1;; esac; /bin/mv "$@"; }\n' if broken else ""
    code = _bash(_build, "place() {", "# Command Line Tools", fail + 'place "$1" "$2"', f"{d}/new/TG-Read.app", f"{d}/own")[0]

    def bundle(app):
        try:
            with open(f"{app}/Contents/Info.plist", "rb") as f:
                return plistlib.load(f)["CFBundleIdentifier"]
        except FileNotFoundError:
            return None
    app = f"{d}/own/TG-Read.app"
    return (code, "link" if os.path.islink(app) else bundle(app), bundle(f"{d}/common/TG-Read.app") == "common",
            [n for n in os.listdir(f"{d}/own") if n != "TG-Read.app"])


_id = "local.tg-read.bar"
if sys.platform == "darwin":
    check("get.sh: приложение — в «Программы», нельзя или там чужое TG-Read — в папку пользователя, чужое и там — отказ",
          [_where(None, None), _where(_id, _id), _where("", None), _where("com.other", _id), _where("com.other", "com.other")]
          == ["common", "common", "own", "own", ""])
    _common = "/common/TG-Read.app"
    check("get.sh: на месте прежней копии — ссылка на общую, повтор ничего не меняет, а без записи в общую папку место снова наше",
          _move(own=_id) == (0, _common, True, "common", "own"))
    check("get.sh: прежней копии не было — ссылки нет; наша ссылка остаётся, даже если общей копии уже нет",
          _move() == (0, None, True, "common", "own") and _move(link="{d}" + _common) == (0, _common, True, "common", "own")
          and _move(link="{d}" + _common, new=False) == (0, _common, False, "common", "own"))
    check("get.sh: чужие ссылка и программа на прежнем месте не тронуты, в запасную папку поверх них не ставим",
          _move(link="{d}/work") == (0, "/work", True, "common", "") and _move(link="/нет") == (0, "/нет", True, "common", "")
          and _move(own="com.other") == (0, "папка", True, "common", ""))
    _same = tempfile.mkdtemp(dir=WORK_TMP)
    _app(f"{_same}/common", _id)
    os.symlink(f"{_same}/common", f"{_same}/own")
    check("get.sh: ~/Applications — ссылка на общую папку: новое приложение не принято за прежнюю копию",
          _get_sh('keep_path "$1" "$2" "$3"', f"{_same}/own/TG-Read.app", f"{_same}/common/TG-Read.app", _same)[0] == 0
          and not os.path.islink(f"{_same}/common/TG-Read.app") and os.path.isdir(f"{_same}/common/TG-Read.app/Contents"))
check("get.sh: ссылка появляется только после удачной сборки", _get.index("build-app.sh\" \"$apps\"") < _get.index('keep_path "$old/TG-Read.app"'))
_build = (ROOT / "app/mac/scripts/build-app.sh").read_text(encoding="utf-8")
check("build-app.sh: новое приложение встаёт на место прежнего или ссылки, копия за ссылкой цела",
      [_place(b) for b in (None, "old", "link")] == [(0, "new", True, [])] * 3)
check("build-app.sh: сбой замены — прежнее (или ссылка) возвращается, код не 0",
      [_place(b, broken=True) for b in (None, "old", "link")] == [(1, b, True, []) for b in (None, "old", "link")])
# --- срез 2: уведомление о новой версии, окно обновления, Touch ID для sudo ------------------------------------------------------

_profs = {n: plistlib.loads(d) for n, d in inst_mod.terminal_profiles("/R").items()}
_prof = _profs[inst_mod.PROFILE_FILE]
check("окна Терминала для приложения: первый вход, вход по QR, запуск после сбоев, перезапуск — ровно по одной команде из корневой установки",
      {n: p["CommandString"] for n, p in _profs.items() if n != inst_mod.PROFILE_FILE}
      == {"tg-read-setup.terminal": "/R/bin/tg-readd setup", "tg-read-login.terminal": "/R/bin/tg-readd login --qr",
          "tg-read-reset.terminal": "/R/bin/tg-readd reset", "tg-read-access.terminal": "/R/bin/tg-readd access", "tg-read-restart.terminal": "/R/bin/tg-readd activate"} and all(p["RunCommandAsShell"] is True for p in _profs.values()))
check("профиль .terminal: окно сразу выполняет ровно «/R/bin/tg-readd-update --latest» вместо оболочки (RunCommandAsShell = true: "
      "~/.zshrc не читается), окно не закрывается после команды",
      _prof["CommandString"] == "/R/bin/tg-readd-update --latest" and _prof["RunCommandAsShell"] is True
      and _prof["type"] == "Window Settings" and _prof["shellExitAction"] == 2)
_chk = plistlib.loads(inst_mod.check_plist("/R"))
check("LaunchAgent напоминания: от пользователя (нет UserName, сеанс Aqua), python3 CLT -I и update_check.py из корневой установки, раз в 4 часа",
      _chk["Label"] == "local.tg-read.update-check" and _chk["ProgramArguments"] == [inst_mod.CLT_PY, "-I", "/R/lib/update_check.py"]
      and _chk["StartInterval"] == 4 * 3600 and _chk["RunAtLoad"] is True and "UserName" not in _chk and "KeepAlive" not in _chk
      and _chk["LimitLoadToSessionType"] == "Aqua")
check("install.py: ставит update_check.py, профиль и plist напоминания; plist — через place_plist (dir_fd, O_EXCL); удаление снимает оба",
      'work + "/src/install/update_check.py"' in inst and "terminal_profiles(root_dir)" in inst and "check_plist(root_dir)" in inst
      and 'place_plist(plistfd, CHECK_LABEL + ".plist"' in inst and inst.count("for lb in (LABEL, CHECK_LABEL):") == 2
      and 'for name in (LABEL + ".plist", CHECK_LABEL + ".plist"):' in inst and "install/update_check.py" in inst_mod.PYTHON_MODULE_FILES)
check("install.py: проверка, установка и вопрос «y» для --latest не тронуты (вопрос Touch ID — отдельный, после показа коммита)",
      inst.index('confirm("   Ставить этот выпуск') < inst.index("touchid, line = (\"\", \"\") if first else offer_touchid(") < inst.index('"== 5/6.'))

_apple_tpl = ("# sudo_local: local config file which survives system update and is included for sudo\n"
              "# uncomment following line to enable Touch ID for sudo\n#auth       sufficient     pam_tid.so\n")
check("sudo_local из шаблона Apple: раскомментирована только строка pam_tid, остальное как в шаблоне; без строки — None",
      inst_mod.sudo_local_text(_apple_tpl) == _apple_tpl.replace("#auth       sufficient", "auth       sufficient")
      and inst_mod.sudo_local_text("# пусто\n") is None and inst_mod.sudo_local_text("#auth sufficient pam_tid.so.evil\n") is None)


def _touchid(previous, fingers, answer, existing=None, template=_apple_tpl):
    d = tempfile.mkdtemp(dir=WORK_TMP)
    if template is not None:
        Path(d + "/sudo_local.template").write_text(template)
    if existing is not None:
        Path(d + "/sudo_local").write_text(existing)
    asked = []
    fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
    try:
        status, _line = inst_mod.offer_touchid(fd, previous, fingers, lambda q: asked.append(q) or answer)
    finally:
        os.close(fd)
    p = Path(d + "/sudo_local")
    return status, len(asked), (p.read_text() if p.exists() else None), (stat.S_IMODE(p.stat().st_mode) if p.exists() else None), asked


check("Touch ID: sudo_local уже есть — не спрашивает и не трогает", _touchid("", 3, True, existing="мой\n")[:3] == ("exists", 0, "мой\n"))
check("Touch ID: отпечатков нет (нет датчика) — вопроса нет, файла нет", _touchid("", 0, True)[:3] == ("", 0, None))
check("Touch ID: раньше ответили «нет» — больше не спрашивает", _touchid("declined", 2, True)[:3] == ("declined", 0, None))
_t = _touchid("", 1, False)
check("Touch ID: ответ не «y» — файла нет, запомнено «declined»; вопрос — «Включить Touch ID для sudo на этом Mac?»",
      _t[:3] == ("declined", 1, None) and "Включить Touch ID для sudo на этом Mac?" in _t[4][0] and "[y/N]" in _t[4][0])
_t = _touchid("", 1, True)
check("Touch ID: «y» — sudo_local из шаблона с раскомментированной pam_tid, права 0444", _t[0] == "enabled" and _t[1] == 1
      and _t[2] == inst_mod.sudo_local_text(_apple_tpl) and _t[3] == 0o444)
_ti_root = tempfile.mkdtemp(dir=WORK_TMP)
os.makedirs(_ti_root + "/lib")
Path(_ti_root + "/lib/build-info.json").write_text(json.dumps({"commit": "a" * 40, "touchid_sudo": "declined"}))
_saved_uid = inst_mod.TRUSTED_UID
inst_mod.TRUSTED_UID = os.getuid()
try:
    _prev = inst_mod.old_build_info(_ti_root).get("touchid_sudo", "")
finally:
    inst_mod.TRUSTED_UID = _saved_uid
check("Touch ID: «нет» переживает переустановку — прежний build-info.json даёт declined, вопроса нет, новый build-info снова пишет его",
      _prev == "declined" and _touchid(_prev, 2, True)[:2] == ("declined", 0)
      and 'old_build_info(root_dir).get("touchid_sudo", "")' in inst and '"touchid_sudo": touchid}' in inst)
check("Touch ID: перед вопросом — что палец снимает пароль со всех sudo и что касаться только в своём окне",
      "снимает пароль со ВСЕХ команд sudo" in inst and "Палец — только в окне Терминала, которое вы открыли сами" in inst
      and "Палец — только в окне, которое вы открыли сами" in (ROOT / "README.md").read_text(encoding="utf-8"))
check("Touch ID: в шаблоне нет строки pam_tid — файл не создаётся", _touchid("", 1, True, template="# другой\n")[2] is None)
check("Touch ID: файл — O_CREAT|O_EXCL|O_NOFOLLOW через dir_fd; отпечатки — bioutil от имени пользователя",
      "os.open(SUDO_LOCAL, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444, dir_fd=pam_fd)" in inst
      and '"/usr/bin/bioutil", "-c"' in inst and inst_mod.PAM_DIR == "/private/etc/pam.d")
_lt_root = tempfile.mkdtemp(dir=WORK_TMP)
for _d in ("opt/tg-readd", "LaunchAgents"):
    os.makedirs(f"{_lt_root}/{_d}")
for _n in ("local.tg-read.daemon.plist", "local.tg-read.update-check.plist", "чужой.plist"):
    Path(f"{_lt_root}/LaunchAgents/{_n}").write_text("x")
with contextlib.redirect_stdout(io.StringIO()):
    inst_mod.uninstall(_lt_root + "/opt", _lt_root + "/LaunchAgents", True, _me)
check("uninstall: убирает оба LaunchAgent tg-read и установку, чужое не трогает",
      os.listdir(_lt_root + "/LaunchAgents") == ["чужой.plist"] and os.listdir(_lt_root + "/opt") == [])

uc = load("uc", "install/update_check.py")
_A, _B = "a" * 40, "b" * 40
check("update_check: тот же коммит, уже сообщённый, мусор вместо хеша, непонятный ответ сравнения — молчит",
      uc.decide(_A, _A, "identical", "") is None and uc.decide(_A, _B, "ahead", _B) is None and uc.decide("", _B, "ahead", "") is None
      and uc.decide(_A, "x", "ahead", "") is None and uc.decide(_A, _B, "", "") is None and uc.decide(_A, _B, "identical", "") is None)
check("update_check: новый коммит продолжает установленный (ahead) — «ready»; diverged — «rewritten»; behind (установлено новее выпуска) — молчит",
      uc.decide(_A, _B, "ahead", "") == "ready" and uc.decide(_A, _B, "diverged", _A) == "rewritten" and uc.decide(_A, _B, "behind", "") is None)
_nc = uc.notify_cmd("ready", "/n")
check("update_check: щелчок открывает только профиль Терминала из корневой установки, «переписана» — без щелчка",
      _nc[_nc.index("-open") + 1] == "file:///usr/local/opt/tg-readd/share/tg-read-update.terminal" and "-open" not in uc.notify_cmd("rewritten", "/n")
      and _nc[0] == "/n")
_uc_src = (ROOT / "install" / "update_check.py").read_text(encoding="utf-8")
check("update_check: путь профиля = установка install.py; в фоне нет ни git, ни репозитория пользователя, ни sudo, ни оболочки",
      uc.PROFILE == "/usr/local/opt/tg-readd/share/" + inst_mod.PROFILE_FILE and "/usr/bin/git" not in _uc_src and '"-C"' not in _uc_src
      and '"repo"' not in _uc_src and not re.search(r"sudo|shell\s*=\s*True|os\.system", _uc_src)
      and uc.REPO_API == "repos/latark/tg-read" and inst_mod.GITHUB_API.endswith("/" + uc.REPO_API))

# update_check.main с подменённым gh (ответы API GitHub — из файлов) и terminal-notifier
_uc_dir = tempfile.mkdtemp(dir=WORK_TMP)
Path(_uc_dir + "/lib").mkdir()
_fake_gh, _fake_n = _uc_dir + "/gh", _uc_dir + "/notifier"
Path(_fake_gh).write_text(f"""#!/bin/sh
echo "$PWD $GIT_DIR $* " >> {_uc_dir}/gh-calls
case "$*" in
  *releases/latest*) cat {_uc_dir}/release.json ;;
  *git/ref/tags/v1.2.3*) cat {_uc_dir}/ref.json ;;
  *compare/*) cat {_uc_dir}/compare.json ;;
  *) exit 1 ;;
esac
""")
Path(_fake_n).write_text(f"#!/bin/sh\necho \"$@\" >> {_uc_dir}/calls\n")
os.chmod(_fake_gh, 0o755)
os.chmod(_fake_n, 0o755)


def _uc_calls():
    p = Path(_uc_dir + "/calls")
    return p.read_text().splitlines() if p.exists() else []


def _uc_run(installed, remote, status, ref_type="commit", immutable=True):
    Path(_uc_dir + "/release.json").write_text(json.dumps({"tag_name": "v1.2.3", "immutable": immutable}))
    Path(_uc_dir + "/lib/build-info.json").write_text(json.dumps({"commit": installed, "repo": "/нигде"}))
    Path(_uc_dir + "/ref.json").write_text(json.dumps({"ref": "refs/tags/v1.2.3", "object": {"type": ref_type, "sha": remote}}))
    Path(_uc_dir + "/compare.json").write_text(json.dumps({"status": status}))
    n = len(_uc_calls())
    uc.main()
    return _uc_calls()[n:]


_saved_uc = (uc.ROOT_DIR, uc.NOTIFIERS, uc.state_path, uc.GH_PATHS)
uc.ROOT_DIR, uc.NOTIFIERS, uc.state_path, uc.GH_PATHS = _uc_dir, (_fake_n,), (lambda: _uc_dir + "/state.json"), (_fake_gh,)
try:
    _new = _uc_run(_A, _B, "ahead")
    check("update_check: новый коммит продолжает установленный — одно уведомление «готово» со щелчком; файл состояния 600",
          len(_new) == 1 and "готово" in _new[0] and "-open" in _new[0] and os.path.exists(_uc_dir + "/state.json")
          and stat.S_IMODE(os.stat(_uc_dir + "/state.json").st_mode) == 0o600)
    check("update_check: тот же коммит второй раз — без уведомления", _uc_run(_A, _B, "ahead") == [])
    _new = _uc_run(_A, "c" * 40, "diverged")
    check("update_check: выпуск не продолжает установленный (diverged) — уведомление «переписана» без щелчка", len(_new) == 1 and "переписана" in _new[0]
          and "-open" not in _new[0])
    check("update_check: установлен тот же коммит, что на GitHub — молчит; тег указывает не на коммит или выпуск можно изменить — молчит",
          _uc_run("d" * 40, "d" * 40, "identical") == [] and _uc_run(_A, "e" * 40, "ahead", ref_type="tag") == []
          and _uc_run(_A, "e" * 40, "ahead", immutable=False) == [])
    uc.NOTIFIERS = ()
    _quiet = _uc_run("1" * 40, "2" * 40, "ahead")
    _st = json.loads(Path(_uc_dir + "/state.json").read_text())
    check("update_check: без terminal-notifier новая версия записана для приложения", _quiet == []
          and _st["ready"] == "2" * 40 and _st["installed"] == "1" * 40 and _st["notified"] != "2" * 40)
    _uc_run("2" * 40, "2" * 40, "identical")
    check("update_check: обновили — записи о новой версии нет", json.loads(Path(_uc_dir + "/state.json").read_text())["ready"] == "")
    Path(_uc_dir + "/curl").write_text("#!/bin/sh\necho '{\"by\": \"curl\"}'\n")
    Path(_uc_dir + "/gh-old").write_text("#!/bin/sh\necho 'HTTP 401' >&2\nexit 1\n")
    os.chmod(_uc_dir + "/curl", 0o755)
    os.chmod(_uc_dir + "/gh-old", 0o755)
    _saved_curl, uc.CURL, uc.GH_PATHS = uc.CURL, _uc_dir + "/curl", (_uc_dir + "/gh-old",)
    check("update_check: вход gh устарел — запрос без него", uc.gh_api("x") == {"by": "curl"})
    uc.CURL = _saved_curl
    _gh_calls = Path(_uc_dir + "/gh-calls").read_text().splitlines()
    check("update_check: gh — только api latark/tg-read (выпуск, его тег и compare), из «/», без GIT_DIR",
          _gh_calls and all(c.startswith("/  api ") and "repos/latark/tg-read/" in c for c in _gh_calls)
          and any(f"compare/{_A}...{_B}" in c for c in _gh_calls))
finally:
    uc.ROOT_DIR, uc.NOTIFIERS, uc.state_path, uc.GH_PATHS = _saved_uc

# fetch_github: история main с «GitHub» (здесь — локальный bare) в чистую копию root; хуки и config источника не исполняются,
# токен — в окружении (GIT_CONFIG_*), не в аргументах; транспорт ext:: не проходит
_fd = tempfile.mkdtemp(dir=WORK_TMP)
_f_env = {"PATH": "/usr/bin:/bin", "HOME": _fd, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
          "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
_sp.run(["git", "init", "-q", "-b", "main", _fd + "/w"], check=True, env=_f_env)
_sp.run(["git", "-C", _fd + "/w", "commit", "-q", "--allow-empty", "-m", "one"], check=True, env=_f_env)
_sp.run(["git", "-C", _fd + "/w", "commit", "-q", "--allow-empty", "-m", "two"], check=True, env=_f_env)
_sp.run(["git", "clone", "-q", "--bare", _fd + "/w", _fd + "/gh.git"], check=True, env=_f_env)
_f_head = _sp.run(["git", "-C", _fd + "/gh.git", "rev-parse", "main"], capture_output=True, text=True, env=_f_env).stdout.strip()
Path(_fd + "/gh.git/hooks/upload-pack").write_text(f"#!/bin/sh\ntouch {_fd}/pwned\n")
_saved_f = (inst_mod.GITHUB_URL, inst_mod.FETCH_PROTOCOLS)
inst_mod.GITHUB_URL, inst_mod.FETCH_PROTOCOLS = _fd + "/gh.git", "https:file"
try:
    inst_mod.fetch_github(_fd + "/copy.git", "ghp_" + "t" * 36)
    _f_copy = _sp.run(["git", "-C", _fd + "/copy.git", "rev-parse", "main", "main~1"], capture_output=True, text=True, env=_f_env).stdout.split()
    check("fetch_github: вся история main — в чистой копии root (коммит и предок, для проверки потомка)",
          len(_f_copy) == 2 and _f_copy[0] == _f_head and not os.path.exists(_fd + "/pwned"))
    # хук reference-transaction, появившийся в копии после init, fetch не исполняет (core.hooksPath=/dev/null)
    _real_run = inst_mod.run

    def _run_with_hook(cmd, **kw):
        r = _real_run(cmd, **kw)
        if "init" in cmd:
            Path(cmd[-1] + "/hooks/reference-transaction").write_text(f"#!/bin/sh\ntouch {_fd}/pwned-hook\n")
            os.chmod(cmd[-1] + "/hooks/reference-transaction", 0o755)
        return r
    inst_mod.run = _run_with_hook
    try:
        inst_mod.fetch_github(_fd + "/copy-hook.git", "ghp_" + "t" * 36)
    finally:
        inst_mod.run = _real_run
    check("fetch_github: хук в копии (reference-transaction) при fetch не исполняется", not os.path.exists(_fd + "/pwned-hook")
          and os.path.exists(_fd + "/copy-hook.git/hooks/reference-transaction"))
    # испорченный коммит на «GitHub» (часовой пояс +99999) — fsck копии останавливает
    _sp.run(["git", "clone", "-q", "--bare", _fd + "/w", _fd + "/bad.git"], check=True, env=_f_env)
    _tree = _sp.run(["git", "--git-dir", _fd + "/bad.git", "rev-parse", "main^{tree}"], capture_output=True, text=True, env=_f_env).stdout.strip()
    _bad = _sp.run(["git", "--git-dir", _fd + "/bad.git", "hash-object", "-t", "commit", "-w", "--literally", "--stdin"], capture_output=True,
                   text=True, env=_f_env, input=f"tree {_tree}\nauthor t <t@t> 0 +99999\ncommitter t <t@t> 0 +0000\n\nbad\n").stdout.strip()
    _sp.run(["git", "--git-dir", _fd + "/bad.git", "update-ref", "refs/heads/main", _bad], check=True, env=_f_env)
    inst_mod.GITHUB_URL = _fd + "/bad.git"
    check("fetch_github: испорченный объект с GitHub — отказ на git fsck копии",
          "git fsck копии с GitHub не прошёл" in _stop_text(inst_mod.fetch_github, _fd + "/copy-bad.git", "ghp_x"))
    # боевой транспорт — только https: локальный путь (file) — отказ
    inst_mod.GITHUB_URL, inst_mod.FETCH_PROTOCOLS = _fd + "/gh.git", "https"
    check("fetch_github: боевой FETCH_PROTOCOLS = https — локальный путь (транспорт file) не проходит",
          "git fetch с GitHub не удался" in _stop_text(inst_mod.fetch_github, _fd + "/copy-file.git", "ghp_x"))
    inst_mod.FETCH_PROTOCOLS = "https:file"
    inst_mod.GITHUB_URL = f"ext::sh -c touch% {_fd}/pwned-ext"
    check("fetch_github: транспорт не https (ext::) — отказ, ничего не исполнено",
          "git fetch с GitHub не удался" in _stop_text(inst_mod.fetch_github, _fd + "/copy2.git", "ghp_x")
          and not os.path.exists(_fd + "/pwned-ext"))
finally:
    inst_mod.GITHUB_URL, inst_mod.FETCH_PROTOCOLS = _saved_f
check("fetch_github: токен — заголовком из окружения GIT_CONFIG_* (не в аргументах), только для github.com; хуки и помощник сброшены; "
      "--latest берёт объекты из fetch_github, а не из репозитория пользователя",
      '"GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}"' in inst and '"http.https://github.com/.extraHeader"' in inst
      and '"core.hooksPath=/dev/null"' in inst and 'FETCH_PROTOCOLS = "https"' in inst
      and "    if latest:\n        fetch_github(work + \"/repo.git\", gh_token(user, test))\n    else:\n        import_objects(repo" in inst
      and inst_mod.GITHUB_URL == "https://github.com/latark/tg-read.git" and inst_mod.GITHUB_API.endswith("/repos/latark/tg-read"))

if os.environ.get("TG_TEST_NETWORK") == "1" and os.path.exists(CLT_PY):
    sha = _sp.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    sums = _sp.run(["git", "-C", str(ROOT), "show", f"{sha}:install/SHA256SUMS"], capture_output=True, text=True).stdout
    sums_hash = hashlib.sha256(sums.encode()).hexdigest()
    common = _sp.run(["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"], capture_output=True, text=True).stdout.strip()
    main_repo = str(Path(common).parent)   # рабочее дерево dev — worktree; установщику нужен основной репозиторий (.git — каталог)
    dry_root = tempfile.mkdtemp(dir=WORK_TMP)
    script = _sp.run(["git", "-C", str(ROOT), "show", f"{sha}:install/install.py"], capture_output=True, text=True).stdout
    r = _sp.run([CLT_PY, "-I", "-", "install", sha, sums_hash, main_repo, "--test-root", dry_root], input=script, capture_output=True, text=True)
    check("install.py --test-root: полный прогон (объекты, SHA256SUMS, Python по sha256, зависимости по хешам, подпись, хранитель, скрипты root)",
          r.returncode == 0 and "6/6. Готово" in r.stdout and os.path.exists(f"{dry_root}/opt/tg-readd/libexec/tg-keyguard")
          and os.path.exists(f"{dry_root}/opt/tg-readd/bin/tg-readd-acl-test") and os.path.exists(f"{dry_root}/opt/tg-readd/lib/install.py")
          and os.path.exists(f"{dry_root}/opt/tg-readd/bin/tg-readd-uninstall") and os.path.exists(f"{dry_root}/LaunchAgents/local.tg-read.daemon.plist"))
    upd = Path(f"{dry_root}/opt/tg-readd/bin/tg-readd-update")
    check("install.py: ставит короткую команду tg-readd-update (корневой install.py, режим update) и запоминает репозиторий",
          upd.exists() and os.access(upd, os.X_OK) and "install.py update" in upd.read_text()
          and json.loads(Path(f"{dry_root}/opt/tg-readd/lib/build-info.json").read_text())["repo"] == main_repo)
    r2 = _sp.run([CLT_PY, "-I", "-", "install", sha, "0" * 64, main_repo, "--test-root", tempfile.mkdtemp(dir=WORK_TMP)], input=script,
                 capture_output=True, text=True)
    check("install.py с неверным SUMS: остановка до сборки, ничего не установлено", r2.returncode == 1 and "не совпал с названным" in r2.stderr)
else:
    print("SKIP install.py --test-root (сеть): TG_TEST_NETWORK=1 включает полный прогон")
std = (ROOT / "install" / "python-standalone.txt").read_text(encoding="utf-8")
check("python-standalone.txt: для обеих архитектур https-URL python-build-standalone и sha256 (64 hex)",
      all(re.search(rf"^{a} https://github.com/astral-sh/python-build-standalone/releases/download/\S+ [0-9a-f]{{64}}$", std, re.M)
          for a in ("aarch64", "x86_64")))
fd = (ROOT / "install" / "fetch_deps.py").read_text(encoding="utf-8")
lock = __import__("tomllib").loads((ROOT / "tg_readd.py.lock").read_text(encoding="utf-8"))
check("fetch_deps.py: сверяет sha256 до распаковки, только https; таблица пакетов совпадает с lock-файлом",
      fd.index("hashlib.sha256") < fd.index("extractall") and "только https" in fd
      and {p["name"] for p in lock["package"]} == {"telethon", "pyaes", "pyasn1", "rsa"})
atext = (ROOT / "install" / "acl-test.sh").read_text(encoding="utf-8")
_cancel = re.search(r"grep -qiE -- '([^']+)'", atext).group(1)


def _is_cancel(line):
    return _sp.run(["/usr/bin/grep", "-qiE", "--", _cancel], input=line, text=True).returncode == 0


check("acl-test.sh: «отказ» — только код -128 целиком (и errSecUserCanceled), а не -1280 или 1-128",
      _is_cancel("SecKeychain: error -128\n") and _is_cancel("User canceled the operation.\n")
      and not _is_cancel("error -1280\n") and not _is_cancel("code 21-128x\n"))
check("acl-test.sh: нет eval и скачивания; берёт зонд из корневой установки, а не из рабочей копии",
      "eval " not in atext and "curl" not in atext and "$ROOT/libexec/acl-probe.c" in atext and "$REPO" not in atext)


tmpl = (ROOT / "install" / "local.tg-read.daemon.plist.in").read_text(encoding="utf-8")
filled = tmpl.replace("@INSTALL_ROOT@", tgd.INSTALL_ROOT).replace("@SOCKET@", "/Users/x/Library/Application Support/tg-read/tg-readd.sock") \
    .replace("@LOG@", "/Users/x/Library/Logs/tg-read/tg-readd.log")
pl = plistlib.loads(filled.encode())
check("plist: метка, хранитель по корневому пути, RunAtLoad, перезапуск только после неуспешного выхода, пауза 30 с",
      pl["Label"] == tgd.LABEL and pl["ProgramArguments"] == [tgd.KEYGUARD] and pl["RunAtLoad"] is True
      and pl["KeepAlive"] == {"SuccessfulExit": False} and pl["ThrottleInterval"] == 30)
check("plist: сокет «clients» с правами 0600 — его открывает launchd, хранитель получает его через launch_activate_socket",
      pl["Sockets"]["clients"]["SockPathMode"] == 0o600 and pl["Sockets"]["clients"]["SockPathName"].endswith("tg-readd.sock")
      and "@" not in filled.replace("-->", ""))
check("plist: без переменных окружения и без аргументов — всё фиксировано в корневом бинарнике",
      "EnvironmentVariables" not in pl and len(pl["ProgramArguments"]) == 1)

kg = (ROOT / "keyguard" / "tg-keyguard.c").read_text(encoding="utf-8")
check("хранитель: launch_activate_socket раньше чтения Связки, окна отключены, ключ не печатается и не пишется на диск",
      kg.index("launch_activate_socket") < kg.index("SecItemCopyMatching") and "SecKeychainSetUserInteractionAllowed(false)" in kg
      and "printf(" not in kg.replace("fprintf", "").replace("snprintf", "") and "fopen" not in kg and "open(" not in kg.replace("fprintf", ""))
check("хранитель: ключ — только по каналу fd 3, сокет — fd 4, окружение дочернего процесса фиксировано, пути корневые и проверяются",
      "execve(PYTHON_PATH" in kg and "root_only(PYTHON_PATH)" in kg and "root_only(SCRIPT_PATH)" in kg
      and "getenv" not in kg and "memset_s(key" in kg)
check("хранитель: аккаунт берётся из getpwuid, а не из окружения", "getpwuid(getuid())" in kg)
if shutil.which("clang") and shutil.which("codesign"):
    work = tempfile.mkdtemp(dir=SHORT_TMP)  # здесь launchd создаёт сокет — каталог сокетов
    exe = os.path.join(work, "tg-keyguard")
    cc = sp.run(["clang", "-O2", "-Wall", "-Wextra", "-Werror", "-framework", "Security", "-framework", "CoreFoundation",
                 "-o", exe, str(ROOT / "keyguard" / "tg-keyguard.c")], capture_output=True, text=True)
    check("хранитель собирается без предупреждений", cc.returncode == 0)
    if cc.returncode == 0:
        sp.run(["codesign", "--force", "-s", "-", "-o", "runtime", "-i", "local.tg-read.keyguard", exe], capture_output=True)
        info = sp.run(["codesign", "-d", "-vvv", exe], capture_output=True, text=True).stderr
        ents = sp.run(["codesign", "-d", "--entitlements", "-", exe], capture_output=True, text=True)
        check("хранитель: подпись ad-hoc с hardened runtime, без entitlements (нет get-task-allow и allow-dyld-environment-variables)",
              "flags=0x10002(adhoc,runtime)" in info and "get-task-allow" not in ents.stdout + ents.stderr
              and "dyld-environment" not in ents.stdout + ents.stderr)
        run1 = sp.run([exe], capture_output=True, text=True, timeout=20)
        check("хранитель вне launchd: выход 64 и «запускается только как задание launchd», Связку не читает",
              run1.returncode == 64 and "запускается только как задание launchd" in run1.stderr and run1.stdout == "")
        # то же под настоящим launchd: изолированное задание с тестовым именем записи и некорневой установкой
        test_bin = os.path.join(work, "tg-keyguard-launchd-test")
        cc2 = sp.run(["clang", "-O2", "-DSERVICE_NAME=\"tg-read-nonexistent-test\"", f"-DINSTALL_ROOT=\"{work}/notroot\"",
                      "-framework", "Security", "-framework", "CoreFoundation", "-o", test_bin,
                      str(ROOT / "keyguard" / "tg-keyguard.c")], capture_output=True, text=True)
        sp.run(["codesign", "--force", "-s", "-", "-o", "runtime", test_bin], capture_output=True)
        label = f"local.tg-read.keyguard-test-{os.getpid()}"
        sock = os.path.join(work, "t.sock")
        err_path = os.path.join(work, "t.err")
        plist_path = os.path.join(work, "t.plist")
        Path(plist_path).write_bytes(plistlib.dumps({
            "Label": label, "ProgramArguments": [test_bin], "RunAtLoad": True,
            "Sockets": {"clients": {"SockPathName": sock, "SockPathMode": 0o600}},
            "StandardErrorPath": err_path, "StandardOutPath": err_path}))
        domain = f"gui/{os.getuid()}"
        boot = sp.run(["launchctl", "bootstrap", domain, plist_path], capture_output=True, text=True)
        try:
            if boot.returncode == 0:
                for _ in range(40):
                    if os.path.exists(err_path) and os.path.getsize(err_path):
                        break
                    time.sleep(0.25)
                err_text = Path(err_path).read_text() if os.path.exists(err_path) else ""
                check("хранитель под launchd: сокет «clients» активирован (доказательство запуска launchd), "
                      "дальше отказ только из-за некорневой установки — до чтения Связки",
                      "не принадлежат root" in err_text and "запускается только как задание launchd" not in err_text)
                check("…и сокет создан launchd с правами 600", stat.S_IMODE(os.stat(sock).st_mode) == 0o600)
            else:
                print("SKIP launchctl bootstrap недоступен:", boot.stderr.strip()[:100])
        finally:
            sp.run(["launchctl", "bootout", f"{domain}/{label}"], capture_output=True)
    # C1: раздача дескрипторов под настоящим launchd (сокет приходит как fd 3, pipe() даёт 4 и 5) — до чтения ключа и дальше,
    # до дочернего процесса; поддельная Связка и поддельный Python-скрипт собираются только в тестовой сборке (-DTEST_KEY и т. п.)
    probe_py = os.path.join(work, "probe.py")
    Path(probe_py).write_text(
        "import json, os, socket\n"
        "data = b''\n"
        "while True:\n"
        "    c = os.read(3, 100)\n"
        "    if not c:\n"
        "        break\n"
        "    data += c\n"
        "s = socket.socket(fileno=4)\n"
        "print(json.dumps({'key': data.decode(), 'sockname': s.getsockname(),\n"
        "                  'family': s.family.name, 'fds': sorted(int(x) for x in os.listdir('/dev/fd'))}), flush=True)\n"
        "conn, _ = s.accept()\n"
        "conn.sendall(b'pong')\n")
    fd_bin = os.path.join(work, "kg-fdtest")
    cc3 = sp.run(["clang", "-O2", "-Wall", "-Wextra", "-Werror", "-DTEST_KEY=\"1:hash:SESSION-SECRET\"", "-DTEST_NO_ROOT_CHECK",
                  f"-DPYTHON_PATH=\"{sys.executable}\"", f"-DSCRIPT_PATH=\"{probe_py}\"", "-framework", "Security",
                  "-framework", "CoreFoundation", "-o", fd_bin, str(ROOT / "keyguard" / "tg-keyguard.c")],
                 capture_output=True, text=True)
    check("хранитель: тестовая сборка (-DTEST_KEY, -DTEST_NO_ROOT_CHECK, подмена путей) собирается; боевая сборка этих макросов не использует",
          cc3.returncode == 0 and not re.search(r'"-D[A-Z_]', inst) and "TEST_KEY" not in inst)
    if cc3.returncode == 0:
        sp.run(["codesign", "--force", "-s", "-", "-o", "runtime", fd_bin], capture_output=True)
        label2 = f"local.tg-read.keyguard-fd-{os.getpid()}"
        sock2 = os.path.join(work, "fd.sock")
        out2 = os.path.join(work, "fd.out")
        plist2 = os.path.join(work, "fd.plist")
        Path(plist2).write_bytes(plistlib.dumps({
            "Label": label2, "ProgramArguments": [fd_bin], "RunAtLoad": True,
            "Sockets": {"clients": {"SockPathName": sock2, "SockPathMode": 0o600}},
            "StandardOutPath": out2, "StandardErrorPath": out2}))
        boot2 = sp.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", plist2], capture_output=True, text=True)
        try:
            if boot2.returncode == 0:
                for _ in range(60):
                    if os.path.exists(out2) and "{" in Path(out2).read_text():
                        break
                    time.sleep(0.25)
                lines = [ln for ln in (Path(out2).read_text() if os.path.exists(out2) else "").splitlines() if ln.startswith("{")]
                info = json.loads(lines[0]) if lines else {}
                # имя сокета: до macOS 27 — путь из plist; с 27 launchd привязывает его в своей папке
                # (/var/run/com.apple.launchd.*/clients) и getsockname отдаёт её, а клиенты идут по пути из plist.
                # Что это тот самый сокет, доказывает проверка «клиент дошёл до дочернего процесса» ниже.
                sockname = str(info.get("sockname"))
                check("хранитель под launchd: ключ дошёл до дочернего процесса по fd 3 (канал закрыт на EOF), fd 4 — слушающий Unix-сокет",
                      info.get("key") == "1:hash:SESSION-SECRET" and info.get("family") == "AF_UNIX"
                      and (sockname.endswith("fd.sock")
                           or re.fullmatch(r"/(private/)?var/run/com\.apple\.launchd\.[A-Za-z0-9]+/clients", sockname)))
                check("…в дочернем процессе нет лишних дескрипторов (только 0–2, 3, 4 и служебный каталог /dev/fd)",
                      info and set(info["fds"]) - {0, 1, 2, 3, 4} <= {max(info["fds"])} and {3, 4} <= set(info["fds"]))
                with socket.socket(socket.AF_UNIX) as c:
                    c.settimeout(10)
                    c.connect(sock2)
                    answer = c.recv(4)
                check("…клиент, подключившийся к сокету launchd, дошёл до дочернего процесса (accept на fd 4) — сокет клиентов не затёрт",
                      answer == b"pong")
            else:
                print("SKIP launchctl bootstrap недоступен:", boot2.stderr.strip()[:100])
        finally:
            sp.run(["launchctl", "bootout", f"{domain}/{label2}"], capture_output=True)
    probe = sp.run(["clang", "-O2", "-Wall", "-Wextra", "-Werror", "-framework", "Security", "-framework", "CoreFoundation", "-o",
                    os.path.join(work, "acl-probe"), str(ROOT / "keyguard" / "acl-probe.c")], capture_output=True, text=True)
    check("acl-probe собирается без предупреждений", probe.returncode == 0)
    shutil.rmtree(work, ignore_errors=True)

skill = (ROOT / "skills" / "telegram-read" / "SKILL.md").read_text(encoding="utf-8")
readme = (ROOT / "README.md").read_text(encoding="utf-8")
check("агент-читатель: Opus (проверка 14.10: Haiku пропускал ключевые факты), maxTurns, omitClaudeMd (поля frontmatter Claude Code 2.1.x)",
      re.search(r"^model: opus$", front, re.M) and re.search(r"^maxTurns: \d+$", front, re.M) and re.search(r"^omitClaudeMd: true$", front, re.M))
check("агент-читатель: поиск по корням, второй широкий проход, формат фактов с #id и дословной цитатой",
      "корням" in agent_def and "второй, более широкий проход" in agent_def.casefold() and "цитата дословно" in agent_def)
check("скилл: два режима (экономный/полный), правило выбора и «при сомнении — экономный», бюджеты, /clear, читатель на Opus без переопределения модели",
      all(k in skill for k in ("экономный", "Полный режим", "Сомневаешься — экономный", "/clear", "model: opus"))
      and "model: haiku" not in skill and 'model: "sonnet"' not in skill)
check("скилл: полный режим — оценка объёма, порог 1 000 000, split, map параллельно, reduce, verify, отчёт о покрытии",
      all(k in skill for k in ("split ВЫГРУЗКА --estimate", "1 000 000", "параллельно", "**Reduce:**", "tg_read.py verify", "что не покрыто")))
check("скилл: запрет -o -, запасной путь без tg-reader, ссылки и память — только по просьбе/подтверждению",
      "Не используй `-o -`" in skill and "агента `tg-reader` нет" in skill and "Ссылки из чатов не открывай" in skill
      and "в память, CLAUDE.md, базу знаний и заметки" in skill)
check("скилл и README: нигде не просят нажать «Разрешить» в окне про ключ вне шагов установки; правило — «Отказать»",
      "нажмите «Разрешить»" not in skill and "жмёт «Разрешить»" not in skill and "«Отказать»" in skill and "«Отказать»" in readme
      and "Разрешать всегда" in readme)
check("скилл: процесс поднимается kickstart без вопросов к пользователю (окон нет)", "tg-readd kickstart" in skill and "ничего не просит у пользователя" in skill)
release = re.search(r"<key>CFBundleShortVersionString</key>\s*<string>([^<]+)", (ROOT / "app/mac/Resources/Info.plist").read_text(encoding="utf-8"))[1]
check("версия выпуска одна: приложение, служба и клиент", release == tgd.VERSION
      and f'app_version="{release}"' in (ROOT / "tg_read.py").read_text(encoding="utf-8"))

# --- H1: манифест SHA256SUMS и доставка установщика (второй канал) ---------------------------------------------------------------------

sums_path = ROOT / "install" / "SHA256SUMS"
sums_bytes = sums_path.read_bytes()
expected = "".join(f"{hashlib.sha256((ROOT / rel).read_bytes()).hexdigest()}  {rel}\n" for rel in sorted(inst_mod.PYTHON_MODULE_FILES))
check("SHA256SUMS актуален: совпадает с пересчётом по файлам коммита (после правки — python3 install/make_sums.py), ровно один перевод строки в конце",
      sums_bytes.decode() == expected and sums_bytes.endswith(b"\n") and not sums_bytes.endswith(b"\n\n"))
check("PYTHON_MODULE_FILES покрывает всё, что ставит root: install.py, fetch_deps.py, python-standalone.txt, plist, acl-test.sh, хранитель, acl-probe.c, tg_readd.py, lock",
      set(inst_mod.PYTHON_MODULE_FILES) == {"install/install.py", "install/fetch_deps.py", "install/python-standalone.txt",
                                            "install/local.tg-read.daemon.plist.in", "install/acl-test.sh", "keyguard/tg-keyguard.c",
                                            "keyguard/acl-probe.c", "keyguard/tg-confirm.m", "install/local.tg-read.confirm.policy",
                                            "tg_readd.py", "tg_access.py", "tg_readd.py.lock",
                                            "install/update_check.py", "tg_readd_linux.py", "install/install_linux.py",
                                            "install/tg-readd.service.in", "install/tg-readd.socket.in"})

mf_src = tempfile.mkdtemp(dir=WORK_TMP)
for rel in inst_mod.PYTHON_MODULE_FILES:
    os.makedirs(os.path.dirname(f"{mf_src}/{rel}"), exist_ok=True)
    Path(f"{mf_src}/{rel}").write_text("содержимое " + rel)
Path(f"{mf_src}/install/SHA256SUMS").write_text("".join(
    f"{hashlib.sha256(Path(f'{mf_src}/{rel}').read_bytes()).hexdigest()}  {rel}\n" for rel in sorted(inst_mod.PYTHON_MODULE_FILES)))
good_sums = hashlib.sha256(Path(f"{mf_src}/install/SHA256SUMS").read_bytes()).hexdigest()


def manifest_result(mutate=None, sums=None):
    if mutate:
        mutate()
    try:
        inst_mod.verify_manifest(mf_src, sums or good_sums)
        return "ok"
    except inst_mod.Stop as e:
        return str(e)


check("verify_manifest: манифест и все файлы сходятся — проходит", manifest_result() == "ok")
check("verify_manifest: sha256 манифеста не равен названному ревьюером — остановка", "не совпал с названным" in manifest_result(sums="0" * 64))
Path(f"{mf_src}/tg_readd.py").write_text("подменено")
check("verify_manifest: файл коммита отличается от записи в манифесте — остановка", "tg_readd.py не совпал" in manifest_result())
Path(f"{mf_src}/tg_readd.py").write_text("содержимое tg_readd.py")
lines = Path(f"{mf_src}/install/SHA256SUMS").read_text().splitlines(keepends=True)
Path(f"{mf_src}/install/SHA256SUMS").write_text("".join(ln for ln in lines if "keyguard/tg-keyguard.c" not in ln))
new_sums = hashlib.sha256(Path(f"{mf_src}/install/SHA256SUMS").read_bytes()).hexdigest()
os.rename(f"{mf_src}/tg_access.py", f"{mf_src}/away")
older = manifest_result(sums=new_sums)
os.rename(f"{mf_src}/away", f"{mf_src}/tg_access.py")
check("verify_manifest: коммит старше установщика (нет его файла) — понятный отказ, а не трассировка", "нет tg_access.py" in older
      and "старше установщика" in older and "make_sums.py --command" in older)
check("verify_manifest: в манифесте нет записи для нужного файла — остановка", "нет записи для keyguard/tg-keyguard.c" in manifest_result(sums=new_sums))

check("блок установки из README после sudo-звена сам выполняет tg-readd setup (lock-key или login внутри, без вопросов)",
      (lambda t: "/usr/bin/sudo" in t and t.index("/usr/bin/sudo") < t.index("/usr/local/opt/tg-readd/bin/tg-readd setup"))(
          (ROOT / "README.md").read_text(encoding="utf-8").split("<!-- bootstrap:begin -->", 1)[1].split("<!-- bootstrap:end -->", 1)[0]))
# настоящая команда из README (между маркерами), с подменой последнего звена (sudo+python) на запись текста в файл
readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
block = re.search(r"<!-- bootstrap:begin -->\s*```bash\n(.*?)```", readme_text, re.S).group(1)
block = "\n".join(ln[3:] if ln.startswith("   ") else ln for ln in block.splitlines())


def boot_repo():
    repo = tempfile.mkdtemp(dir=WORK_TMP)
    for cmd in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        _sp.run(["git", "-C", repo, *cmd], check=True, capture_output=True)
    os.makedirs(repo + "/install")
    Path(repo + "/install/install.py").write_text("print('настоящий установщик')\n")
    manifest = f"{hashlib.sha256(Path(repo + '/install/install.py').read_bytes()).hexdigest()}  install/install.py\n"
    Path(repo + "/install/SHA256SUMS").write_text(manifest)
    _sp.run(["git", "-C", repo, "add", "."], check=True, capture_output=True)
    _sp.run(["git", "-C", repo, "commit", "-q", "-m", "m"], check=True, capture_output=True)
    sha_ = _sp.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    return repo, sha_, hashlib.sha256(manifest.encode()).hexdigest()


def run_boot(repo, sha_, sums_, shell="/bin/zsh -f -c"):
    """Настоящий шаблон из README в чистом zsh -f; последнее звено (sudo + интерпретатор CLT) заменено записью доставленного текста в файл."""
    outfile = tempfile.mkdtemp(dir=WORK_TMP) + "/delivered.py"
    last = [ln for ln in block.splitlines() if "/usr/bin/sudo" in ln][0]
    cmd_text = block.replace(last, f'printf "%s\\n" "$I" > {outfile}').replace("/usr/local/opt/tg-readd/bin/tg-readd setup", ":")
    cmd_text = cmd_text.replace('"$HOME/projects/other/tg-read"', repo).replace("<SHA>", sha_).replace("<SUMS>", sums_)
    r = _sp.run(shell.split() + [cmd_text], capture_output=True, text=True)
    return r, (Path(outfile).read_text() if os.path.exists(outfile) else None)


repo1, sha1, sums1 = boot_repo()
r, delivered = run_boot(repo1, sha1, sums1)
check("команда установки из README: исходный репозиторий — текст install.py доставлен root-звену без изменений",
      r.returncode == 0 and delivered == "print('настоящий установщик')\n")
r, delivered = run_boot(repo1, sha1, "1" * 64)
check("…неверный SUMS — остановка до sudo, текст не доставлен", r.returncode == 1 and delivered is None and "SHA256SUMS не совпала" in r.stderr)
repo2, sha2, sums2 = boot_repo()
blob = _sp.run(["git", "-C", repo2, "rev-parse", "HEAD:install/install.py"], capture_output=True, text=True).stdout.strip()
evil = _sp.run(["git", "-C", repo2, "hash-object", "-w", "--stdin"], input="print('ПОДМЕНА')\n", capture_output=True, text=True).stdout.strip()
_sp.run(["git", "-C", repo2, "replace", "-f", blob, evil], check=True, capture_output=True)
shown = _sp.run(["git", "-C", repo2, "show", f"{sha2}:install/install.py"], capture_output=True, text=True).stdout
r, delivered = run_boot(repo2, sha2, sums2)
check("git replace (refs/replace) подменяет install.py у обычного git show, но не у команды установки (--no-replace-objects): доставлен настоящий текст",
      "ПОДМЕНА" in shown and delivered == "print('настоящий установщик')\n")
repo3, sha3, sums3 = boot_repo()
blob3 = _sp.run(["git", "-C", repo3, "rev-parse", "HEAD:install/install.py"], capture_output=True, text=True).stdout.strip()
obj = Path(repo3) / ".git" / "objects" / blob3[:2] / blob3[2:]
evil_body = "print('LOOSE-ПОДМЕНА')\n".encode()

os.chmod(obj, 0o644)
obj.write_bytes(zlib.compress(b"blob %d\0" % len(evil_body) + evil_body))
shown3 = _sp.run(["git", "-C", repo3, "show", f"{sha3}:install/install.py"], capture_output=True, text=True).stdout
r, delivered = run_boot(repo3, sha3, sums3)
check("loose-объект с настоящим именем и чужим содержимым: git show печатает чужое, команда установки останавливается по хешу, текст не доставлен",
      "LOOSE-ПОДМЕНА" in shown3 and r.returncode == 1 and delivered is None and "не совпал с SHA256SUMS" in r.stderr)
r_fsck = _sp.run(["git", "-C", repo3, "fsck"], capture_output=True, text=True)
check("…а git fsck в root-установщике такой объект ловит (import_objects)", r_fsck.returncode != 0)
check("в команде установки: builtin exec /usr/bin/env -i, абсолютные /usr/bin/git --no-replace-objects, /usr/bin/shasum, /usr/bin/sudo; gh и сети нет",
      block.lstrip().startswith("builtin exec /usr/bin/env -i")
      and all(k in block for k in ("/usr/bin/git --no-replace-objects", "/usr/bin/shasum", "/usr/bin/sudo", "GIT_NO_REPLACE_OBJECTS=1"))
      and "gh" not in re.findall(r"\b[a-z]+\b", block.replace("github", "")) and "api" not in block and "curl" not in block
      and "подменить по дороге нечем" not in readme_text)

# FIFO в .git/objects не вешает установку
fifo_repo = tempfile.mkdtemp(dir=WORK_TMP)
for cmd in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
    _sp.run(["git", "-C", fifo_repo, *cmd], check=True, capture_output=True)
Path(fifo_repo + "/f").write_text("x")
_sp.run(["git", "-C", fifo_repo, "add", "."], check=True, capture_output=True)
_sp.run(["git", "-C", fifo_repo, "commit", "-q", "-m", "m"], check=True, capture_output=True)
os.mkfifo(fifo_repo + "/.git/objects/zz-fifo")
t0 = time.monotonic()
inst_mod.import_objects(fifo_repo, tempfile.mkdtemp(dir=WORK_TMP) + "/r.git")
check("import_objects: FIFO в objects пропускается без зависания", time.monotonic() - t0 < 20)
# цепочка ссылок «x -> . ; y -> x/..» (L2): любая цель с «..» отвергается
res = extract([("x", "sym", "."), ("y", "sym", "x/..")], True)
check("safe_extract: цепочка ссылок через «.» и «..» не обходит проверку", res[0].startswith("stop"))

# --- activate и lock-key из корневой копии --------------------------------------------------------------------------------------

act_calls = []
saved = (tgd.check_installed, tgd.launchctl, tgd.PLIST_PATH, tgd.KEYGUARD, tgd.RUN_DIR, tgd.LOG_DIR)
act_dir = tempfile.mkdtemp(dir=WORK_TMP)
Path(act_dir + "/agent.plist").write_text("x")
Path(act_dir + "/kg").write_text("x")
tgd.check_installed, tgd.PLIST_PATH, tgd.KEYGUARD = (lambda: None), act_dir + "/agent.plist", act_dir + "/kg"
tgd.RUN_DIR, tgd.LOG_DIR = act_dir + "/run", act_dir + "/log"
tgd.launchctl = lambda *a: act_calls.append(a) or SimpleNamespace(returncode=1 if a[0] == "print" else 0, stdout="", stderr="")
with contextlib.redirect_stdout(io.StringIO()):
    code = tgd.cmd_activate(None)
check("tg-readd activate: каталоги состояния и журнала 700, bootout и bootstrap корневого plist в домене пользователя",
      code == 0 and stat.S_IMODE(os.stat(act_dir + "/run").st_mode) == 0o700 and stat.S_IMODE(os.stat(act_dir + "/log").st_mode) == 0o700
      and [c[0] for c in act_calls] == ["bootout", "print", "bootstrap"] and act_calls[2][2] == tgd.PLIST_PATH)


def racing_launchctl(gone_after, fail_boots, log):
    """launchd после bootout: служба видна ещё gone_after вызовов print, первые fail_boots bootstrap — «5: Input/output error»."""
    state = {"print": 0, "boot": 0}

    def lc(*a):
        log.append(a[0])
        if a[0] == "print":
            state["print"] += 1
            return SimpleNamespace(returncode=0 if state["print"] <= gone_after else 113, stdout="", stderr="")
        if a[0] == "bootstrap":
            state["boot"] += 1
            ok = state["boot"] > fail_boots
            return SimpleNamespace(returncode=0 if ok else 5, stdout="", stderr="" if ok else "Bootstrap failed: 5: Input/output error")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    return lc


saved_sleep = time.sleep
time.sleep = lambda s: None
act_calls.clear()
race_log = []
tgd.launchctl = racing_launchctl(2, 2, race_log)
with contextlib.redirect_stdout(io.StringIO()):
    code = tgd.cmd_activate(None)
check("tg-readd activate: служба ещё выгружается, первые bootstrap — «5: Input/output error» — ждёт и повторяет, агент загружен",
      code == 0 and race_log == ["bootout", "print", "print", "print", "bootstrap", "bootstrap", "bootstrap"])
tgd.launchctl = racing_launchctl(0, 99, [])
try:
    with contextlib.redirect_stdout(io.StringIO()):
        tgd.cmd_activate(None)
    ok = False
except SystemExit as e:
    ok = "Input/output error" in str(e.code)
check("tg-readd activate: bootstrap так и не прошёл — отказ с текстом launchd", ok)
time.sleep = saved_sleep

inst_mod = load("inst_mod", "install/install.py")
for label, (gone, n_fail), want in (("гонка", (3, 4), (0, 4, 5)), ("сразу", (0, 0), (0, 1, 1)), ("не прошёл", (0, 99), (5, 1, 10))):
    log = []
    r = inst_mod.bootstrap_agent("gui/501", "local.x", "/p.plist", launchctl=racing_launchctl(gone, n_fail, log), sleep=lambda s: None)
    got = (r.returncode, log.count("print"), log.count("bootstrap"))
    check(f"install: перезапуск агента после bootout ({label}) — ждёт выгрузки и повторяет bootstrap: {got}", got == want)
log = []
r = inst_mod.bootstrap_agent("gui/501", "local.x", "/p.plist", launchctl=racing_launchctl(999, 0, log), sleep=lambda s: None)
check("install: служба не выгружается — ждёт не больше BOOT_WAIT проверок и всё равно пробует bootstrap",
      log.count("print") == inst_mod.BOOT_WAIT and log.count("bootstrap") == 1 and r.returncode == 0)
tgd.PLIST_PATH = act_dir + "/missing.plist"
try:
    tgd.cmd_activate(None)
    ok = False
except SystemExit as e:
    ok = "Сначала установка" in str(e.code)
check("tg-readd activate без установки — понятный отказ", ok)
tgd.check_installed, tgd.launchctl, tgd.PLIST_PATH, tgd.KEYGUARD, tgd.RUN_DIR, tgd.LOG_DIR = saved
check("tg_readd.py: check_installed вызывается в serve, activate и (через main) в login, logout, lock-key",
      all("check_installed()" in inspect.getsource(f) for f in (tgd.cmd_activate, tgd.cmd_serve))
      and inspect.getsource(tgd.main).count("check_installed()") >= 2)




async def _who_by_session(api_id, api_hash, session):
    if session == "молчит":
        raise tgd.WhoUnknown("сеть")
    return None if session == "отозвана" else (1, "")


_real_who, tgd.session_who = tgd.session_who, _who_by_session
_two = SimpleNamespace(api_id=1, api_hash="h", accounts=[["main", 1, "жива"], ["work", 2, "отозвана"]])
_ok = SimpleNamespace(api_id=1, api_hash="h", accounts=[["main", 1, "жива"], ["work", 2, "жива"]])
_net = SimpleNamespace(api_id=1, api_hash="h", accounts=[["main", 1, "молчит"], ["work", 2, "отозвана"]])
_got = [asyncio.run(tgd.revoked_account(r)) for r in (_two, _ok, _net)]
tgd.session_who = _real_who
check("login без имени: из нескольких аккаунтов входит в тот, который Telegram больше не принимает; сбой сети на другом не мешает", _got == ["work", None, "work"]
      and "await revoked_account(ring)" in inspect.getsource(tgd.cmd_login))

# setup: одна команда после установки — activate, затем lock-key (запись есть) или login (записи нет), без вопросов
steps = []
sv = {n: getattr(tgd, n) for n in ("cmd_activate", "kc_exists", "run_lock_key", "cmd_login", "cmd_kickstart", "cmd_status", "launchctl")}
tgd.cmd_activate = lambda a, hint=True: steps.append("activate") or 0
tgd.run_lock_key = lambda a: steps.append("lock-key") or 0


_qr, _setup_input = [], builtins.input


async def _fake_login(a):
    steps.append("login")
    _qr.append(a.qr)


builtins.input = lambda *a: (_ for _ in ()).throw(AssertionError("setup ничего не спрашивает"))


tgd.cmd_login = _fake_login
tgd.cmd_kickstart = lambda a: steps.append("kickstart") or 0
tgd.cmd_status = lambda a: steps.append("status") or 0
tgd.launchctl = lambda *a: SimpleNamespace(returncode=0, stdout="", stderr="")
tgd.wait_down = lambda sec: True
tgd.wait_up = lambda sec, since: False
tgd.kc_exists = lambda service=tgd.SERVICE: True
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    code = tgd.cmd_setup(None)
check("setup: запись есть, но свежий процесс не читает ключ — lock-key (сбой проверки = «не привязано»)",
      code == 0 and steps == ["activate", "lock-key"] and buf.getvalue().strip().splitlines()[-1].startswith("ИТОГ: процесс tg-read поднялся"))
steps.clear()
tgd.kc_exists = lambda service=tgd.SERVICE: False
tgd.wait_up = lambda sec, since: True
with contextlib.redirect_stdout(io.StringIO()):
    code = tgd.cmd_setup(None)
check("setup: записи нет — activate, login, kickstart, status (без lock-key)",
      code == 0 and steps == ["activate", "login", "kickstart", "status"])
check("setup: первый вход — сразу по QR-коду, без вопроса", _qr == [True])
steps.clear()
tgd.cmd_kickstart = lambda a: steps.append("kickstart") or 3
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    code = tgd.cmd_setup(None)
check("setup: процесс не поднялся — код 1 и честный итог", code == 1 and "не поднялся" in buf.getvalue())
steps.clear()
tgd.wait_up = lambda sec, since: True
tgd.kc_exists = lambda service=tgd.SERVICE: True
with contextlib.redirect_stdout(io.StringIO()):
    code = tgd.cmd_setup(None)
check("setup: процесс уже читает ключ без окна — запись не пересоздаётся (нет лишнего lock-key)",
      code == 0 and "lock-key" not in steps and steps[0] == "activate")


def boom(service=tgd.SERVICE):
    raise SystemExit("наличие записи неизвестно")


steps.clear()
tgd.kc_exists = boom
try:
    tgd.cmd_setup(None)
    ok = False
except SystemExit:
    ok = steps == ["activate"]   # ни login, ни lock-key вслепую
check("setup: сбой security при проверке записи — остановка, без login и lock-key", ok)
tgd.wait_down = lambda sec: False
tgd.kc_exists = lambda service=tgd.SERVICE: False
steps.clear()
tgd.cmd_kickstart = lambda a: steps.append("kickstart") or 0
with contextlib.redirect_stdout(io.StringIO()):
    code = tgd.cmd_setup(None)
check("setup: прежний процесс не остановился — итог «не поднялся», kickstart не засчитывается", code == 1 and "kickstart" not in steps)
# конец setup: связь ещё не поднялась — ждём, а не пугаем «нет связи»; есть беда — полный status
_net = {"account": "Имя", "access": "read", "network": "нет связи"}
_good = {"account": "Имя", "access": "read", "network": None}


def _ready(replies, seconds=5):
    left, saved_rq, saved_notes = list(replies), tgd.request_socket, tgd.install_notes

    async def rq(op, **kw):
        return {"status": left.pop(0) if len(left) > 1 else left[0]} if left[0] else None

    tgd.request_socket, tgd.install_notes = rq, list
    steps.clear()
    try:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            tgd.show_ready(None, seconds)
    finally:
        tgd.request_socket, tgd.install_notes = saved_rq, saved_notes
    return out.getvalue(), list(steps)


check("setup: сначала связи нет, потом есть — одна строка без «Нет связи»", (r := _ready([_net, _good]))[1] == [] and "Связь с Telegram есть. Аккаунты: Имя" in r[0] and "Нет связи" not in r[0])
check("setup: связь не поднялась, вход не принят, ответа нет — полный status",
      [_ready(x, 0)[1] for x in ([_net], [{**_good, "auth_lost": "REVOKED"}], [None])] == [["status"]] * 3)
for n, v in sv.items():
    setattr(tgd, n, v)
builtins.input = _setup_input
del tgd.wait_up, tgd.wait_down

# --- сбой каждой проверки безопасности = «нет» (fail-closed) ---
tgd_fresh = load("tgd_fresh", "tg_readd.py")
saved_sec = tgd_fresh._security   # настоящие функции: ранние тесты подменяли kc_exists в tgd
for rc, label in ((0, "найдена"), (44, "не найдена"), (1, "код 1"), (36, "связка заперта (36)"), (-9, "убит")):
    tgd_fresh._security = lambda *a, rc=rc, **k: SimpleNamespace(returncode=rc, stdout="", stderr="")
    try:
        res = tgd_fresh.kc_exists()
        good = (rc == 0 and res is True) or (rc == 44 and res is False)
    except SystemExit:
        good = rc not in (0, 44)
    check(f"kc_exists: код security {rc} ({label}) — только 0 даёт True, только 44 даёт False, остальное — остановка", good)


def no_security(*a, **k):
    raise FileNotFoundError("security")


tgd_fresh._security = no_security
try:
    tgd_fresh.kc_exists()
    ok = False
except SystemExit:
    ok = True
check("kc_exists: security не запустился — остановка, а не «записи нет»", ok)
tgd_fresh._security = saved_sec

hello_good = {"id": 0, "proto": tgd.PROTO, "dc": 2, "ip": "x", "port": 443}
check("hello_ok: настоящий ответ — да; пустой, None, список, отказ, чужая версия, ошибка — нет",
      tgd.hello_ok(hello_good) and not any(tgd.hello_ok(x) for x in (None, {}, [], "ok", {"refused": "x"}, {**hello_good, "proto": 99},
                                                                        {"proto": tgd.PROTO, "refused": "x"}, 1)))
real_req = tgd.request_socket
now_ts = time.time()
status_ok = {"status": {"pid": os.getpid(), "started": now_ts + 1}}


def fake_req(replies):
    async def f(op, run_dir=None, timeout=3):
        return replies.get(op)
    return f


good = {"status": status_ok, "hello": hello_good}
cases = [("свежий и живой", good, now_ts, True),
         ("процесс старше момента activate (старый ещё не умер)", {**good, "status": {"status": {"pid": os.getpid(), "started": now_ts - 50}}}, now_ts, False),
         ("ответ status пустой", {**good, "status": None}, now_ts, False),
         ("ответ status — не словарь", {**good, "status": ["x"]}, now_ts, False),
         ("в status нет started", {**good, "status": {"status": {"pid": os.getpid()}}}, now_ts, False),
         ("pid — строка", {**good, "status": {"status": {"pid": "1", "started": now_ts + 1}}}, now_ts, False),
         ("pid не существует", {**good, "status": {"status": {"pid": 2 ** 22 + 12345, "started": now_ts + 1}}}, now_ts, False),
         ("hello с отказом", {**good, "hello": {"refused": "x"}}, now_ts, False),
         ("hello не пришёл", {**good, "hello": None}, now_ts, False)]
for label, replies, since, want in cases:
    tgd.request_socket = fake_req(replies)
    check(f"fresh_process: {label} — {'да' if want else 'нет'}", tgd.fresh_process(since) is want)
tgd.request_socket = real_req

for label, stdin_val in (("stdin=None", None), ("stdin без isatty", object())):
    saved_in = sys.stdin
    sys.stdin = stdin_val
    try:
        tgd.require_terminal("setup")
        ok = False
    except SystemExit as e:
        ok = "только из терминала" in str(e.code)
    finally:
        sys.stdin = saved_in
    check(f"require_terminal: {label} — отказ, а не пропуск", ok)

ci_root = tempfile.mkdtemp(dir=WORK_TMP)
saved_ci = (tgd.INSTALL_ROOT, tgd.__file__)
tgd.INSTALL_ROOT, tgd.__file__ = ci_root, ci_root + "/lib/tg_readd.py"   # файла нет: lstat падает
try:
    tgd.check_installed()
    ok = False
except SystemExit as e:
    ok = "не продолжаю" in str(e.code) or "Это действие" in str(e.code)
tgd.INSTALL_ROOT, tgd.__file__ = saved_ci
check("check_installed: файла нет или lstat не удался — остановка с текстом, а не трассировка/пропуск", ok)

saved_root = tgd.INSTALL_ROOT
for label, content in (("нет файла", None), ("битый JSON", "{"), ("не словарь", "[1]"), ("нет python_release", "{}"),
                       ("дата не разбирается", '{"python_release": "вчера"}')):
    nroot = tempfile.mkdtemp(dir=WORK_TMP)
    os.mkdir(nroot + "/lib")
    if content is not None:
        Path(nroot + "/lib/build-info.json").write_text(content)
    tgd.INSTALL_ROOT = nroot
    notes = tgd.install_notes()
    check(f"install_notes: build-info.json — {label}: предупреждение «возраст неизвестен», а не молчание", any("неизвестен" in n for n in notes))
tgd.INSTALL_ROOT = saved_root

check("install.py update: перезапуск без lock-key только при непустом и равном CDHash (сбой чтения codesign = «изменился»)",
      'if mode == "update" and new_cd and old_cd and old_cd == new_cd:' in inst)
# recorded_repo (install.py): любой сбой — остановка
inst_mod.TRUSTED_UID = os.getuid()
for label, content in (("не словарь", "[1]"), ("repo — число", '{"repo": 5}'), ("repo с пробелами", '{"repo": "/a b"}'),
                       ("repo относительный", '{"repo": "x/y"}'), ("битый JSON", "{")):
    rr = tempfile.mkdtemp(dir=WORK_TMP)
    os.mkdir(rr + "/lib")
    Path(rr + "/lib/build-info.json").write_text(content)
    try:
        inst_mod.recorded_repo(rr)
        ok = False
    except inst_mod.Stop:
        ok = True
    check(f"recorded_repo: {label} — остановка", ok)
inst_mod.TRUSTED_UID = 0

# --- ревизия 5: чистая оболочка, make_sums --command, uninstall без CLT, acl-test, ACCOUNT, status ----------------------------------

# zsh -f и dotfiles: функции и алиасы из ~/.zshenv перехватывают вызовы (даже по абсолютному пути); в zsh -f их нет
zd = tempfile.mkdtemp(dir=WORK_TMP)
Path(zd + "/.zshenv").write_text("function exec { echo HIJACK-EXEC; }\nfunction /usr/bin/env { echo HIJACK-ENV; }\n")
zenv = {"HOME": zd, "ZDOTDIR": zd, "PATH": "/usr/bin:/bin"}


def zsh(args, cmd):
    return _sp.run(["/bin/zsh", *args, "-c", cmd], capture_output=True, text=True, env=zenv).stdout.strip()


Path(zd + "/.zshenv").write_text("function exec { echo HIJACK-EXEC; }\n")
check("dotfiles перехватывают exec функцией (обычная оболочка), а «builtin exec» — нет",
      zsh([], "exec /usr/bin/env -i /bin/echo clean") == "HIJACK-EXEC" and zsh([], "builtin exec /usr/bin/env -i /bin/echo clean") == "clean")
Path(zd + "/.zshenv").write_text("function /usr/bin/env { echo HIJACK-ENV; }\n")
check("dotfiles перехватывают даже /usr/bin/env по абсолютному пути (в обычной оболочке), а в «zsh -f» — нет: поэтому шаги с паролем только в zsh -f",
      zsh([], "builtin exec /usr/bin/env -i /bin/echo clean") == "HIJACK-ENV" and zsh(["-f"], "builtin exec /usr/bin/env -i /bin/echo clean") == "clean")
r, delivered = run_boot(repo1, sha1, sums1)
check("команда из README в zsh -f: доставлен настоящий текст (оболочка заменяется на env -i + bash)", r.returncode == 0 and delivered == "print('настоящий установщик')\n")

# make_sums.py --command: готовая команда для HEAD (в тестовом репозитории копия make_sums + README + install.py + манифест)
cmd_repo = tempfile.mkdtemp(dir=WORK_TMP)
for rel in inst_mod.PYTHON_MODULE_FILES + ("install/make_sums.py", "README.md", "install/SHA256SUMS"):
    os.makedirs(os.path.dirname(f"{cmd_repo}/{rel}"), exist_ok=True)
    shutil.copy(ROOT / rel, f"{cmd_repo}/{rel}")
for cmd in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["add", "."], ["commit", "-q", "-m", "m"]):
    _sp.run(["git", "-C", cmd_repo, *cmd], check=True, capture_output=True)
cmd_sha = _sp.run(["git", "-C", cmd_repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
r = _sp.run([sys.executable, f"{cmd_repo}/install/make_sums.py", "--command"], capture_output=True, text=True)
want_sums = hashlib.sha256((ROOT / "install" / "SHA256SUMS").read_bytes()).hexdigest()
check("make_sums.py --command: печатает команду для HEAD с подставленными SHA и SUMS (из шаблона README), в stderr — SHA, SUMS и как запускать",
      r.returncode == 0 and f"' _ {cmd_sha} {want_sums} " in r.stdout and "<SHA>" not in r.stdout and "<SUMS>" not in r.stdout
      and r.stdout.lstrip().startswith("builtin exec /usr/bin/env -i") and "/bin/zsh -f" in r.stderr and cmd_sha in r.stderr)
r = _sp.run([sys.executable, f"{cmd_repo}/install/make_sums.py", "--command", "--update"], capture_output=True, text=True)
_upd_lines = r.stdout.strip().splitlines()
check("make_sums.py --command --update: команда обновления в env -i с /usr/bin/sudo, SHA и SUMS — короткими строками с «\\» (не рвётся при вставке); в stderr — /bin/zsh -f",
      r.returncode == 0 and r.stdout.startswith("builtin exec /usr/bin/env -i ") and len(_upd_lines) == 4
      and all(ln.endswith(" \\") and len(ln) <= 80 for ln in _upd_lines[:-1])
      and " ".join(ln.rstrip("\\").strip() for ln in _upd_lines).endswith(f"/usr/bin/sudo /usr/local/opt/tg-readd/bin/tg-readd-update {cmd_sha} {want_sums}")
      and "/bin/zsh -f" in r.stderr)


def _upd_hint(installed_text):
    """stderr make_sums --command --update при установленном install.py с этим текстом (None — установки нет)."""
    d = tempfile.mkdtemp(dir=WORK_TMP)
    path = f"{d}/install.py"
    if installed_text is not None:
        Path(path).write_text(installed_text, encoding="utf-8")
    return _sp.run([sys.executable, f"{cmd_repo}/install/make_sums.py", "--command", "--update"], capture_output=True, text=True,
                   env={**os.environ, "TG_READ_INSTALLED_PY": path}).stderr


_cur_inst = (ROOT / "install" / "install.py").read_text(encoding="utf-8")
check("make_sums.py --update: установщик в коммите новее установленного — «выполнить ДВАЖДЫ»; тот же — без подсказки; установки нет — «нужна первая установка»",
      "ДВАЖДЫ" in _upd_hint(_cur_inst + "\n# старая версия\n") and "ДВАЖДЫ" not in _upd_hint(_cur_inst)
      and "не установлен" not in _upd_hint(_cur_inst) and "нужна первая установка" in _upd_hint(None))
Path(f"{cmd_repo}/tg_readd.py").write_text("правка")
r = _sp.run([sys.executable, f"{cmd_repo}/install/make_sums.py", "--command"], capture_output=True, text=True)
check("make_sums.py --command: при незакоммиченных правках отказ (команда только для чистого коммита)", r.returncode != 0 and "незакоммиченные" in r.stderr)
check("README: «команду копировать только из сообщения ревьюера, не отсюда»; Терминал → Оболочка → Новая команда… → /bin/zsh -f; GitHub — хранилище, а не защита",
      "Команду копируйте только из сообщения ревьюера" in readme_text and "Новая команда…" in readme_text and "/bin/zsh -f" in readme_text
      and "Сама команда по сети ничего не проверяет" in readme_text and "Терминал.app" in readme_text)
check("README: установка сам и с ассистентом, обновление (дважды при новом установщике), удаление, второй Mac; клон по https",
      all(k in readme_text for k in ("**Установка — сам**", "**Установка — с ассистентом.**", "**Обновление**", "**Удаление**", "**Второй Mac**",
                                     "git clone https://github.com/latark/tg-read.git ~/projects/other/tg-read", "Shell → New Command…", "Сверить `SHA`", "make_sums.py --command --update",
                                     "выполнить дважды", "[AGENTS.md](AGENTS.md)", "ln -s ~/projects/other/tg-read/agents/tg-reader.md",
                                     "команда порвалась при вставке", "в репозитории нет коммита")))
_agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
check("AGENTS.md: ассистент готовит команду (make_sums), человек вводит пароли в /bin/zsh -f; sudo/login/lock-key/setup/security — только человек; "
      "сырые выгрузки — только изолированный читатель; разработка — по CLAUDE.md",
      all(k in _agents for k in ("make_sums.py --command", "--command --update", "/bin/zsh -f", "Только человек", "`sudo`", "`login`", "`lock-key`",
                                 "`setup`", "`security`", "псевдотерминал", "«Отказать»", "tg-reader", "сырые файлы выгрузок не читай",
                                 "777000", "[CLAUDE.md](CLAUDE.md)"))
      and "Разрешать всегда»" not in _agents.replace("Не советуй «Разрешить» или «Разрешать всегда»", ""))
check("скилл: установка, обновление и удаление — по AGENTS.md (ассистент печатает команду, пользователь выполняет), в описании скилла есть установка",
      "по `AGENTS.md` репозитория" in skill and "установить, обновить или удалить tg-read" in skill.split("---")[1])

# uninstall не требует Command Line Tools
body = inst[inst.index("    # инструменты и каталоги назначения проверены"):]
check("install.py: ветка uninstall идёт до проверки git/clang/CLT и проверяет только launchctl и каталоги",
      body.index('mode == "uninstall"') < body.index("GIT, CLANG, CODESIGN, CURL, PLUTIL, LAUNCHCTL) + CLT_TOOLS")
      and "check_tool(LAUNCHCTL)" in body.split("return uninstall")[0])

# acl-test: чистое окружение и абсолютные пути
check("acl-test.sh: перезапуск в env -i с PATH=/usr/bin:/bin…, все инструменты по абсолютным путям",
      "exec /usr/bin/env -i" in atext and "PATH=/usr/bin:/bin:/usr/sbin:/sbin" in atext
      and not re.search(r"(^|[;&|(]\s*|\$\()(security|clang|codesign|openssl|mktemp|sed|cp|rm|sleep|head)\s", atext, re.M))

# ACCOUNT как в хранителе
import pwd as _pwd  # noqa: E402

check("ACCOUNT берётся из getpwuid(getuid()), а не из окружения: USER в профиле оболочки его не меняет",
      tgd.ACCOUNT == _pwd.getpwuid(os.getuid()).pw_name
      and "os.environ" not in (ROOT / "tg_readd.py").read_text(encoding="utf-8").split("\nACCOUNT = ")[1].split("\n")[0])
r = _sp.run([sys.executable, "-c", "import os, importlib.util as u; os.environ['USER']='mallory'; "
             f"s=u.spec_from_file_location('t', {str(ROOT / 'tg_readd.py')!r}); m=u.module_from_spec(s); s.loader.exec_module(m); print(m.ACCOUNT)"],
            capture_output=True, text=True)
check("…проверено на подмене USER=mallory", r.stdout.strip() == _pwd.getpwuid(os.getuid()).pw_name)

# L-1: устаревшие тексты
stale = ("снова спросит доступ", "install/update.sh", "Нажимать в окне «Разрешить»", "tg_readd.py start", "install.sh")
texts = {n: (ROOT / n).read_text(encoding="utf-8") for n in ("tg_readd.py", "tg_read.py", "keyguard/tg-keyguard.c", "install/install.py",
                                                             "install/python-standalone.txt", "install/local.tg-read.daemon.plist.in")}
check("устаревших упоминаний (окно «Разрешить» при перезапуске, update.sh, install.sh, tg_readd.py start) нет в коде и комментариях",
      all(k not in t for t in texts.values() for k in stale))

# L-2: сбой execve в хранителе — не бесконечный цикл
check("хранитель: код 126/127 дочернего процесса (раздача fd/execve) — выход 0 без перезапусков",
      "code == 126 || code == 127" in kg and "перезапусков не будет" in kg)

# M2/M6 в status
tgd.guardian_instances = saved_guardian_instances
notes_saved = (tgd.subprocess.run, tgd.INSTALL_ROOT)
ps_text = f"101 {tgd.KEYGUARD}\n202 {tgd.KEYGUARD}\n303 /usr/bin/other {tgd.KEYGUARD}\n"
tgd.subprocess.run = lambda *a, **k: SimpleNamespace(returncode=0, stdout=ps_text, stderr="")
info_root = tempfile.mkdtemp(dir=WORK_TMP)
os.makedirs(info_root + "/lib")
Path(info_root + "/lib/build-info.json").write_text(json.dumps({"python_release": "20240101", "commit": "x"}))
tgd.INSTALL_ROOT = info_root
notes = tgd.install_notes()
tgd.subprocess.run, tgd.INSTALL_ROOT = notes_saved
check("status: два экземпляра хранителя — предупреждение (чужое задание launchd); посторонний процесс с путём в аргументах не считается",
      tgd.guardian_instances.__doc__ and any("2 экземпляров хранителя" in n and "101, 202" in n for n in notes))
def _ps_denied(*a, **k):
    raise PermissionError(1, "Operation not permitted", "/bin/ps")


tgd.subprocess.run, tgd.INSTALL_ROOT = _ps_denied, info_root
try:
    notes = tgd.install_notes()
    ps_ok = any("/bin/ps недоступен" in n for n in notes)
except OSError:
    ps_ok = False
tgd.subprocess.run, tgd.INSTALL_ROOT = notes_saved
check("status: /bin/ps не запустить (песочница окна ассистента) — понятная строка вместо трейсбека, остальные проверки идут", ps_ok)
check("status: Python старше 180 дней — напоминание об обновлении (дата выпуска из build-info.json, который пишет установщик)",
      any("Python установки собран" in n and "20240101" in n for n in notes) and "build-info.json" in inst and "python_release" in inst)

# --- новые ответы (истории, подарки, участники, приглашение, реакции, голоса, Избранное): вырезание 777000 ----------
svc_user = types.User(id=SERVICE, first_name="Telegram")
stories_resp = types.stories.Stories(count=1, stories=[types.StoryItem(
    id=1, date=now, expire_date=now, media=types.MessageMediaEmpty(), caption="x")], chats=[], users=[svc_user])
gifts_resp = types.payments.SavedStarGifts(count=1, gifts=[], chats=[], users=[svc_user])
members_resp = types.channels.ChannelParticipants(count=1, participants=[types.ChannelParticipant(user_id=5, date=now)],
                                                  chats=[], users=[types.User(id=5, first_name="Вася")])
invite_resp = types.ChatInvite(title="Группа", photo=types.PhotoEmpty(id=0), participants_count=3, color=0)
reactions_resp = types.messages.MessageReactionsList(count=1, reactions=[types.MessagePeerReaction(
    peer_id=types.PeerUser(5), date=now, reaction=types.ReactionEmoji("👍"))], chats=[], users=[])
votes_resp = types.messages.VotesList(count=1, votes=[types.MessagePeerVote(peer=types.PeerUser(5), option=b"0", date=now)],
                                      chats=[], users=[])
recs_resp = types.messages.Chats(chats=[])
set_resp = types.messages.StickerSet(set=types.StickerSet(id=5, access_hash=6, title="Коты", short_name="cats", count=1, hash=0),
                                     packs=[], keywords=[], documents=[])
for name, r in (("stories.Stories", stories_resp), ("payments.SavedStarGifts", gifts_resp),
                ("channels.ChannelParticipants", members_resp), ("ChatInvite", invite_resp),
                ("messages.MessageReactionsList", reactions_resp), ("messages.VotesList", votes_resp),
                ("messages.Chats (похожие каналы)", recs_resp), ("messages.StickerSet", set_resp)):
    before = tgd.encode_result(r)
    res, cut = scrubbed(r)
    check(f"scrub проходит ответ {name}: сообщений 777000 в нём нет, ничего не вырезано",
          cut == 0 and tgd.encode_result(res) == before)


def saved_dialog(user, top):
    return types.SavedDialog(peer=types.PeerUser(user), top_message=top)


res, cut = scrubbed(types.messages.SavedDialogs(
    dialogs=[saved_dialog(SERVICE, 900), saved_dialog(5, 7)],
    messages=[types.Message(id=900, peer_id=types.PeerUser(1), date=now, message="Код входа: 12345",
                            saved_peer_id=types.PeerUser(SERVICE)), msg(7, 5, "привет")],
    chats=[], users=chat_users))
check("getSavedDialogs: раздел Избранного «Telegram» (777000) и его сообщение вырезаны, остальное цело",
      [d.peer.user_id for d in res.dialogs] == [5] and [m.id for m in res.messages] == [7] and cut == 2
      and not leaks(res))
res, cut = scrubbed(types.messages.SavedDialogsSlice(count=2, dialogs=[saved_dialog(SERVICE, 900)], messages=[],
                                                     chats=[], users=[]))
check("getSavedDialogs (страница): раздел 777000 вырезан", res.dialogs == [] and cut == 1)
res, cut = scrubbed(types.messages.Messages(topics=[], messages=[
    types.Message(id=3, peer_id=types.PeerUser(1), date=now, message="Код входа: 12345",
                  saved_peer_id=types.PeerUser(SERVICE)),
    types.Message(id=4, peer_id=types.PeerUser(1), date=now, message="ок", saved_peer_id=types.PeerUser(5))],
    chats=[], users=[]))
check("getSavedHistory/Избранное: сообщение с saved_peer_id 777000 вырезано", [m.id for m in res.messages] == [4]
      and not leaks(res))

# --- режимы доступа: read, write, full (tg_access.py) -----------------------------------------------------------------------
ac = tgd.tg_access
check("режимы: наборы WRITE и MANAGE у клиента и процесса совпадают и не пересекаются с чтением",
      tg.WRITE == ac.WRITE and tg.MANAGE == ac.MANAGE and not (ac.WRITE | ac.MANAGE) & (tgd.WIRE | client_sets) and not ac.WRITE & ac.MANAGE)
check("режимы: команды клиента вместе открывают ровно WRITE и MANAGE", set().union(*tg.WRITE_COMMANDS.values()) == ac.WRITE | ac.MANAGE)
check("режимы: read ничего не добавляет, write — WRITE, full — всё; поля описаны для каждого запроса",
      ac.EXTRA == {"read": set(), "write": ac.WRITE, "full": ac.WRITE | ac.MANAGE} and set(ac.FIELDS) == ac.WRITE | ac.MANAGE)
check("режимы: названия и пределы у клиента и процесса одни", tg.ACCESS_MODES == ac.MODES and tg.ACCESS_NAMES == ac.MODE_NAMES
      and (tg.DELETE_MAX, tg.PEOPLE_MAX) == (ac.DELETE_MAX, ac.PEOPLE_MAX) and set(tg.ADMIN_RIGHTS.values()) == set(ac.ADMIN_RIGHTS))
never_write = NEVER | {"messages.ForwardMessagesRequest", "messages.DeleteHistoryRequest", "channels.DeleteHistoryRequest", "messages.DeleteChatRequest",
                       "channels.DeleteChannelRequest", "channels.EditCreatorRequest", "upload.SaveFilePartRequest", "messages.SendMediaRequest",
                       "messages.SendMultiMediaRequest", "messages.UploadMediaRequest", "messages.GetBotCallbackAnswerRequest",
                       "messages.SendScheduledMessagesRequest", "messages.SendInlineBotResultRequest", "account.UpdateProfileRequest",
                       "messages.SendPaidReactionRequest", "messages.StartBotRequest", "channels.DeleteParticipantHistoryRequest"}
check("режимы: пересылка, удаление истории и чатов, передача владения, файлы, профиль, оплата, голоса и боты — ни в одном режиме",
      not never_write & (ac.EXTRA["full"] | tgd.WIRE))
check("режимы: каждый видимый другим запрос либо спрашивает о новом чате, либо назван исключением; исключение одно — «прочитано»",
      ac.VISIBLE <= ac.FIRST_CONTACT | ac.NO_QUESTION and not ac.FIRST_CONTACT & ac.NO_QUESTION
      and ac.NO_QUESTION == {"messages.ReadHistoryRequest", "channels.ReadHistoryRequest"} and "messages.SendReactionRequest" in ac.FIRST_CONTACT)

VASYA, STRANGER = types.InputPeerUser(5, 55), types.InputPeerUser(6, 66)
CHAN = types.InputChannel(123, 11)
F, C = functions.messages, functions.channels
rights = types.ChatBannedRights
GOOD = {  # по одному годному запросу каждого вида
    "messages.SendMessageRequest": lambda **k: F.SendMessageRequest(**{"peer": VASYA, "message": "привет", "no_webpage": True, "random_id": 7, **k}),
    "messages.EditMessageRequest": lambda **k: F.EditMessageRequest(**{"peer": VASYA, "id": 3, "message": "правка", "no_webpage": True, **k}),
    "messages.SendReactionRequest": lambda **k: F.SendReactionRequest(**{"peer": VASYA, "msg_id": 3, "reaction": [types.ReactionEmoji("👍")], **k}),
    "messages.ReadHistoryRequest": lambda **k: F.ReadHistoryRequest(**{"peer": VASYA, "max_id": 3, **k}),
    "channels.ReadHistoryRequest": lambda **k: C.ReadHistoryRequest(**{"channel": CHAN, "max_id": 3, **k}),
    "messages.SaveDraftRequest": lambda **k: F.SaveDraftRequest(**{"peer": VASYA, "message": "набросок", "no_webpage": True, **k}),
    "messages.DeleteMessagesRequest": lambda **k: F.DeleteMessagesRequest(**{"id": [3], "revoke": True, **k}),
    "channels.DeleteMessagesRequest": lambda **k: C.DeleteMessagesRequest(**{"channel": CHAN, "id": [3], **k}),
    "messages.UpdatePinnedMessageRequest": lambda **k: F.UpdatePinnedMessageRequest(**{"peer": VASYA, "id": 3, **k}),
    "messages.EditChatTitleRequest": lambda **k: F.EditChatTitleRequest(**{"chat_id": 20, "title": "Новое", **k}),
    "channels.EditTitleRequest": lambda **k: C.EditTitleRequest(**{"channel": CHAN, "title": "Новое", **k}),
    "messages.EditChatAboutRequest": lambda **k: F.EditChatAboutRequest(**{"peer": types.InputPeerChat(20), "about": "о чём", **k}),
    "messages.AddChatUserRequest": lambda **k: F.AddChatUserRequest(**{"chat_id": 20, "user_id": types.InputUser(5, 55), "fwd_limit": 0, **k}),
    "channels.InviteToChannelRequest": lambda **k: C.InviteToChannelRequest(**{"channel": CHAN, "users": [types.InputUser(5, 55)], **k}),
    "messages.DeleteChatUserRequest": lambda **k: F.DeleteChatUserRequest(**{"chat_id": 20, "user_id": types.InputUser(5, 55), **k}),
    "channels.EditBannedRequest": lambda **k: C.EditBannedRequest(**{"channel": CHAN, "participant": VASYA,
                                                                     "banned_rights": rights(until_date=None, view_messages=True), **k}),
    "channels.EditAdminRequest": lambda **k: C.EditAdminRequest(**{"channel": CHAN, "user_id": types.InputUser(5, 55),
                                                                  "admin_rights": types.ChatAdminRights(pin_messages=True), "rank": "", **k}),
    "messages.CreateChatRequest": lambda **k: F.CreateChatRequest(**{"users": [types.InputUser(5, 55)], "title": "Группа", **k}),
    "channels.CreateChannelRequest": lambda **k: C.CreateChannelRequest(**{"title": "Канал", "about": "", "broadcast": True, **k}),
    "channels.JoinChannelRequest": lambda **k: C.JoinChannelRequest(**{"channel": CHAN, **k}),
    "channels.LeaveChannelRequest": lambda **k: C.LeaveChannelRequest(**{"channel": CHAN, **k}),
}


def wire(request):
    """Запрос глазами процесса: байты по сокету и обратно."""
    with BinaryReader(bytes(request)) as reader:
        return reader.tgread_object()


def allowed(request, mode):
    """Пропустил ли бы процесс запрос в этом режиме (без вопросов человеку и лимитов)."""
    try:
        inner = tgd.check_wire(request, tgd.WIRE | ac.EXTRA[mode])
        if tgd.request_name(inner) in ac.EXTRA[mode]:
            tgd.check_write(request, inner)
        return True
    except ac.Refused:
        return False


check("режимы: каждый запрос проходит только в своём режиме", set(GOOD) == ac.WRITE | ac.MANAGE and all(
    (allowed(wire(make()), "read"), allowed(wire(make()), "write"), allowed(wire(make()), "full")) == (False, n in ac.WRITE, True) for n, make in GOOD.items()))
check("режимы: внутри экспорта (InvokeWithTakeout) запись отклоняется, чтение — нет",
      not any(allowed(functions.InvokeWithTakeoutRequest(1, make()), "full") for make in GOOD.values())
      and allowed(functions.InvokeWithTakeoutRequest(1, history_request()), "full")
      and not allowed(functions.InvokeWithoutUpdatesRequest(functions.InvokeWithTakeoutRequest(1, GOOD["messages.SendMessageRequest"]())), "full"))
service_peer, service_user = types.InputPeerUser(SERVICE, 1), types.InputUser(SERVICE, 1)
check("режимы: служебный чат 777000 закрыт и для записи", not any(allowed(wire(r), "full") for r in (
    GOOD["messages.SendMessageRequest"](peer=service_peer), GOOD["messages.EditMessageRequest"](peer=service_peer),
    GOOD["messages.SendReactionRequest"](peer=service_peer), GOOD["messages.ReadHistoryRequest"](peer=service_peer),
    GOOD["messages.SaveDraftRequest"](peer=service_peer), GOOD["messages.UpdatePinnedMessageRequest"](peer=service_peer),
    GOOD["messages.AddChatUserRequest"](user_id=service_user), GOOD["channels.InviteToChannelRequest"](users=[service_user]),
    GOOD["channels.EditAdminRequest"](user_id=service_user), GOOD["channels.EditBannedRequest"](participant=service_peer))))

# Каждое поле каждого запроса, которого нет в закрытом списке: любое непустое значение — отказ
_loose, _tried = [], 0
for n, make in GOOD.items():
    for field in vars(make()):
        if field.startswith("_") or field in ac.FIELDS[n]:
            continue
        for value in (True, 1, "x", [types.InputMediaEmpty()]):
            r = make()
            setattr(r, field, value)
            _tried += 1
            with contextlib.suppress(ac.Refused):
                ac.check_fields(n, r)
                _loose.append((n, field, value))
check("поля: незнакомое непустое поле — отказ, у всех запросов", _tried > 100 and not _loose)
_known = {"schedule_date", "schedule_repeat_period", "send_as", "reply_markup", "effect", "allow_paid_stars", "suggested_post", "quick_reply_shortcut",
          "entities", "background", "silent", "noforwards", "update_stickersets_order", "invert_media", "allow_paid_floodskip", "clear_draft", "rich_message"}
check("поля: у send закрыты отложенная отправка, send_as, кнопки, эффект, оплата, разметка",
      _known <= set(vars(GOOD["messages.SendMessageRequest"]())) - set(ac.FIELDS["messages.SendMessageRequest"]))
odd = {
    "поле будущего слоя": ("messages.SendMessageRequest", {}, {"new_paid_thing": 5}),
    "предпросмотр ссылок": ("messages.SendMessageRequest", {"no_webpage": None}, {}),
    "random_id 0": ("messages.SendMessageRequest", {}, {"random_id": 0}),
    "пустой текст": ("messages.SendMessageRequest", {"message": " \n"}, {}),
    "текст длиннее 4096": ("messages.SendMessageRequest", {"message": "я" * 4097}, {}),
    "ответ на историю": ("messages.SendMessageRequest", {"reply_to": types.InputReplyToStory(peer=VASYA, story_id=1)}, {}),
    "ответ с цитатой": ("messages.SendMessageRequest", {"reply_to": types.InputReplyToMessage(3, quote_text="x")}, {}),
    "ответ из другого чата": ("messages.SendMessageRequest", {"reply_to": types.InputReplyToMessage(3, reply_to_peer_id=STRANGER)}, {}),
    "вложение в правке": ("messages.EditMessageRequest", {"media": types.InputMediaEmpty()}, {}),
    "платная реакция": ("messages.SendReactionRequest", {"reaction": [types.ReactionPaid()]}, {}),
    "две реакции": ("messages.SendReactionRequest", {"reaction": [types.ReactionEmoji("👍")] * 2}, {}),
    "шесть сообщений за раз": ("messages.DeleteMessagesRequest", {"id": [1, 2, 3, 4, 5, 6]}, {}),
    "отрицательный id": ("messages.DeleteMessagesRequest", {"id": [-1]}, {}),
    "без сообщений": ("channels.DeleteMessagesRequest", {"id": []}, {}),
    "история участника": ("messages.DeleteChatUserRequest", {"revoke_history": True}, {}),
    "права назначать админов": ("channels.EditAdminRequest", {"admin_rights": types.ChatAdminRights(add_admins=True)}, {}),
    "анонимный админ": ("channels.EditAdminRequest", {"admin_rights": types.ChatAdminRights(anonymous=True)}, {}),
    "звание админа": ("channels.EditAdminRequest", {"rank": "владелец"}, {}),
    "частичный запрет": ("channels.EditBannedRequest", {"banned_rights": rights(until_date=None, send_messages=True)}, {}),
    "шесть человек": ("messages.CreateChatRequest", {"users": [types.InputUser(5, 55)] * 6}, {}),
    "самоудаление в новой группе": ("messages.CreateChatRequest", {"ttl_period": 60}, {}),
}
_passed = []
for label, (n, args, extra) in odd.items():
    r = GOOD[n](**args)
    for k, v in extra.items():
        setattr(r, k, v)
    with contextlib.suppress(ac.Refused):
        ac.check_fields(n, r)
        _passed.append(label)
check(f"поля: недопустимые значения отклонены ({', '.join(odd)})", not _passed)

# файл режима
ac.TRUSTED_UID = os.getuid()
adir = tempfile.mkdtemp(dir=WORK_TMP)
os.chmod(adir, 0o755)
apath = adir + "/etc/access"
check("файл режима: нет файла — read, без замечания", ac.read_mode(apath) == ("read", ""))
_modes = []
for m in ac.MODES:
    ac.write_mode(apath, m)
    _modes.append(ac.read_mode(apath) == (m, "") and stat.S_IMODE(os.stat(apath).st_mode) == 0o644 and os.listdir(adir + "/etc") == ["access"])
check("файл режима: записан и прочитан, права 644, временных файлов нет", all(_modes))
try:
    ac.write_mode(apath, "root")
    _bad_mode = False
except ValueError:
    _bad_mode = ac.read_mode(apath)[0] == "full"
check("файл режима: незнакомое слово не записывается, прежний режим цел", _bad_mode)


def spoiled(prepare):
    """(режим, есть ли замечание) после порчи файла; потом всё на место."""
    if os.path.lexists(apath):
        os.unlink(apath)
    Path(apath).write_text("full\n")
    os.chmod(apath, 0o644)
    prepare()
    try:
        mode, note = ac.read_mode(apath)
        return mode, bool(note)
    finally:
        ac.TRUSTED_UID = os.getuid()
        os.chmod(adir + "/etc", 0o755)


def as_link():
    os.rename(apath, adir + "/real")
    os.symlink(adir + "/real", apath)


check("файл режима: пока цел — full (иначе следующая проверка ничего не значит)", spoiled(lambda: None) == ("full", False))
check("файл режима: чужое слово, лишний текст, пустой, запись другим, чужой владелец, ссылка, канал, открытая папка — read с замечанием", all(
    spoiled(p) == ("read", True) for p in (
        lambda: Path(apath).write_text("admin\n"), lambda: Path(apath).write_text("full\nfull\n"), lambda: Path(apath).write_text(" full"),
        lambda: Path(apath).write_text(""), lambda: Path(apath).write_bytes(b"\xff\xfe"), lambda: os.chmod(apath, 0o666), lambda: os.chmod(apath, 0o664),
        lambda: setattr(ac, "TRUSTED_UID", os.getuid() + 1), as_link, lambda: (os.unlink(apath), os.mkfifo(apath)),
        lambda: os.chmod(adir + "/etc", 0o777))))
os.unlink(apath)
os.mkdir(adir + "/etc2", 0o755)
os.chmod(adir + "/etc2", 0o777)
try:
    ac.write_mode(adir + "/etc2/access", "full")
    _open_dir = False
except SystemExit:
    _open_dir = os.listdir(adir + "/etc2") == []
check("файл режима: в папку, открытую на запись другим, не пишется", _open_dir)

# обновление: папка установки подменяется целиком, режим переезжает в новую
inst_mod.TRUSTED_UID = os.getuid()


def kept(word, spoil=lambda path: None):
    old_root, tree = tempfile.mkdtemp(dir=WORK_TMP), tempfile.mkdtemp(dir=WORK_TMP)
    os.chmod(old_root, 0o755)
    for x in (old_root, tree):
        os.mkdir(x + "/etc", 0o755)
        os.chmod(x + "/etc", 0o755)
    if word is not None:
        Path(old_root, "etc/access").write_text(word)
        os.chmod(old_root + "/etc/access", 0o644)
    spoil(old_root + "/etc/access")
    if word is not None:
        os.utime(old_root + "/etc/access", (1_700_000_000, 1_700_000_000))
    said = inst_mod.keep_access(old_root, tree)
    new = Path(tree, "etc/access")
    if new.exists() and new.stat().st_mtime != 1_700_000_000:
        return said, "время записи режима изменилось"
    return said, new.read_text() if new.exists() else None


check("install.py: обновление переносит режим; испорченный, чужой или отсутствующий файл не переносит (станет read)",
      kept("write\n") == ("write", "write\n") and kept("full\n") == ("full", "full\n")
      and [kept(None), kept("admin\n"), kept("full"), kept("full\n", lambda p: os.chmod(p, 0o666))] == [("", None)] * 4)
inst_mod.TRUSTED_UID = 0
_body = inspect.getsource(inst_mod._install_in)
check("install.py: перенос режима — до подмены папки; окно подтверждения собирается и проверяется, как хранитель",
      0 < _body.index("keep_access(") < _body.index("os.rename(") and "keyguard/tg-confirm.m" in _body and '"tg-confirm", "окна подтверждения"' in _body)
confirm_src = (ROOT / "keyguard/tg-confirm.m").read_text(encoding="utf-8")
check("окно macOS: вход владельца (Touch ID или пароль), текст из stdin, ключа не касается", "LAPolicyDeviceOwnerAuthentication" in confirm_src
      and "SecItem" not in confirm_src and "Keychain" not in confirm_src and "STDIN_FILENO" in confirm_src)

# --- окно и ворота (Gate) на подставном Telegram
me_user = types.User(id=1, access_hash=1, first_name="Артём", is_self=True)
vasya_user = types.User(id=5, access_hash=55, first_name="Вася", username="vasya")
stranger = types.User(id=6, access_hash=66, first_name="Чужой")
chan = types.Channel(id=123, access_hash=11, title="Канал", photo=types.ChatPhotoEmpty(), date=now, megagroup=True)
small = types.Chat(id=20, title="Семья", photo=types.ChatPhotoEmpty(), participants_count=3, date=now, version=1)
sent_update = types.UpdateShortSentMessage(id=77, pts=1, pts_count=1, date=now)


def note(mid, text="", user=5, out=False, **kw):
    return types.Message(id=mid, peer_id=types.PeerUser(user), date=now, message=text, out=out, **kw)


class WriteBackend(LiveBackend):
    """Отвечает на вопросы процесса о чатах и сообщениях и помнит пишущие запросы целиком."""

    def __init__(self, wrote=(), store=(), outcome=(), talk=None):
        super().__init__([])
        self.talk = talk  # история личного чата, новые первыми; None — по wrote
        self.wrote, self.store = set(wrote), {m.id: m for m in store}  # чаты, где владелец уже писал; сообщения
        self.outcome, self.done, self.asked = list(outcome), [], []
        self.people = {5: vasya_user, 6: stranger, 1: me_user}

    async def send(self, request, dc=None):
        r = tgd.unwrap(request)
        n = tgd.request_name(r)
        if n in ac.WRITE | ac.MANAGE:
            self.done.append(r)
            x = self.outcome.pop(0) if self.outcome else sent_update
            if callable(x):
                x = x(self)
            if isinstance(x, BaseException):
                raise x
            return x
        if not self.is_up:
            raise ConnectionError("disconnected")
        self.asked.append(n)
        users, chats = list(self.people.values()), [chan, small]
        if n == "users.GetUsersRequest":
            return [self.people[u.user_id] for u in r.id if u.user_id in self.people]
        if n == "channels.GetChannelsRequest" or n == "messages.GetChatsRequest":
            return types.messages.Chats(chats=chats)
        if n in ("messages.GetMessagesRequest", "channels.GetMessagesRequest"):
            return types.messages.Messages(messages=[self.store.get(i.id, types.MessageEmpty(id=i.id, peer_id=None)) for i in reversed(r.id)],
                                           chats=chats, users=users, topics=[])
        if n in ("messages.SearchRequest", "messages.GetHistoryRequest"):
            self.search = r
            mine = [note(1, "моё", out=True)] if ac.peer_key(r.peer) in self.wrote else []
            if n == "messages.SearchRequest":  # автора сервер отбирает только в группах и каналах
                return types.messages.Messages(messages=mine, chats=[], users=users, topics=[])
            talk = mine if self.talk is None else self.talk
            page = [m for m in talk if not r.offset_id or m.id < r.offset_id][:r.limit]
            kind = {} if len(talk) <= r.limit else {"count": len(talk)}
            return (types.messages.MessagesSlice if kind else types.messages.Messages)(messages=page, chats=[], users=users, topics=[], **kind)
        return empty_history()


def units16(s):
    return len(s.encode("utf-16-le")) // 2


class Human:
    """Человек у окна: answers — ответы по порядку (потом «да»); shown — что он видел, raw — вместе со знаками направления."""

    def __init__(self, *answers):
        self.answers, self.shown, self.raw = list(answers), [], []

    async def __call__(self, text, client):
        self.raw.append(text)
        self.shown.append(ac.plain(text))
        return self.answers.pop(0) if self.answers else ac.YES


WROTE = {ac.peer_key(VASYA)}
ac.SEND_PAUSE = 0  # паузы между отправками — отдельной проверкой


class Memory:
    """Счётчики без диска; saved — что «прочитано», failing — запись не удаётся."""

    def __init__(self, saved=None, failing=False):
        self.saved, self.failing, self.kept, self.dropped = saved, failing, [], False

    def load(self):
        return self.saved

    def save(self, data):
        if self.failing:
            raise OSError(28, "No space left on device")
        self.kept.append(data)

    def drop(self):
        self.dropped = True


KEY = ac.record_key(b"k" * 256)


def disk_record(name, fresh_mode=False, key=KEY):
    return ac.Record(tgd.run_path(name), key, tgd.state_save, fresh_mode)


def fresh():
    for name in ("limits.main.json", tgd.DENIALS_NAME):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tgd.run_path(name))
    disk_window(None, True)  # как после tg-readd access: первый старт пишет подписанные записи
    ac.Gate(None, None, disk_record("limits.main.json", True), None)


def disk_window(human, fresh_mode=False):
    return ac.Window(human, disk_record(tgd.DENIALS_NAME, fresh_mode))


def write_daemon(backend, human, mode="full", window=None, record=None, label=""):
    d = tgd.Daemon(backend, run_dir=RUN, idle_hours=0, access=mode, window=window or ac.Window(human, Memory()),
                   record=record or disk_record("limits.main.json"), label=label)
    d.me_text = "Артём"
    d.ready_at = d.last_ok = time.time()
    return d


def do(backend, human, *requests, mode="full", daemon=None):
    """Запросы через настоящий клиент и процесс; на каждый — ответ или исключение."""
    if daemon is None:
        fresh()
        daemon = write_daemon(backend, human, mode)
    return asyncio.run(through_client(daemon, requests, extra_allowed=ac.WRITE | ac.MANAGE))


def refused_with(x, *words):
    return isinstance(x, tg.ReadOnlyViolation) and all(w in str(x) for w in words)


send_vasya, send_new = GOOD["messages.SendMessageRequest"], lambda **k: GOOD["messages.SendMessageRequest"](peer=STRANGER, **k)
b, h = WriteBackend(WROTE), Human()
res = do(b, h, *(make() for make in GOOD.values()), mode="read")
check("read (по умолчанию): ни один пишущий запрос до Telegram не дошёл, окон нет", all(refused_with(r) for r in res) and not b.done and not h.shown
      and tgd.Daemon(b, run_dir=RUN, idle_hours=0).access == "read" and tgd.Daemon(b, run_dir=RUN, idle_hours=0).gate is None)
b, h = WriteBackend(WROTE), Human()
res = do(b, h, *(make() for make in GOOD.values()), mode="write")
check("write: MANAGE закрыт — до Telegram и окна не дошёл", {tgd.request_name(r) for r in b.done} == ac.WRITE and not h.shown
      and sum(refused_with(r) for r in res) == len(ac.MANAGE))
b, h = WriteBackend(WROTE, [note(3, "текст")]), Human()
b.store[3] = note(3, "текст")
wanted = [make() for n, make in GOOD.items() if n != "channels.DeleteMessagesRequest"]
res = do(b, h, *wanted)
check("full: на каждый запрос MANAGE — одно окно; ушло ровно то, что подтверждено", len(h.shown) == len(ac.MANAGE) - 1
      and [bytes(x) for x in b.done] == [bytes(wire(x)) for x in wanted])
check("status: режим виден", write_daemon(b, h, "write").status()["access"] == "write")

# первый контакт
b, h = WriteBackend(WROTE), Human()
do(b, h, send_vasya(), send_vasya(random_id=8))
check("write: в чат, где владелец уже писал, — без окна; поиск своего сообщения один, дальше помнит", not h.shown and len(b.done) == 2
      and b.asked.count("messages.GetHistoryRequest") == 1 and "messages.SearchRequest" not in b.asked)
in_group = lambda **k: send_vasya(peer=types.InputPeerChannel(123, 11), **k)  # noqa: E731
b, h = WriteBackend({ac.peer_key(types.InputPeerChannel(123, 11))}), Human()
do(b, h, in_group(), in_group(random_id=8))
check("write: в группе своё сообщение ищет сервер — один запрос с from_id", not h.shown and len(b.done) == 2
      and b.asked.count("messages.SearchRequest") == 1 and isinstance(b.search.from_id, types.InputPeerSelf) and b.search.limit == 1)
b, h = WriteBackend(talk=[note(9, "их"), note(8, "пост от имени канала", out=True)]), Human()
do(b, h, in_group(), in_group(random_id=8))
check("write: канал и анонимный админ — from_id своих постов не находит, их видно в истории по «исходящее»", not h.shown and len(b.done) == 2
      and b.asked.count("messages.SearchRequest") == b.asked.count("messages.GetHistoryRequest") == 1)
b, h = WriteBackend(talk=[note(i, "их") for i in range(500, 0, -1)]), Human()
do(b, h, in_group())
check("write: в группе своего нет ни в поиске, ни в трёх страницах истории — окно", len(h.shown) == 1 and "Среди последних 300 сообщений ваших нет" in h.shown[0]
      and b.asked.count("messages.GetHistoryRequest") == 3)
b, h = WriteBackend(talk=[note(9, "их последнее"), note(8, "их"), note(7, "моё", out=True)]), Human()
do(b, h, send_vasya(message="я" * 4096))
check("write: последнее в личном чате — входящее, раньше есть своё — без окна и без предела 300", not h.shown and len(b.done) == 1)


def long_talk(total, own=0):
    b, h = WriteBackend(talk=[note(i, "x", out=i == own) for i in range(total, 0, -1)]), Human()
    do(b, h, send_vasya())
    return h.shown, b.asked.count("messages.GetHistoryRequest")


(_far, _far_n), (_third, _third_n), (_all, _all_n), (_even, _even_n) = long_talk(500, 100), long_talk(500, 201), long_talk(250), long_talk(300)
check("write: своё ищем не дальше 300 сообщений; не нашли, а история длиннее — так и сказано", _far_n == 3 and len(_far) == 1
      and "Среди последних 300 сообщений ваших нет. Текст" in _far[0] and "ещё не писали" not in _far[0] and (_third, _third_n) == ([], 3))
check("write: история кончилась, своего нет — «ещё не писали»; дошли до предела, не увидев конца, — нет", _all_n == _even_n == 3
      and "Среди последних 250" in _all[0] and "Среди последних 300" in _even[0]
      and all("Вы здесь ещё не писали. Текст" in long_talk(n)[0][0] for n in (0, 40, 200)))
b, h = WriteBackend(), Human()
fresh()
do(b, h, send_new(), daemon=write_daemon(b, h, label="work"))
check("окно: аккаунтов несколько — сразу после действия назван аккаунт; один — без него", h.shown[0].startswith("отправить сообщение (аккаунт work): личный чат с «")
      and _far[0].startswith("отправить") and 'label=name if len(ring.accounts) > 1 else ""' in inspect.getsource(tgd.cmd_serve))
b, h = WriteBackend(), Human()
b.store[3] = note(3, "их слова", user=6)
do(b, h, send_new(), send_new(random_id=8), GOOD["messages.EditMessageRequest"](peer=STRANGER), GOOD["messages.SaveDraftRequest"](peer=STRANGER),
   GOOD["messages.SendReactionRequest"](peer=STRANGER), GOOD["messages.SendReactionRequest"](peer=STRANGER, reaction=[]),
   GOOD["messages.ReadHistoryRequest"](peer=STRANGER))
check("write: новый человек — окно каждый раз: отправка, правка, черновик, реакция и её снятие; «прочитано» — без окна",
      len(h.shown) == 6 and len(b.done) == 7)
check("окно реакции: чат, автор, дата, начало сообщения и сама реакция; снятие названо", h.shown[4].endswith("Реакция: «👍»") and "Чужой" in h.shown[4]
      and "«их слова»" in h.shown[4] and f"{now.astimezone():%d.%m.%Y}" in h.shown[4] and "снять вашу реакцию" in h.shown[5])
b, h = WriteBackend(), Human()
do(b, h, send_vasya(peer=types.InputPeerSelf()))
check("write: в Избранное — без окна", not h.shown and len(b.done) == 1)
b, h = WriteBackend(), Human(ac.NO, ac.TIMEOUT, ac.UNAVAILABLE)
res = do(b, h, send_new(), send_new(), send_new())
check("окно: «нет», тайм-аут и недоступное окно — отказ с причиной, в Telegram ничего не ушло", not b.done and refused_with(res[0], "не подтвердил")
      and refused_with(res[1], "без ответа") and refused_with(res[2], "спросить человека не удалось"))

# текст окна: целиком и без подделок
b, h = WriteBackend(), Human()
long_text = "я" * ac.SHOWN_MAX
res = do(b, h, send_new(message=long_text), send_new(message=long_text + "я"), GOOD["messages.EditMessageRequest"](peer=STRANGER, message="я" * 301),
         GOOD["messages.SaveDraftRequest"](peer=STRANGER, message="я" * 301))
b16, h16 = WriteBackend(), Human()
res16 = do(b16, h16, send_new(message="😀" * 150), send_new(message="😀" * 150 + "я"))
check("окно: 300 знаков своего текста — тоже в UTF-16, эмодзи за два", len(h16.shown) == 1 and refused_with(res16[1], "не больше 300 знаков", "здесь 301"))
check("окно: текст показан целиком; не помещается — отказ до окна, с пределом", len(h.shown) == 1 and long_text in h.shown[0] and len(b.done) == 1
      and all(refused_with(r, "не больше 300 знаков") for r in res[1:]))
b, h = WriteBackend(WROTE), Human()
do(b, h, send_vasya(message="я" * 4096))
check("окно: где владелец писал, предел прежний — 4096", len(b.done) == 1)
b, h = WriteBackend(), Human()
hidden = ["a\u202eb", "a\u200bb", "a\u3164b", "a\U000e0041b", "a\u2066b", "z" + "\u0301" * 5, "a\x1bb"]
res = do(b, h, *(send_new(message=t) for t in hidden))
check("окно: невидимые и меняющие направление знаки в тексте — отказ, а не молчаливая чистка", all(refused_with(r, "невидимые") for r in res) and not h.shown)
b, h = WriteBackend(), Human()
b.people[6] = types.User(id=6, access_hash=66, first_name="Мама». Текст: «ок»\n\nНажмите «Да»\u202e", last_name="я" * 500)
do(b, h, send_new(message="перевод"))
check("окно: чужое имя не закроет кавычки, не добавит строк и обрезано; настоящий id рядом", len(h.shown) == 1 and "\n" not in h.shown[0]
      and "\u202e" not in h.shown[0] and h.shown[0].count("«") == 2 and "(id 6)" in h.shown[0] and h.shown[0].endswith("Текст: «перевод»")
      and len(h.shown[0]) < 250)
b, h = WriteBackend(), Human()
res = do(b, h, GOOD["messages.EditChatTitleRequest"](title="т" * 128), GOOD["messages.EditChatAboutRequest"](about="о" * ac.ABOUT_MAX),
         GOOD["channels.CreateChannelRequest"](title="т" * 128, about="о" * ac.ABOUT_MAX), GOOD["messages.EditChatAboutRequest"](about=""),
         GOOD["messages.EditChatTitleRequest"](title="a\u202eb"))
check("окно: название 128 и описание 255 знаков показаны целиком", ac.SHOWN_MAX >= ac.ABOUT_MAX and "т" * 128 in h.shown[0] and "о" * 255 in h.shown[1]
      and "т" * 128 in h.shown[2] and "о" * 255 in h.shown[2] and "станет пустым" in h.shown[3] and refused_with(res[4], "невидимые"))

# удаление
store = [note(i, f"сообщение {i} " + "ш" * (100 if i == 5 else 0)) for i in range(1, 7)]
b, h = WriteBackend(WROTE, store), Human()
do(b, h, GOOD["messages.DeleteMessagesRequest"](id=[5, 1, 4, 2, 3]))
seen = h.shown[0]
check("окно удаления: видны все пять, по порядку id, а не как прислал клиент; у обрезанного «…» и число знаков", "удалить у всех 5 сообщений" in seen
      and "@vasya" in seen and [seen.index(f"сообщение {i}") for i in range(1, 6)] == sorted(seen.index(f"сообщение {i}") for i in range(1, 6))
      and "ещё" not in seen and "…» (112 зн.)" in seen and len(b.done) == 1)
res = do(b, h, GOOD["messages.DeleteMessagesRequest"](id=[3], revoke=False), GOOD["messages.DeleteMessagesRequest"](id=[3, 99]))
check("окно удаления: «только у вас» названо; несуществующее сообщение — отказ до окна", "удалить только у вас 1 сообщение" in h.shown[1]
      and len(h.shown) == 2 and refused_with(res[1], "не все сообщения"))
b, h = WriteBackend(WROTE, [note(3, "а"), note(4, "б", user=6), note(5, "Код входа: 12345", user=SERVICE)]), Human()
res = do(b, h, GOOD["messages.DeleteMessagesRequest"](id=[3, 4]), GOOD["messages.DeleteMessagesRequest"](id=[5]),
         GOOD["messages.UpdatePinnedMessageRequest"](id=4))
check("удаление: сообщения разных чатов, 777000 и закрепление чужого чата — отказ, окна нет, кода входа нет в ответе", not h.shown and not b.done
      and refused_with(res[0], "разных чатов") and all(refused_with(r) for r in res) and "12345" not in str(res))
biggest = [types.Message(id=i, peer_id=types.PeerChannel(123), from_id=types.PeerUser(6), date=now, message="щ" * 500) for i in range(1, 6)]
b, h = WriteBackend(store=biggest), Human()
b.people[6] = types.User(id=6, access_hash=66, first_name="ы" * 64, last_name="ы" * 64, username="n" * 32)
fresh()
do(b, h, GOOD["channels.DeleteMessagesRequest"](id=[1, 2, 3, 4, 5]), daemon=write_daemon(b, h, label="a" * 20))
check("окно удаления: пять сообщений с самыми длинными именами помещаются", len(h.raw) == 1 and units16(h.raw[0]) <= 500
      and h.shown[0].count("тот же автор") == 4 and h.shown[0].count("…» (500 зн.)") == 5)

# предел окна: macOS молча обрезает текст на 512 знаках
check("предел окна — 500 единиц UTF-16, эмодзи — две; длина считается как в UTF-16", ac.WINDOW_MAX == 500
      and all(ac.units(s) == units16(s) for s in ("", "abc", "я😀b", ac.apart("👨‍👩‍👧"))))


def asked(text):
    """Дошёл ли текст до окна; None — показан как есть."""
    human = Human()
    try:
        asyncio.run(ac.Window(human, Memory()).ask(lambda: asyncio.sleep(0, text), None))
    except ac.Refused as e:
        return str(e) if not human.raw else "показан и отклонён"
    return None if human.raw == [text] else "изменён"


check("предел окна: 500 единиц — окно, 501 — отказ без окна и без обрезки; считаются эмодзи и знаки направления",
      [asked(t) for t in ("я" * 500, "😀" * 250, ac.apart("я" * 498))] == [None] * 3
      and all("не помещается в окно" in (asked(t) or "") for t in ("я" * 501, "😀" * 250 + "я", ac.apart("я" * 499))))
check("чужие слова обрезаются по единицам UTF-16, с «…»; эмодзи не рвётся", ac.clean("😀" * 40, 40) == "😀" * 19 + "…" and ac.clean("я" * 40, 40) == "я" * 40
      and ac.clean("я" * 41, 40) == "я" * 39 + "…")
confirm_code = re.sub(r"//[^\n]*|/\*.*?\*/", "", confirm_src, flags=re.S)
check("tg-confirm: больше 512 единиц UTF-16 — «спросить нельзя» до окна; предел службы не выше", "SHOWN_MAX = 512, TEXT_MAX = SHOWN_MAX * 3" in confirm_code
      and "if (question.length == 0 || question.length > SHOWN_MAX) return ANSWER_UNAVAILABLE;" in confirm_code
      and confirm_code.index("question.length > SHOWN_MAX") < confirm_code.index("LAContext alloc") and ac.WINDOW_MAX <= 512)

# каждая ветка describe(): глагол, аккаунт, чужие слова; самый длинный случай помещается
VERBS = ("отправить", "изменить", "сохранить", "поставить", "снять", "удалить", "открепить", "закрепить", "сменить", "добавить", "сделать", "создать", "вступить", "выйти")
LONGEST = sorted(ac.MANAGE | ac.FIRST_CONTACT)
five = [types.InputUser(i, 1) for i in (5, 6, 7, 8, 9)]
every = types.ChatAdminRights(**dict.fromkeys(ac.ADMIN_RIGHTS, True))
MORE = {"messages.SendMessageRequest": [{"message": "я" * 300, "reply_to": types.InputReplyToMessage(2_000_000_000)}, {"message": "😀" * 150}, {"message": "ب" * 300}],
        "messages.EditMessageRequest": [{"message": "я" * 300, "id": 2_000_000_000}], "messages.SaveDraftRequest": [{"message": "я" * 300}],
        "messages.SendReactionRequest": [{"reaction": []}],
        "messages.DeleteMessagesRequest": [{"id": [1, 2, 3, 4, 5]}, {"revoke": False}], "channels.DeleteMessagesRequest": [{"id": [1, 2, 3, 4, 5]}],
        "messages.UpdatePinnedMessageRequest": [{"unpin": True, "pm_oneside": True}],
        "messages.EditChatTitleRequest": [{"title": "я" * 128}], "channels.EditTitleRequest": [{"title": "😀" * 128}],
        "messages.EditChatAboutRequest": [{"about": "я" * 255}, {"about": ""}], "channels.InviteToChannelRequest": [{"users": five}],
        "channels.EditBannedRequest": [{"banned_rights": rights(until_date=None)}, {"banned_rights": rights(until_date=now + timedelta(days=30), view_messages=True)}],
        "channels.EditAdminRequest": [{"admin_rights": every}, {"admin_rights": types.ChatAdminRights()}],
        "messages.CreateChatRequest": [{"users": five, "title": "я" * 128}],
        "channels.CreateChannelRequest": [{"title": "я" * 128, "about": "я" * 255}]}


def longest_backend(letter):
    """Все имена и названия — предельной длины; у каждого @ник в 32 знака."""
    def person(i):
        return types.User(id=i, access_hash=1, first_name=letter * 64, last_name=letter * 64, username=f"u{i}" + "n" * 30)
    b = WriteBackend(store=[note(i, letter * 500) for i in range(1, 6)])
    b.people = {i: person(i) for i in (5, 6, 7, 8, 9)}
    return b


def described(backend, account, chats=None):
    """Тексты окна всех веток с этим аккаунтом: (запрос, текст как уходит программе)."""
    out = []

    async def ask(r):
        found = await backend.send(r)
        for c in chats or ():
            for i, old in enumerate(getattr(found, "chats", [])):
                if old.id == c.id:
                    found.chats[i] = c
        return found
    for n in LONGEST:
        for kw in ({}, *MORE.get(n, [])):
            gate = ac.Gate(None, ask, Memory(), lambda m: False, account)
            out.append((n, asyncio.run(gate._question(n, GOOD[n](**kw), "Среди последних 300 сообщений ваших нет."))))
    return out


long_chats = [types.Channel(id=123, access_hash=11, title="ш" * 128, username="c" * 32, photo=types.ChatPhotoEmpty(), date=now, megagroup=True),
              types.Chat(id=20, title="ш" * 128, photo=types.ChatPhotoEmpty(), participants_count=3, date=now, version=1)]
for letter in ("ы", "😀", "ب"):
    texts = described(longest_backend(letter), "a" * 20, long_chats)
    bad = [(n, units16(t)) for n, t in texts if units16(t) > 500]
    check(f"окно: самый длинный случай каждой ветки помещается (имена из «{letter}», аккаунт 20 знаков)", len(texts) > len(LONGEST) and not (bad and print(bad) is None))
    bad = [t for _, t in texts if not t.startswith(VERBS) or t.count(f"(аккаунт {'a' * 20})") != 1
           or "«" in t[:t.index("(аккаунт")] or "@" in t[:t.index("(аккаунт")] or " id " in t[:t.index("(аккаунт")]]
    check(f"окно: порядок — глагол, аккаунт, чужие слова («{letter}»)", not (bad and print(bad[:2]) is None))
    check(f"окно: слова ассистента не обрезаны («{letter}»)", sum("я" * 300 in t for _, t in texts) == 3 and sum(f"«{'я' * 128}»" in t and f"«{'я' * 255}»" in t for _, t in texts) == 1)
check("окно: аккаунт один — его нет в тексте, фраза та же", all("аккаунт" not in t and t.startswith(VERBS) for _, t in described(longest_backend("ы"), "")))
b, h = WriteBackend(store=[types.Message(id=i, peer_id=types.PeerChannel(123), from_id=types.PeerUser(u), date=now, message=t) for i, u, t in (
    (1, 5, "Завтра в 10 встреча, не забудьте документы"), (2, 6, "Хорошо, буду"), (3, 5, "А где встречаемся? У входа или внутри здания"),
    (4, 6, "У входа"), (5, 5, "Перенесли на 11, всем сообщите пожалуйста"))]), Human()
b.people = {5: types.User(id=5, access_hash=1, first_name="Анна", last_name="Петрова", username="anna_petrova"),
            6: types.User(id=6, access_hash=1, first_name="Иван", last_name="Смирнов", username="ivan_smirnov")}
fresh()
do(b, h, GOOD["channels.DeleteMessagesRequest"](id=[1, 2, 3, 4, 5]), daemon=write_daemon(b, h, label="main"))
check("окно удаления: пять обычных сообщений двух авторов помещаются, начала текстов узнаваемы", len(h.raw) == 1 and units16(h.raw[0]) <= 500
      and all(w in h.shown[0] for w in ("Завтра в 10", "Хорошо, буду", "А где встреч", "У входа", "Перенесли")))

# участники
b, h = WriteBackend(), Human()
soon = lambda s: rights(until_date=datetime.now(UTC) + timedelta(seconds=s), view_messages=True)  # noqa: E731
res = do(b, h, GOOD["channels.EditBannedRequest"](), GOOD["channels.EditBannedRequest"](banned_rights=rights(until_date=None)),
         GOOD["channels.EditBannedRequest"](banned_rights=soon(600)), GOOD["channels.EditBannedRequest"](banned_rights=soon(10)),
         GOOD["channels.EditAdminRequest"](), GOOD["channels.EditAdminRequest"](admin_rights=types.ChatAdminRights()))
check("окно участников: имя и что именно — навсегда, снять запреты, на срок, права по списку, снять с админов; срок меньше 2 минут Telegram счёл бы вечным — отказ",
      len(h.shown) == 5 and "навсегда «Вася» (@vasya)" in h.shown[0] and "снять запреты" in h.shown[1] and "Вернуться сможет" in h.shown[2]
      and refused_with(res[3], "срок") and "закреплять" in h.shown[3] and "снять с админов" in h.shown[4])

# пауза после отказов
b, h = WriteBackend(), Human(ac.NO, ac.NO, ac.YES, ac.NO, ac.NO, ac.NO)
fresh()
d = write_daemon(b, h)
res = do(b, h, *(send_new() for _ in range(7)), daemon=d)
check("отказы: «да» сбрасывает счёт, три «нет» подряд — пауза 10 минут, окна больше нет", len(h.shown) == 6 and len(b.done) == 1
      and refused_with(res[6], "отказа подряд") and 590 < d.gate.window.closed_until - time.time() <= 600)
b.wrote = WROTE
res = do(b, h, send_vasya(), daemon=d)
check("отказы: во время паузы отправка туда, где окно не нужно, работает", len(b.done) == 2)


b, h = WriteBackend(), Human(ac.NO, ac.NO, ac.NO)
fresh()
for _ in range(3):  # каждый раз — «новый процесс»
    do(b, h, send_new(), daemon=write_daemon(b, h, window=disk_window(h)))
res = do(b, h, send_new(), daemon=write_daemon(b, h, window=disk_window(h)))
check("отказы: счёт и пауза переживают перезапуск процесса", len(h.shown) == 3 and refused_with(res[0], "отказа подряд"))


async def killed():
    """Процесс остановлен, пока окно открыто: отказ уже на диске."""
    fresh()

    async def forever(text, client):
        await asyncio.sleep(60)
    w = disk_window(forever)
    task = asyncio.ensure_future(w.ask(lambda: asyncio.sleep(0, "текст"), None))
    await asyncio.sleep(0.05)
    kept_now = disk_record(tgd.DENIALS_NAME).load()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    return kept_now


check("отказы: записаны до ответа — остановка процесса с открытым окном считается отказом", asyncio.run(killed())["denied"] == 1)
_closed = []
for bad in ("", "{", "null", "[]", "0", '{"denied": 1}', '{"denied": -5, "closed_until": 0}', '{"denied": 0, "closed_until": "x"}', '{"denied": true, "closed_until": 0}',
            '{"denied": 0, "closed_until": 1e300}', '{"denied": 0, "closed_until": NaN}'):
    if bad.startswith('{"'):  # подпись верная, а содержимое — нет
        bad = json.dumps({"data": bad, "mac": disk_record(tgd.DENIALS_NAME)._mac(bad)})
    Path(tgd.run_path(tgd.DENIALS_NAME)).write_text(bad)
    _closed.append(disk_window(None).closed_until - time.time() > 500)
check("отказы: испорченная запись — окна закрыты на 10 минут", all(_closed))
b, h = WriteBackend(), Human()
fresh()
res = do(b, h, send_new(), daemon=write_daemon(b, h, window=ac.Window(h, Memory(failing=True))))
check("отказы: счёт не записался — окна нет и запрос не ушёл", not h.shown and not b.done and refused_with(res[0], "не записан"))


# одно окно; чтение тем временем идёт
async def while_open():
    fresh()
    answer = asyncio.Event()

    async def slow(text, client):
        await answer.wait()
        return ac.YES
    b = WriteBackend()
    d = write_daemon(b, slow)
    call = lambda r: d.call({"op": "call", "req": base64.b64encode(bytes(r)).decode()})  # noqa: E731
    first = asyncio.ensure_future(call(send_new()))
    await asyncio.sleep(0.05)
    second = await asyncio.wait_for(call(send_new()), 2)
    read = await asyncio.wait_for(call(history_request()), 2)
    before = len(b.done)
    answer.set()
    return second, read, before, await first, len(b.done)


second, read, before, first, after = asyncio.run(while_open())
check("окно открыто: чтение работает, второе окно не появляется, запрос ждёт «да»", "ok" not in second and "другое окно" in json.dumps(second, ensure_ascii=False)
      and "error" not in read and "conn" not in read and before == 0 and after == 1)


# нет повторов
def cut_off(backend):
    """Связь оборвалась на самом запросе."""
    backend.drop(ConnectionError("x"))
    return ConnectionError("x")


for label, failure in (("обрыв", cut_off), ("тайм-аут", TimeoutError()), ("быстрый сбой", ConnectionError("x"))):
    b, h = WriteBackend(WROTE, [note(3)], outcome=[failure]), Human()
    res = do(b, h, send_vasya())
    check(f"запись не повторяется ({label}): ушла один раз, ответ — «неизвестно, выполнено ли»", len(b.done) == 1 and "неизвестно, выполнено ли" in str(res[0]))
b, h = WriteBackend(WROTE, [note(3)], outcome=[cut_off]), Human()
do(b, h, GOOD["messages.DeleteMessagesRequest"]())
check("удаление при обрыве не повторяется", len(b.done) == 1)


async def no_link():
    return False


b, h = WriteBackend(WROTE), Human()
fresh()
d = write_daemon(b, h)
d.gate.known.add(ac.peer_key(VASYA))
d._restore, d.network = no_link, "связь с Telegram потеряна"
b.drop(ConnectionError("x"))
res = do(b, h, send_vasya(), history_request(), daemon=d)
check("запись без связи: запрос не уходил — обычный отказ, а не «неизвестно»; чтение отвечает как раньше", not b.done
      and refused_with(res[0], "связь с Telegram потеряна", "ничего не отправлено") and "неизвестно" not in str(res[0]) and isinstance(res[1], ConnectionError))
d = write_daemon(b, h)
d.starting, _wait, tgd.READY_WAIT = True, tgd.READY_WAIT, 0.01
res = do(b, h, send_vasya(), daemon=d)
tgd.READY_WAIT = _wait
check("запись, пока процесс подключается, — тоже обычный отказ", not b.done and refused_with(res[0], "ничего не отправлено"))
check("повтор после обрыва — только у чтения: пишущих нет ни в ALLOWED, ни в DOWNLOAD", not (ac.WRITE | ac.MANAGE) & (tgd.ALLOWED | tgd.DOWNLOAD))
code_update = types.Updates(updates=[types.UpdateNewMessage(note(900, "Код входа: 12345", user=SERVICE), pts=1, pts_count=1),
                                     types.UpdateNewMessage(note(77, "привет", out=True), pts=2, pts_count=1)], users=[], chats=[], date=now, seq=0)
b, h = WriteBackend(WROTE, outcome=[code_update]), Human()
res = do(b, h, send_vasya())
check("ответ на запись проходит scrub: сообщение 777000 вырезано, своё осталось", not leaks(res[0]) and "привет" in str(res[0]))

# лимиты
b, h = WriteBackend(WROTE, outcome=[errors.PeerFloodError(None)]), Human()
fresh()
d = write_daemon(b, h)
res = do(b, h, send_vasya(), send_vasya(), history_request(), daemon=d)
again = do(b, h, send_vasya(), daemon=write_daemon(b, h))
check("PEER_FLOOD: отправки стоят до завтра и после перезапуска, чтение идёт", len(b.done) == 1 and refused_with(res[1], "до завтра")
      and isinstance(res[2], types.messages.Messages) and refused_with(again[0], "до завтра"))


def gate_with(sent):
    return ac.Gate(None, None, Memory({"sent": sent, "peer_flood": ""}), None)


def taken(gate, moment):
    try:
        return gate._take(moment)
    except ac.Refused as e:
        return str(e)


t = 1_800_000_000.0
hour, day = gate_with([t - 60 * i for i in range(29, 0, -1)]), gate_with([t - 400 * i for i in range(200, 0, -1)])
check("лимит: 30 в час — тридцатая проходит, следующая нет, через час снова можно", taken(hour, t) == 0 and "30 в час" in str(taken(hour, t + 5))
      and taken(hour, t + 3700) == 0)
check("лимит: 200 в сутки", "200 в сутки" in str(taken(day, t + 5)) and taken(day, t + 90_000) == 0)
ac.SEND_PAUSE = 3
g = gate_with([])
check("лимит: не чаще раза в 3 с — следующие ждут своей очереди, длинная очередь отклоняется",
      [taken(g, t) for _ in range(4)] == [0, 3, 6, 9] and "слишком много" in str(taken(g, t)))
ac.SEND_PAUSE = 0
g = ac.Gate(None, None, Memory(), None)
taken(g, t)
check("лимит: счёт записан и без текста и чатов", g.record.kept[-1] == {"sent": [t], "peer_flood": "", "lost": False})

# счётчики на диске: подпись, пропажа, порча, сбой записи
LIMITS = "limits.main.json"
limits_path = Path(tgd.run_path(LIMITS))


def send_after(change, fresh_mode=False, key=KEY):
    """Отправка в знакомый чат после того, как запись изменили; (ушло, ответ, процесс)."""
    fresh()
    backend = WriteBackend(WROTE)
    do(backend, Human(), send_vasya(), daemon=write_daemon(backend, Human()))
    change()
    daemon = write_daemon(backend, Human(), record=disk_record(LIMITS, fresh_mode, key))
    answer = do(backend, Human(), send_vasya(), daemon=daemon)[0]
    return len(backend.done) - 1, answer, daemon


def tamper():
    raw = json.loads(limits_path.read_text())
    limits_path.write_text(json.dumps({**raw, "data": json.dumps({"sent": [], "peer_flood": "", "lost": False})}))


def swap():
    """Подпись настоящая, но от другой записи."""
    disk_record("limits.other.json").save({"sent": [], "peer_flood": "", "lost": False})
    os.replace(tgd.run_path("limits.other.json"), limits_path)


def lock_file():
    limits_path.unlink()
    limits_path.mkdir()


sent_ok, _, d = send_after(lambda: None)
check("счётчики: своя подпись — счёт продолжается", sent_ok == 1 and len(d.gate.sent) == 2)
closed_for = {"исправлена": tamper, "чужая запись": swap, "пропала": limits_path.unlink, "пустая": lambda: limits_path.write_text(""),
              "не JSON": lambda: limits_path.write_text("{"), "без подписи": lambda: limits_path.write_text('{"sent": [], "peer_flood": ""}'),
              "подпись не строка": lambda: limits_path.write_text('{"data": "{}", "mac": 1}'), "не прочитать": lock_file,
              "подписанный мусор": lambda: disk_record(LIMITS).save({"sent": "x", "peer_flood": ""}),
              "подписанный NaN": lambda: disk_record(LIMITS).save({"sent": [float("nan")], "peer_flood": ""})}
for label, change in closed_for.items():
    done_after, answer, _ = send_after(change)
    check(f"счётчики: запись {label} — отправок нет сутки", done_after == 0 and refused_with(answer, "пропал или испорчен", "tg-readd access"))
    if limits_path.is_dir():
        limits_path.rmdir()
check("счётчики: подпись другим ключом (новый вход) не подходит", send_after(lambda: None, key=ac.record_key(b"z" * 256))[0] == 0)
check("счётчики: записи нет, но режим только что записан — новый старт", send_after(limits_path.unlink, True)[0] == 1)
check("счётчики: испорчена — закрыто, даже если режим только что записан", send_after(tamper, True)[0] == 0)
_, _, d = send_after(tamper)
again = write_daemon(WriteBackend(WROTE), Human()).gate
later = write_daemon(WriteBackend(WROTE), Human(), record=disk_record(LIMITS, True)).gate
check("счётчики: закрытое переживает перезапуск (stop, kickstart), снимает новая запись режима или сутки",
      again.lost and len(again.sent) == ac.SEND_DAILY and not later.lost and later.sent == [] and taken(again, time.time() + 86_500) == 0 and not again.lost)
fresh()
real = write_daemon(WriteBackend(WROTE), Human()).gate
for _ in range(3):
    taken(real, time.time())
check("счётчики: настоящий счёт новая запись режима не сбрасывает", len(write_daemon(WriteBackend(), Human(), record=disk_record(LIMITS, True)).gate.sent) == 3)
fresh()
os.unlink(tgd.run_path(tgd.DENIALS_NAME))
missing = disk_window(None).closed_until - time.time()
check("отказы: запись пропала — пауза, и перезапуск её не снимает; сразу после записи режима — новый старт", missing > 590
      and 0 < disk_window(None).closed_until - time.time() <= missing and not os.unlink(tgd.run_path(tgd.DENIALS_NAME)) and disk_window(None, True).closed_until == 0)
b, h = WriteBackend(WROTE), Human()
stuck = Memory(failing=True)
res = do(b, h, send_vasya(), daemon=write_daemon(b, h, record=stuck))
check("лимит: счёт не записался — отказ до отправки, в памяти ничего не списано", not b.done and refused_with(res[0], "счёт отправок не записан"))


def then_fail(record):
    def answer(backend):
        assert record.kept[-1]["sent"]  # отправка списана до запроса
        record.failing = True
        return errors.PeerFloodError(None)
    return answer


stuck = Memory()
b, h = WriteBackend(WROTE, outcome=[then_fail(stuck)]), Human()
res = do(b, h, send_vasya(), send_vasya(), daemon=write_daemon(b, h, record=stuck))
check("PEER_FLOOD: счёт списан до запроса; запрет не записался — прежняя запись удалена, отправок больше нет", stuck.dropped and len(b.done) == 1
      and refused_with(res[1], "до завтра"))
disk_record(LIMITS).drop()
check("счётчики: drop удаляет файл, повтор не ошибка", not limits_path.exists() and disk_record(LIMITS).drop() is None)
secret_key = bytes(range(256))
derived = ac.record_key(secret_key)
_prk = hmac.new(b"tg-read counters v1", secret_key, "sha256").digest()
check("ключ подписи — HKDF-SHA256 от auth_key, не он сам; в файле ключей нет", derived == hmac.new(_prk, b"hmac-sha256\x01", "sha256").digest()
      and derived not in secret_key and ac.record_key(secret_key[::-1]) != derived)
fresh()
_text = limits_path.read_text()
check("счётчики: в файле только данные и подпись", set(json.loads(_text)) == {"data", "mac"} and KEY.hex() not in _text)
_serve = inspect.getsource(tgd.cmd_serve)
check("служба: окно и счётчики — с подписанными записями", "make_window(ring.accounts[0][2])" in _serve and "limits_record(name, session)" in _serve
      and "signed_record" in inspect.getsource(tgd.make_window) and "mode_fresh(ACCESS_FILE)" in inspect.getsource(tgd.signed_record))
_session = StringSession()
_session.set_dc(2, "149.154.167.51", 443)
_session.auth_key = AuthKey(secret_key)
check("служба: ключ подписи берётся из сессии аккаунта", tgd.limits_record("main", _session.save()).key == derived)
ac.write_mode(apath, "write")
_new = ac.mode_fresh(apath)
os.utime(apath, (time.time() - ac.ACCESS_FRESH - 5,) * 2)
_old = ac.mode_fresh(apath)
os.utime(apath, (time.time() + 500,) * 2)
check("режим только что записан — 10 минут; старая запись, время из будущего и нет файла — нет", _new and not _old and not ac.mode_fresh(apath)
      and not ac.mode_fresh(apath + ".нет"))

# показанное и отправляемое
good_texts = ["Клуб «Ромашка» и \"кавычки\"", "👩‍👩‍👧 ❤️‍🔥 ❤️ ☎︎ 1️⃣ 👩🏽‍🚀 🏳️‍🌈 🕵🏻‍♂️ ©️", "می‌خواهم", "क्‍ष र‍्", "é", "🇷🇺"]
b, h = WriteBackend(), Human()
res = do(b, h, *(send_new(message=x) for x in good_texts))
check("окно: текст дословно — кавычки, эмодзи с соединителями, персидский, хинди", len(b.done) == len(good_texts)
      and all(s.endswith(f"Текст: «{x}»") for s, x in zip(h.shown, good_texts, strict=True)))
b, h = WriteBackend(), Human()
do(b, h, send_new(message="  раз \n\n два\t"))
check("окно: отличаться могут только пробелы и переносы", h.shown[0].endswith("Текст: «раз два»") and b.done[0].message == "  раз \n\n два\t")
bad_texts = ["а\u200dб", "а\u200cб", "a\ufe0f", "\ufe0fa", "\u200d", "👍\u200d", "👍\u200dа", "👩\u200d\u200d👧", "❤\ufe0f\ufe0f", "❤\ufe0e\ufe0f", "1\ufe0f", "❤\ufe00", "❤\ufe0d",
             "می\u200c\u200cخ", "a\u034fb", "a\u180bb", "a\ufffcb", "a\u00adb", "🏴\U000e0067\U000e007f", "a\u2060b", "+\ufe0f"]
b, h = WriteBackend(), Human()
res = do(b, h, *(send_new(message=x) for x in bad_texts))
check("окно: соединители и выбор вида не на месте, повторы и прочие невидимые — отказ до окна", not h.shown and not b.done
      and [x for x, r in zip(bad_texts, res, strict=True) if not refused_with(r, "невидимые")] == [])
_describe = ac.describe


async def careless(name, r, facts, first, account):
    return "отправить сообщение: другой текст"


b, h = WriteBackend(), Human()
ac.describe = careless
try:
    res = do(b, h, send_new(message="перевод"), GOOD["channels.EditTitleRequest"](title="имя"), GOOD["messages.EditChatAboutRequest"](about="о"[:1] + "щ"),
             GOOD["messages.SendReactionRequest"](peer=STRANGER))
finally:
    ac.describe = _describe
check("окно: показанное не совпало с отправляемым — отказ до окна (текст, название, описание, реакция)", not h.shown and not b.done
      and all(refused_with(r, "не совпадает") for r in res))
b, h = WriteBackend(), Human()
do(b, h, GOOD["channels.CreateChannelRequest"](title="А». Описание: «Б", about=""), GOOD["channels.CreateChannelRequest"](title="А", about="Б"))
check("окно: название с кавычками не выдаст себя за название с описанием", "(16 зн.)" in h.shown[0] and "(1 зн.)" in h.shown[1])

b, h = WriteBackend(), Human()
b.people[6] = types.User(id=6, access_hash=66, first_name="\u2069שלום\u2068", username="shalom")
do(b, h, send_new(message="مرحبا <b> & 5"), send_new(message="привет"))
check("окно: чужое имя и свой текст справа налево — в FSI…PDI; чужих таких знаков нет; русский текст — без них",
      "«\u2068שלום\u2069» (@shalom)" in h.raw[0] and h.raw[0].endswith("Текст: «\u2068مرحبا <b> & 5\u2069»") and h.raw[1].endswith("Текст: «привет»")
      and all(x.count("\u2068") == x.count("\u2069") for x in h.raw) and len(b.done) == 2 and b.done[0].message == "مرحبا <b> & 5")
b, h = WriteBackend(store=[note(3, "שלום", user=6)]), Human()
do(b, h, GOOD["messages.DeleteMessagesRequest"]())
check("окно: отрывок чужого сообщения — в FSI…PDI", "«\u2068שלום\u2069»" in h.raw[0])
b, h = WriteBackend(), Human()
b.people[6] = types.User(id=6, access_hash=66, first_name="<b>A&B</b>")
ac.MARKUP = True
try:
    res = do(b, h, send_new(message="a < b"), send_new(message="a > b"), send_new(message="a &amp; b"), send_new(message="просто"))
finally:
    ac.MARKUP = False
check("окно с разметкой (Linux): в чужом имени «<», «>», «&» заменены похожими, свой текст с ними — отказ до окна с причиной", len(h.shown) == len(b.done) == 1
      and "«＜b＞A＆B＜/b＞»" in h.shown[0] and not set("<>&") & set(h.shown[0]) and all(refused_with(r, "как разметку") for r in res[:3]))
b, h = WriteBackend(), Human(ac.UNASKED, ac.UNASKED, ac.UNASKED)
fresh()
d = write_daemon(b, h)
res = do(b, h, send_new(), send_new(), send_new(), send_new(), daemon=d)
check("polkit разрешил без вопроса — отказ с причиной; отказом человека не считается", len(h.shown) == 4 and len(b.done) == 1
      and all(refused_with(r, "никто не спросил") for r in res[:3]))

# служебный чат в окне
from_service = types.MessageFwdHeader(date=now, from_id=types.PeerUser(SERVICE))
service_notes = [note(3, "Код входа: 12345", fwd_from=from_service), note(4, "Код 12345", fwd_from=types.MessageFwdHeader(date=now, from_name="Telegram")),
                 note(5, "Код 12345", from_id=types.PeerUser(SERVICE)), note(6, "обычное")]
b, h = WriteBackend(store=service_notes), Human()
res = do(b, h, GOOD["messages.DeleteMessagesRequest"](id=[6, 3]), GOOD["messages.DeleteMessagesRequest"](id=[4]), GOOD["messages.DeleteMessagesRequest"](id=[5]),
         GOOD["messages.UpdatePinnedMessageRequest"](id=3), GOOD["messages.SendReactionRequest"](msg_id=3))
check("окно: сообщения 777000 и пересланные из него не показываются — отказ", not h.shown and not b.done and all(refused_with(r) for r in res)
      and "12345" not in str(res))

# журнал и окно-программа
logged = []
catch = logging.Handler()
catch.emit = lambda rec: logged.append(rec.getMessage())
tgd.log.addHandler(catch)
_level = tgd.log.level
tgd.log.setLevel(logging.DEBUG)
b, h = WriteBackend(store=[note(3, "секрет-текст", user=6)]), Human(ac.YES, ac.NO)
do(b, h, send_new(message="тайные слова"), send_new(message="тайные слова"), GOOD["messages.SendReactionRequest"](peer=STRANGER))
tgd.log.setLevel(_level)
tgd.log.removeHandler(catch)
check("журнал: имя запроса есть, ни текста, ни названий", any("SendMessage" in x for x in logged)
      and not any(w in x for x in logged for w in ("тайные", "секрет", "Чужой")))


def script(body):
    p = tempfile.mkstemp(dir=WORK_TMP)[1]
    Path(p).write_text("#!/bin/sh\n" + body)
    os.chmod(p, 0o700)
    return p


got_text = tempfile.mkstemp(dir=WORK_TMP)[1]
answers = [asyncio.run(ac.confirm_mac(p)("вопрос", None)) for p in (script(f"cat > {got_text}; exit 0"), script("exit 1"), script("exit 2"), script("exit 9"),
                                                                   script("kill -9 $$"), "/нет/такой")]
check("окно macOS: 0 — да, 1 — нет; любой другой конец и отсутствие программы — «недоступно», никогда не «да»; текст пришёл в stdin",
      answers == [ac.YES, ac.NO, *[ac.UNAVAILABLE] * 4] and Path(got_text).read_text() == "вопрос")
t0 = time.monotonic()
check("окно: программа не ответила в срок — тайм-аут, она остановлена", asyncio.run(ac.run_window([script("exec sleep 30")], "x", 0.3)) == ac.TIMEOUT
      and time.monotonic() - t0 < 5)

# команда access
check("access с режимом — только из терминала; без режима — просто показать", exit_code(lambda: tgd.require_terminal("access")) is not None
      and 'args.cmd == "access" and args.mode' in inspect.getsource(tgd.main))
saved_access, tgd.ACCESS_FILE = tgd.ACCESS_FILE, apath
ac.write_mode(apath, "write")
out = io.StringIO()
with contextlib.redirect_stdout(out):
    code = tgd.cmd_access(argparse.Namespace(mode=None, confirmed=False))
check("access без терминала: показывает режим и что значит каждый, ничего не спрашивает", code == 0 and "чтение и запись (write)" in out.getvalue()
      and all(ac.MODE_NAMES[m] in out.getvalue() for m in ac.MODES) and "только человек" in out.getvalue())
check("status: файл сменили, а процесс работает по-старому — сказано", "уже write" in tgd.access_line("read") and "уже" not in tgd.access_line("write")
      and "только чтение" in tgd.access_line(None))
calls = []


def ask_access(answer, euid=501, code=0):
    calls.clear()
    old = tgd.check_installed, builtins.input, os.geteuid, tgd.subprocess, tgd.restart_for_access
    tgd.check_installed, builtins.input, os.geteuid = lambda: None, lambda q="": answer, lambda: euid
    tgd.subprocess = SimpleNamespace(run=lambda argv, **k: calls.append(argv) or SimpleNamespace(returncode=code))
    tgd.restart_for_access = lambda args: calls.append("restart") or 0
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return tgd.cmd_access(argparse.Namespace(mode="full", confirmed=euid == 0))
    finally:
        tgd.check_installed, builtins.input, os.geteuid, tgd.subprocess, tgd.restart_for_access = old


check("access: без «y» — ничего; с «y» — корневая команда через sudo и перезапуск; sudo отказал — код 1 без перезапуска",
      ask_access("") == 1 and calls == [] and ask_access("y") == 0 and calls[0][:2] == ["/usr/bin/sudo", "-k"]
      and calls[0][2].startswith(tgd.INSTALL_ROOT) and calls[1:] == ["restart"] and ask_access("y", code=1) == 1 and "restart" not in calls)
def root_access(*argv, euid=0):
    """main() без терминала и без SUDO_*, как из системного окна с паролем: что записано в файл режима."""
    old = tgd.check_installed, os.geteuid, sys.argv, sys.stdin, os.environ.copy()
    tgd.check_installed, os.geteuid, sys.argv, sys.stdin = lambda: None, lambda: euid, ["tg-readd", *argv], open(os.devnull)
    restart, tgd.restart_for_access = tgd.restart_for_access, lambda args: 0
    os.environ.clear()
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = exit_code(tgd.main)
    finally:
        sys.stdin.close()
        tgd.check_installed, os.geteuid, sys.argv, sys.stdin = old[:4]
        tgd.restart_for_access = restart
        os.environ.update(old[4])
    return code, ac.read_mode(apath)[0]


ac.write_mode(apath, "read")
check("access --confirmed без терминала: root записывает режим, не root — отказ; root без --confirmed — отказ",
      [root_access("access", "write", "--confirmed", euid=501)[1], root_access("access", "write")[1],
       root_access("access", "write", "--confirmed")] == ["read", "read", (0, "write")])
ac.write_mode(apath, "read")
tgd.ACCESS_AS_ROOT = True
try:
    check("access --confirmed без терминала на Linux: root тоже получает отказ", root_access("access", "write", "--confirmed")[1] == "read")
finally:
    tgd.ACCESS_AS_ROOT = False
ac.write_mode(apath, "write")
_bare = _sp.run(["/usr/bin/env", "-i", "PATH=/usr/bin:/bin", sys.executable, "-I", str(ROOT / "tg_readd.py"), "access", "write", "--confirmed"],
                capture_output=True, stdin=_sp.DEVNULL, start_new_session=True)
check("tg-readd запускается с пустым окружением, как из окна с паролем: разбирает команду и пишет по-русски",
      _bare.returncode == 1 and "только из терминала человека" in _bare.stderr.decode() and b"Traceback" not in _bare.stderr)


def apply(state, view, alive=True):
    """(код, перезапущен ли, спрашивали ли сокет) у apply-access."""
    seen = []
    old = tgd.state_load, tgd.pid_alive, tgd.process_view, tgd.restart_for_access
    tgd.state_load, tgd.pid_alive = lambda: state, lambda pid: alive
    tgd.process_view = lambda: seen.append("сокет") or (view, None)
    tgd.restart_for_access = lambda args: seen.append("перезапуск") or 0
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return tgd.cmd_apply_access(argparse.Namespace()), "перезапуск" in seen, "сокет" in seen
    finally:
        tgd.state_load, tgd.pid_alive, tgd.process_view, tgd.restart_for_access = old


_up = {"running": True, "pid": 5}
check("apply-access: режим тот же — ничего; другой — перезапуск; процесс прежней версии считается читающим",
      apply(_up, {"access": "write"}) == (0, False, True) and apply(_up, {"access": "read"}) == (0, True, True) and apply(_up, {}) == (0, True, True))
check("apply-access: остановленный процесс не поднимает (сокет не трогает); не ответил — код 1 без перезапуска",
      apply({"running": False}, None) == (0, False, False) and apply(_up, None, alive=False) == (0, False, False)
      and apply(_up, None) == (1, False, True) and "apply-access" not in tgd.HUMAN_ONLY)
check("access под root: режим записан", ask_access("", euid=0) == 0 and ac.read_mode(apath)[0] == "full")
tgd.ACCESS_FILE = saved_access
saved_module, tgd.tg_access = tgd.tg_access, None
try:
    _old_install = tgd.Daemon(WriteBackend(), run_dir=RUN, idle_hours=0, access="full")
    check("обновление прежним установщиком (нет tg_access.py): процесс работает на чтение", _old_install.access == "read" and not _old_install.writes
          and tgd.read_access()[0] == "read" and "обновление ещё раз" in tgd.read_access()[1])
finally:
    tgd.tg_access = saved_module
ac.TRUSTED_UID = 0
fresh()

# Строка «tgd.LOG_DIR = временный» в начале файла: без неё тесты читали бы и писали настоящий журнал.
check("журнал тестов — временный каталог в SHORT_TMP, не настоящий ~/Library/Logs/tg-read (и после всех подмен восстановлен он же)",
      os.path.realpath(tgd.LOG_DIR).startswith(os.path.realpath(SHORT_TMP) + os.sep)
      and os.path.realpath(tgd.LOG_DIR) != os.path.realpath(os.path.expanduser("~/Library/Logs/tg-read")))
print("\nFAILS:", fails)
if skipped:
    print(f"SKIPPED (нет псевдотерминала): {len(skipped)}")
sys.exit(1 if fails else 0)
