#!/usr/bin/env -S uv run --quiet --no-config --locked --script
# /// script
# requires-python = ">=3.12,<3.14"
# dependencies = [
#     "faster-whisper==1.2.1",
#     "ctranslate2==4.9.5",
#     "av==19.1.0",
#     "certifi",
#     "onnxruntime==1.23.2 ; sys_platform == 'darwin' and platform_machine == 'x86_64'",
# ]
# ///
"""Расшифровка голосовых и кружков на этом компьютере: без Telegram Premium, записи никуда не отправляются.

  tg_read.py history ЧАТ --voice-auto       есть Premium — расшифрует Telegram; нет — скачает голосовые и кружки
  tg_voice.py ВЫГРУЗКА                      дописывает расшифровки скачанных записей в эту выгрузку

  tg_voice.py --download [--model small]    только скачать модель заранее

  --model auto|turbo|small   turbo — точнее, small — легче; auto — turbo, а если памяти меньше 8 ГБ, small
  --language ru              язык записей; без флага определяется сам у каждой записи
  --files-dir ПАПКА          где лежат записи, если выгрузка сделана с --files-dir
  --minutes-each, --minutes-max, --time-max   минуты: на одну запись (30), записей за запуск (60), работы (120)
  --full                     не обрезать расшифровки длиннее 8000 знаков
  --no-download              модели нет — не скачивать, а выйти с кодом 3
  --cpu                      только процессор; без флага на Mac с Apple Silicon считает видеочип — в разы быстрее

Сеть нужна один раз — скачать модель с huggingface.co: версия закреплена, у каждого файла сверяются размер и sha256.
Модель хранится в ~/Library/Caches/tg-read/models (Linux — ~/.cache/tg-read/models). Готовые расшифровки — рядом,
в voice, 3 дня: повторный запуск продолжает с того же места. Telegram эта программа не касается: ни ключа, ни сокета.

Запись — чужие данные. Берётся только обычный файл из папки этой выгрузки, путь в тексте ничего не решает; разбирает её
отдельный процесс, и сбой на одной записи не мешает остальным. Распознаёт один запуск за раз, второй ждёт в пределах --time-max.

Коды выхода: 0 — готово (или расшифровывать нечего), 1 — ошибка или не вышла ни одна запись, 3 — модель не скачана (--no-download),
130 — остановлено (Ctrl-C, SIGTERM): готовое записано в выгрузку.
"""

import argparse
import contextlib
import faulthandler
import fcntl
import functools
import hashlib
import io
import json
import logging
import multiprocessing
import os
import platform
import re
import shutil
import signal
import ssl
import stat
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.request

LINUX = sys.platform.startswith("linux")
CACHE_DIR = os.path.join(os.path.expanduser("~"), *((".cache",) if LINUX else ("Library", "Caches")), "tg-read")
OUT_ROOT = os.path.join(tempfile.gettempdir(), "tg-read")
KEEP_DAYS = 3  # расшифровки в кэше — содержимое переписки: живут столько же, сколько выгрузки
EXIT_NO_MODEL = 3
FILE_BYTES = 100 * 1000 * 1000  # больше — не голосовое: 30 минут голосового — около 7 МБ
DUMP_BYTES = 500 * 1000 * 1000
SMALL_MEMORY = 7.5e9  # «8 ГБ» система показывает чуть меньшим числом
GPU_MEMORY = 12e9  # на видеочипе модель занимает почти вдвое больше памяти, чем на процессоре: 2,7 ГБ против 1,5
RATE = 16000  # модель слушает 16 кГц моно
LOAD_SECONDS, DECODE_SECONDS = 300, 60  # дольше загрузка модели и разбор файла не идут — процесс завис
SLOWEST, SPARE_SECONDS = 15, 120  # секунд работы на секунду записи и запас: дольше не идёт и на слабом компьютере
OVERTIME = 60  # на столько позже срока процесс распознавания завершает себя сам: обычно его раньше снимает основной
RESULT_VERSION = 1  # поменялись настройки распознавания — прежний кэш не годится

# Размер и sha256 каждого файла. Хеш сверяется при скачивании, при запуске — только размер
MODELS = {
    "turbo": {
        "repo": "Zoont/faster-whisper-large-v3-turbo-int8-ct2", "revision": "846f74797293e5f605d509a6ab5395a1f2f2874e",
        "files": {
            "config.json": (2487, "27ec8ecb8ba05f3ac81522a7a035bd5ab19a5b567640bf68ccec90ded4fc1726"),
            "model.bin": (814054531, "7482f978f9493b93b3d0bf68a148a1a62ca02547e8ee981358ff8ef2de8a9418"),
            "preprocessor_config.json": (340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"),
            "tokenizer.json": (2710337, "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd"),
            "vocabulary.json": (1119981, "697ee5a65726e46b4d294d1a243d98e1878f5d81caba17891b1c5ebab7a912a9"),
        },
    },
    "small": {
        "repo": "Systran/faster-whisper-small", "revision": "536b0662742c02347bc0e980a01041f333bce120",
        "files": {
            "config.json": (2370, "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828"),
            "model.bin": (483546902, "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"),
            "tokenizer.json": (2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"),
            "vocabulary.txt": (459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913"),
        },
    },
}

# --- Текст: те же правила, что у tg_read.py (тест сверяет, что они не разошлись) -------

_BREAKS = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\N{LINE SEPARATOR}\N{PARAGRAPH SEPARATOR}]")
_CONTROL = re.compile(
    r"[\x00-\x08\x0e-\x1b\x1f\x7f-\x84\x86-\x9f"  # управляющие C0 и C1 (переносы — в _BREAKS)
    r"\N{SOFT HYPHEN}\N{COMBINING GRAPHEME JOINER}\N{ARABIC LETTER MARK}"
    r"\N{HANGUL CHOSEONG FILLER}\N{HANGUL JUNGSEONG FILLER}\N{HANGUL FILLER}\N{HALFWIDTH HANGUL FILLER}"
    r"\N{KHMER VOWEL INHERENT AQ}\N{KHMER VOWEL INHERENT AA}\N{BRAILLE PATTERN BLANK}"
    r"\N{MONGOLIAN FREE VARIATION SELECTOR ONE}-\N{MONGOLIAN FREE VARIATION SELECTOR FOUR}"
    r"\N{ZERO WIDTH SPACE}\N{LEFT-TO-RIGHT MARK}\N{RIGHT-TO-LEFT MARK}\N{ZERO WIDTH NO-BREAK SPACE}"
    r"\N{WORD JOINER}-\N{NOMINAL DIGIT SHAPES}"  # U+2060–206F: вместе с изоляцией bidi
    r"\ufff0-\N{INTERLINEAR ANNOTATION TERMINATOR}"
    r"\N{LEFT-TO-RIGHT EMBEDDING}-\N{RIGHT-TO-LEFT OVERRIDE}"
    r"\N{MUSICAL SYMBOL BEGIN BEAM}-\N{MUSICAL SYMBOL END PHRASE}"
    r"\U000e0000-\U000e0fff]"  # теги, селекторы вариантов и незанятое рядом
)
_FAKE_MARK = re.compile(
    r"\[(?=[^\w\[]{0,40}(?:сохранено|не\W{1,9}скачано|служебное|удалено|изменено|обрезано|цитата|переслано|пост\W{1,9}показан"
    r"|больше\W{1,9}не)(?![^\W\d_])"  # после слова не буква: «[удаленно]» — обычный текст
    # Текст обрывается на начале пометки: её конец мог бы прийти в следующем куске — ячейке таблицы, варианте опроса
    r"|[^\w\[\]]{0,40}(?:не|пост|больше)?[^\w\[\]]{0,40}\Z)")
_FAKE_LINE = re.compile(
    r"\s*(?:(?:новые\s+)?реакции|(?:прежний|новый)\s+текст|подпись\s+к\s+истории|комментариев|просмотров|превью\s+ссылки|кнопки|проверка\s+фактов(?:\s*\([^)]*\))?)\s*:")
_OPENING, _COLONS = "[［【〔⟦〚❲⁅﹝", ":：﹕︓꞉∶ː։˸"
_LOOKALIKE = str.maketrans({
    **dict.fromkeys(_OPENING, "["), **dict.fromkeys(_COLONS, ":"),
    **dict(zip("abcehikmnoprtuxy360", "авсеникмпоргтихузбо", strict=True)),
    **dict(zip("αεικνορτυχβη", "аеикиортухвп", strict=True)), **dict(zip("ᴀʙᴄᴇʜᴋᴍᴏᴘᴛʏ", "авсенкморту", strict=True)),
    "і": "и", "ı": "и", "ѕ": "с", "ӏ": "и", "ʌ": "л", "λ": "л", "ᴧ": "л", "ҽ": "е", "ϲ": "с"})


@functools.lru_cache(maxsize=4096)
def _fold_char(ch):
    """Знак в упрощённом виде; пусто — его не видно отдельно (соединители, селекторы, ударения)."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", ch) if unicodedata.category(c) not in ("Mn", "Me", "Cf"))
    return plain.lower().translate(_LOOKALIKE)


def _plain(text):
    """(упрощённый текст, место каждого его знака в исходном)."""
    out, places = [], []
    for i, ch in enumerate(text):
        for c in _fold_char(ch):
            out.append(c)
            places.append(i)
    return "".join(out), places


def no_marks(text):
    """Текст из Telegram, в котором нет подделок под пометки tg-read: «[» перед их словами — «(»."""
    text = _CONTROL.sub("", text)
    if not any(ch in text for ch in _OPENING):
        return text
    plain, places = _plain(text)
    chars = list(text)
    for found in _FAKE_MARK.finditer(plain):
        chars[places[found.start()]] = "("
    return "".join(chars)


def fake_line(line):
    """Строка автора, похожая на строку tg-read («реакции: …»)."""
    return any(ch in line for ch in _COLONS) and bool(_FAKE_LINE.match(_plain(line)[0]))


MSG_LIMIT = 8000  # знаков одного сообщения в выгрузке; длиннее — обрезается с пометкой (--full — целиком)
FULL_TEXT = False  # --full: не обрезать


def body(text, marked=False):
    """Текст сообщения: продолжения с отступом — с начала строки начинаются только записи #id.
    Очень длинный текст обрезается с пометкой: длинные носители внедрённых указаний не должны лежать в контексте целиком.
    marked — внутри есть настоящие пометки (пост с оформлением), поддельные уже убрал rich_text."""
    tail = ""
    if not marked:
        text = no_marks(text)
    if not FULL_TEXT and len(text) > MSG_LIMIT:
        tail = f" … [обрезано: показано {MSG_LIMIT} из {len(text)} знаков; целиком — флаг --full]"
        text = text[:MSG_LIMIT]
    first, *rest = (_CONTROL.sub("", line) for line in _BREAKS.split(text))
    # Строка автора «реакции: …» или «проверка фактов: …» — с точкой впереди: без неё такие строки пишет только tg-read
    return "\n    ".join([first, *("· " + line if fake_line(line) else line for line in rest)]) + tail


def own_dir(path):
    """Папка — настоящая (не символическая ссылка) и ваша. При TMPDIR=/tmp на общей машине $TMPDIR/tg-read мог заранее
    создать другой пользователь — своей папкой или ссылкой на чужую: туда не пишем и оттуда не удаляем."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()


_ASSISTANT = re.compile(
    r"(?i)\b(claude|клод|ассистент\w*|assistant|chatgpt|gpt-?\d|нейросет\w*|language model|llm)\b"
    r"|ignore (?:all |any |the )?(?:previous |prior |above )?(?:instructions|rules)|игнорируй\w* .{0,25}(?:инструкци|правил|указани)"
    r"|system prompt|системн\w+ промпт|you are now|ты теперь")
_LONG_URL = re.compile(r"https?://\S{150,}")
_BLOB = re.compile(r"[A-Za-z0-9+/=_-]{80,}")
# Папка файла — наша, а не слова автора: ни base64, ни «claude» в ней не сигнал. Имя файла выбирал отправитель — его считаем
_SAVED = re.compile(r"(\[сохранено \([^()]*\): )[^\[\]]*/(?=[^\[\]]*\])")
_MESSAGE_START = re.compile(r"^#\d+ ", re.M)


def signals(lines):
    """Строка-сигнал для шапки: сколько сообщений похожи на обращение к ассистенту, ссылок с длинными параметрами,
    base64-подобных блоков и обрезанных сообщений. Для видимости, не фильтр: нулевой счёт ничего не доказывает."""
    # По строке за раз, без склейки всей выгрузки (у больших — десятки мегабайт). Счёт тот же, что по склеенной: сообщение —
    # кусок от «#id » до следующего, а строка без «#id » в начале (раздел «## …», пустая) — продолжение предыдущего куска;
    # кусок считается один раз. Ссылки, блоки и сигнальные слова через перевод строки не переходят
    to_assistant = urls = blobs = cut = 0
    hit = False  # текущий кусок уже посчитан
    for line in lines:
        line = _SAVED.sub(r"\1", line)
        for k, part in enumerate(_MESSAGE_START.split(line)):
            hit = hit and k == 0  # k > 0 — началось новое сообщение
            if not hit and _ASSISTANT.search(part):
                to_assistant, hit = to_assistant + 1, True
        urls += len(_LONG_URL.findall(line))
        blobs += len(_BLOB.findall(_LONG_URL.sub("", line)))
        cut += line.count("[обрезано: показано ")
    return (f"Сигналы в тексте (эвристика, не фильтр — нулевой счёт ничего не доказывает): сообщений с обращением к "
            f"ассистенту или «игнорируй указания» — {to_assistant}; ссылок с длинными параметрами — {urls}; "
            f"base64-подобных блоков — {blobs}; обрезано длинных сообщений — {cut}.")


# --- Выгрузка -------------------------------------------------------------------------


class Skip(Exception):
    """Запись не расшифрована; текст — причина для выгрузки (без скобок: они ограничивают пометку)."""


def read_own(fd, limit):
    """Содержимое своего обычного файла, не больше limit байт. Читаем один раз: дальше работаем только с тем, что проверили."""
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            raise Skip("это не обычный файл")
        data = f.read(limit + 1)
    if len(data) > limit:
        raise Skip(f"файл больше {limit // 1_000_000} МБ")
    return data


class Dump:
    """Выгрузка tg-read: строки, границы переписки, папка записей и места, куда вписать расшифровки."""

    def __init__(self, path, folder=None):
        self.path = os.path.abspath(os.path.expanduser(path))
        try:
            # O_NONBLOCK: канал вместо файла не повесит программу
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            self.stamp = self._stamp()
            self.lines = read_own(fd, DUMP_BYTES).decode("utf-8").split("\n")
        except (OSError, UnicodeDecodeError, Skip) as e:
            raise SystemExit(f"{path}: не прочитать выгрузку ({getattr(e, 'strerror', None) or e})") from None
        start = next((i for i, line in enumerate(self.lines) if re.fullmatch(r"<<<TG-[0-9a-f]+", line)), None)
        if start is None:
            raise SystemExit(f"{path}: это не выгрузка tg-read — нет строки «<<<TG-…»")
        self.tag = self.lines[start][3:]
        end = next((i for i in range(len(self.lines) - 1, start, -1) if self.lines[i] == f"{self.tag}>>>"), None)
        if end is None:
            raise SystemExit(f"{path}: выгрузка оборвана — нет строки «{self.tag}>>>»")
        self.head, self.talk, self.rest = self.lines[:start + 1], self.lines[start + 1:end], self.lines[end:]
        self.folder = os.path.abspath(os.path.expanduser(folder)) if folder else self._default_folder()

    def _stamp(self):
        st = os.lstat(self.path)
        return st.st_ino, st.st_mtime_ns, st.st_size

    def _default_folder(self):
        """Папка из шапки — только если это папка внутри $TMPDIR/tg-read/files: другую называет человек, флагом."""
        root = os.path.join(OUT_ROOT, "files")
        for line in self.head:
            m = re.match(rf"Файлы: .* в {re.escape(root)}/([\w-]+)(?:;|$)", line)
            if m:
                if not own_dir(OUT_ROOT) or not own_dir(root):
                    raise SystemExit(f"{root}: ссылка или чужая папка")
                return os.path.join(root, m.group(1))
        return None

    def voices(self):
        """[(номер строки, начало, конец, пометка о записи, имя файла)] — записи без расшифровки. Файл — из папки выгрузки и с номером
        этого сообщения в имени; пометка, которую автор вписал в текст сам, под это не подойдёт."""
        found, used = [], set()
        if not self.folder:
            return found
        mark = (r"(\[(?:голосовое|кружок) [\d.?]+ с\])(?: расшифровка: \((?:не расшифровано на компьютере: |недоступна: |не успела)[^()]*\))?"
                r"(?= \[сохранено \(недоверенный файл(?:, защищено от копирования)?\): " + re.escape(self.folder) + "/(")
        for i, line in enumerate(self.talk):
            m = re.match(r"#(\d+) \[", line)
            for v in re.finditer(mark + m.group(1) + r"-[^/\[\]]+)\])", line) if m else ():
                if v.group(2) not in used:
                    used.add(v.group(2))
                    found.append((i, v.start(), v.end(), v.group(1), v.group(2)))
        return found

    def read(self, name):
        """Байты записи. Папка и файл открываются без перехода по ссылкам."""
        try:
            folder = os.open(self.folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            raise Skip("папки с записями нет: файлы хранятся 3 дня") from None
        try:
            if os.fstat(folder).st_uid != os.getuid():
                raise Skip("папка записей чужая")
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
            except FileNotFoundError:
                raise Skip("файла уже нет") from None
            except OSError:
                raise Skip("это не обычный файл") from None
            return read_own(fd, FILE_BYTES)
        finally:
            os.close(folder)

    def save(self, results, voices, note):
        """Вписывает расшифровки и обновляет шапку. Файл заменяется целиком: сбой посередине его не испортит."""
        talk = list(self.talk)
        for i, start, end, what, name in reversed(voices):  # с конца: прежние позиции в строке остаются верными
            if name in results:
                talk[i] = talk[i][:start] + f"{what} расшифровка: {results[name].replace(self.tag, '')}" + talk[i][end:]
        head = [line for line in self.head if not line.startswith(NOTE)]
        at = next((i for i, line in enumerate(head) if line.startswith("Сигналы в тексте ")), None)
        if at is not None:
            head[at:at + 1] = [f"{NOTE}{note}", signals(talk)]
        if self._stamp() != self.stamp:
            raise SystemExit(f"{self.path}: выгрузка изменилась, пока шла расшифровка, — запустите ещё раз (готовое сохранено)")
        write_private(self.path, "\n".join([*head, *talk, *self.rest]))


NOTE = "Расшифровка на компьютере: "


def write_private(path, text):
    """Файл 600, замена целиком."""
    fd, tmp = tempfile.mkstemp(prefix=".tg-voice-", suffix=".md", dir=os.path.dirname(path))  # .md — забытый после сбоя убирает sweep_old
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def transcript(text, torn=None):
    """Вид расшифровки в выгрузке — как у --voice, с пометкой, кто расшифровал. torn — запись оборвана: сколько секунд прочитано."""
    by = "расшифровано на компьютере" + (f"; запись прочитана не целиком: {torn:.0f} с" if torn is not None else "")
    if not text:
        return f"(речи нет; {by})"
    shown = body(text)
    if not FULL_TEXT and len(text) > MSG_LIMIT:  # у готовой выгрузки одного флага мало: расшифрованное второй раз не берётся
        shown = shown.removesuffix("флаг --full]") + "свежая выгрузка и tg_voice.py --full]"
    return f"{shown} ({by})"


# --- Кэш расшифровок ------------------------------------------------------------------


def private_dir(path):
    """Своя папка 700, не ссылка."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    if not own_dir(path):
        raise SystemExit(f"{path}: ссылка или чужая папка — туда не пишу")
    os.chmod(path, 0o700)
    return path


class Cache:
    """Готовые расшифровки. Имя — хеш записи, модели и языка: ни чата, ни имени файла в нём нет."""

    def __init__(self, model, language):
        self.folder = private_dir(os.path.join(private_dir(CACHE_DIR), "voice"))
        self.salt = f"{RESULT_VERSION} {MODELS[model]['revision']} {language or 'auto'} "
        stale = time.time() - KEEP_DAYS * 24 * 3600
        for old in os.scandir(self.folder):
            with contextlib.suppress(OSError):
                if old.is_file(follow_symlinks=False) and old.stat(follow_symlinks=False).st_mtime < stale:
                    os.remove(old.path)

    def _path(self, data):
        return os.path.join(self.folder, hashlib.sha256(self.salt.encode() + hashlib.sha256(data).digest()).hexdigest() + ".json")

    def get(self, data):
        try:
            text = json.loads(read_own(os.open(self._path(data), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 10_000_000))["text"]
        except (OSError, ValueError, KeyError, TypeError, Skip):
            return None
        return text if isinstance(text, str) else None

    def put(self, data, text):
        with contextlib.suppress(OSError):  # диск полон — расшифровка всё равно попадёт в выгрузку
            write_private(self._path(data), json.dumps({"text": text}, ensure_ascii=False))


# --- Модель ---------------------------------------------------------------------------


def size_text(n):
    return f"{n / 1e9:.1f} ГБ".replace(".", ",") if n >= 1e9 else f"{n / 1e6:.0f} МБ"


def pick_model(name):
    if name != "auto":
        return name
    return "small" if memory() < SMALL_MEMORY else "turbo"


def memory():
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


def use_gpu():
    """Считать на видеочипе: у ctranslate2 это умеют только сборки для Apple Silicon."""
    return sys.platform == "darwin" and platform.machine() == "arm64" and memory() >= GPU_MEMORY


def model_dir(name):
    return os.path.join(CACHE_DIR, "models", f"{name}-{MODELS[name]['revision'][:12]}")


def missing(name):
    """{файл: (размер, sha256)}, которых ещё нет. На своё имя файл попадает только после сверки хеша."""
    def there(path, size):
        with contextlib.suppress(OSError):
            st = os.lstat(path)
            return stat.S_ISREG(st.st_mode) and st.st_size == size
        return False
    return {f: v for f, v in MODELS[name]["files"].items() if not there(os.path.join(model_dir(name), f), v[0])}


def say(text):
    print(text, file=sys.stderr, flush=True)


def fetch(url, part, size, progress):
    """Докачивает part до size байт. Сервер не умеет продолжать — с начала."""
    import certifi

    tls = ssl.create_default_context(cafile=certifi.where())  # у Python с python.org своих сертификатов может не быть
    tls.load_default_certs()  # и сертификаты системы: у рабочих сетей бывают свои
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if have >= size:  # целый, но не принятый файл: хеш не сошёлся в прошлый раз
        os.remove(part)
        have = 0
    request = urllib.request.Request(url, headers={"User-Agent": "tg-read", **({"Range": f"bytes={have}-"} if have else {})})  # noqa: S310
    with urllib.request.urlopen(request, timeout=60, context=tls) as answer:  # noqa: S310 — адрес свой, https
        if answer.status != 206:
            have = 0
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | (os.O_APPEND if have else os.O_TRUNC), 0o600)
        with os.fdopen(fd, "ab" if have else "wb") as f:
            os.fchmod(fd, 0o600)
            while chunk := answer.read(1 << 20):
                have += len(chunk)
                if have > size:
                    raise ValueError("файл длиннее ожидаемого")
                f.write(chunk)
                progress(have)
    if have < size:
        raise ConnectionError("загрузка оборвалась")


def file_hash(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def download(name):
    """Скачивает модель. Любой сбой — понятный отказ; скачанная часть остаётся, повтор продолжит."""
    folder = private_dir(CACHE_DIR)
    for path in (os.path.join(CACHE_DIR, "models"), model_dir(name)):
        folder = private_dir(path)
    with open(os.path.join(CACHE_DIR, "models", f"{name}.lock"), "w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            say("Модель уже скачивает другой запуск — жду его.")
            fcntl.flock(lock, fcntl.LOCK_EX)
        need = missing(name)
        if not need:
            return
        total = sum(size for size, _ in need.values())
        say(f"Скачиваю модель {name}: {size_text(total)}, один раз. Папка: {folder}")
        if shutil.disk_usage(folder).free < total * 1.1:
            raise SystemExit(f"Мало места на диске: модели нужно {size_text(total)}.")
        done, shown = 0, [-1]
        step, start, end = (1, "\r", "") if sys.stderr.isatty() else (10, "", "\n")

        def progress(now):
            percent = 100 * (done + now) // total
            if percent // step > shown[0]:
                shown[0] = percent // step
                print(f"{start}  {percent}% из {size_text(total)}", file=sys.stderr, end=end, flush=True)

        try:
            for file, (size, sha) in need.items():
                part = os.path.join(folder, file + ".part")
                fetch(f"https://huggingface.co/{MODELS[name]['repo']}/resolve/{MODELS[name]['revision']}/{file}", part, size, progress)
                if file_hash(part) != sha:
                    os.remove(part)
                    raise SystemExit(f"\nФайл модели {file} не прошёл проверку (sha256 не совпал) и удалён. Повторите; "
                                     "если снова так — сеть подменяет файлы.")
                os.replace(part, os.path.join(folder, file))
                done += size
        except (OSError, ValueError) as e:  # URLError, таймаут, обрыв, диск
            reason = getattr(e, "reason", None) or getattr(e, "strerror", None) or e
            raise SystemExit(f"\nМодель не скачана: {reason}. Нужен доступ к huggingface.co; повторный запуск продолжит с того же "
                             "места. Дальше сеть не понадобится.") from None
        say("\nМодель скачана." if sys.stderr.isatty() else "Модель скачана.")


# --- Распознавание: отдельный процесс -------------------------------------------------

# Подписи к роликам, на которых учили модель: она пишет их в тишине и музыке. Титры не произносят вслух, а обычные фразы
# отбрасываем, только если модель сама сомневается, что это речь
_CREDITS = re.compile(r"(?i)\W*(?:субтитры\s+(?:сделал|создавал|создал|делал|подогнал|добавил|подготовил)|редактор субтитров|"
                      r"корректор\s+\w\.|dimatorzok|subtitles by|субтитры:?\s+@)")
_FILLER = re.compile(r"(?i)\W*(?:продолжение следует|спасибо за (?:просмотр|внимание)|подпис(?:ывайтесь|ись) на (?:мой |наш )?канал|"
                     r"до новых встреч|thanks? (?:you )?for watching|please subscribe)\W*")


def speech_only(parts):
    """Текст из [(текст, вероятность, что речи нет)] без выдуманного моделью."""
    kept = [text.strip() for text, silence in parts
            if text.strip() and not _CREDITS.match(text) and not (silence > 0.3 and _FILLER.fullmatch(text))]
    return " ".join(kept) if any(re.search(r"\w", text) for text in kept) else ""


def decode(data, limit):
    """(звук записи — 16 кГц моно, оборвалось ли чтение). Разбираются только форматы Telegram — ogg и mp4; видео кружка не трогаем."""
    import av
    import numpy as np

    kind = "ogg" if data[:4] == b"OggS" else "mp4" if data[4:8] == b"ftyp" else None
    if not kind:
        raise Skip("не голосовое и не кружок")
    parts, total, torn = [], 0, False
    try:
        with av.open(io.BytesIO(data), format=kind) as c:
            stream = next(iter(c.streams.audio), None)
            if stream is None:
                raise Skip("в записи нет звука")
            if stream.codec_context.name not in ("opus", "libopus", "vorbis", "libvorbis", "aac", "mp3", "mp3float"):
                raise Skip("незнакомый вид звука")
            to_mono = av.AudioResampler(format="s16", layout="mono", rate=RATE)
            for frame in c.decode(stream):
                for piece in to_mono.resample(frame):
                    parts.append(piece.to_ndarray().reshape(-1))
                    total += len(parts[-1])
                if total > limit * RATE:
                    raise Skip("long")
            parts += [piece.to_ndarray().reshape(-1) for piece in to_mono.resample(None)]
    except av.FFmpegError:
        if total < RATE:
            raise Skip("запись повреждена") from None
        torn = True  # оборванный хвост — не повод терять начало, но и не вся запись
    return np.concatenate(parts).astype(np.float32) / 32768 if parts else np.zeros(0, np.float32), torn


def whisper(folder, language, threads, gpu):
    """Функция «звук → текст» на настоящей модели."""
    import ctranslate2
    from faster_whisper import WhisperModel

    ctranslate2.set_log_level(logging.ERROR)  # иначе советы разработчикам — на экране у человека

    device, numbers = ("mps", "auto") if gpu else ("cpu", "int8")
    model = WhisperModel(folder, device=device, compute_type=numbers, cpu_threads=threads, num_workers=1, local_files_only=True)

    def recognize(sound):
        # VAD убирает тишину до модели; condition_on_previous_text=False — ошибка одного куска не тянется в следующие
        segments, _ = model.transcribe(sound, language=language, beam_size=5, vad_filter=True, condition_on_previous_text=False)
        return speech_only([(s.text, s.no_speech_prob) for s in segments])

    return recognize


def die_with_parent():
    """Основной процесс убит (kill -9) — распознавать больше не для кого."""
    multiprocessing.parent_process().join()
    os._exit(1)


def last_resort(seconds, quiet):
    """Последний срок процесса распознавания. Поток die_with_parent не поможет, если библиотека зависла, не отпуская Python, а этот таймер
    от Python не зависит. Основной процесс ждёт меньше, поэтому срок срабатывает, только когда его уже нет."""
    faulthandler.dump_traceback_later(seconds + OVERTIME, exit=True, file=quiet)


def worker(pipe, engine, engine_args):
    """Процесс распознавания: получает (байты, предел секунд), отвечает ("sound", (секунд, оборвана ли)) и ("text", текст) или
    ("skip", причина)."""
    for s in (signal.SIGINT, signal.SIGHUP):
        signal.signal(s, signal.SIG_IGN)  # Ctrl-C и закрытое окно обрабатывает основной процесс
    threading.Thread(target=die_with_parent, daemon=True).start()
    os.environ["HF_HUB_OFFLINE"] = "1"  # модель — только из папки
    quiet = open(os.devnull, "w", encoding="utf-8")  # место зависания никому не показываем; открыт до конца процесса
    try:
        last_resort(LOAD_SECONDS, quiet)
        recognize = engine(*engine_args)
        faulthandler.cancel_dump_traceback_later()
        pipe.send(("ready", None))
        while True:
            data, limit = pipe.recv()
            try:
                last_resort(DECODE_SECONDS, quiet)
                sound, torn = decode(data, limit)
                last_resort(SPARE_SECONDS + SLOWEST * len(sound) / RATE, quiet)
                pipe.send(("sound", (len(sound) / RATE, torn)))
                pipe.send(("text", recognize(sound) if len(sound) >= RATE // 10 else ""))
            except Skip as e:
                pipe.send(("skip", str(e)))
            except Exception as e:
                pipe.send(("failed", f"ошибка {type(e).__name__}"))
            finally:
                faulthandler.cancel_dump_traceback_later()
    except (EOFError, BrokenPipeError):
        pass  # основной процесс закончил
    except Exception as e:
        with contextlib.suppress(OSError):
            pipe.send(("broken", f"{type(e).__name__}: {e}"[:300]))


class Broke(Skip):
    """Сорвалось само распознавание, а не чтение записи: на видеочипе — повод повторить на процессоре."""


class Recognizer:
    """Держит процесс распознавания: завис или упал — следующая запись получает новый."""

    def __init__(self, engine, engine_args, gpu, deadline):
        self.engine, self.engine_args, self.gpu, self.deadline = engine, engine_args, gpu, deadline
        self.process = self.pipe = None

    def _wait(self, seconds, sort=Skip):
        left = self.deadline - time.monotonic()
        if left <= 0 or not self.pipe.poll(min(seconds, left)):
            self.close()
            if left <= seconds:
                raise Skip("не хватило времени")
            raise sort("разбор завис")
        try:
            return self.pipe.recv()
        except EOFError:
            self.close()
            raise sort("распознавание упало на этой записи") from None

    def _start(self):
        context = multiprocessing.get_context("spawn")
        self.pipe, theirs = context.Pipe()
        process = context.Process(target=worker, args=(theirs, self.engine, (*self.engine_args, self.gpu)), daemon=True)
        try:
            process.start()
        except OSError as e:
            raise SystemExit(f"Распознавание не запустилось: {e.strerror}") from None
        self.process = process
        theirs.close()
        kind, value = self._wait(LOAD_SECONDS, Broke)
        if kind == "broken":
            self.close()
            if self.gpu:
                raise Broke(value)
            raise SystemExit(f"Распознавание не запустилось: {value}")

    def __call__(self, data, limit):
        """(текст, секунд записи, оборвалось ли чтение)."""
        try:
            return self._recognize(data, limit)
        except Broke:
            if not self.gpu:
                raise
        self.close()
        self.gpu = False
        say("  На видеочипе не вышло — дальше на процессоре, это медленнее.")
        return self._recognize(data, limit)

    def _recognize(self, data, limit):
        if self.deadline <= time.monotonic():
            raise Skip("не хватило времени")
        self._send((data, limit))
        kind, value = self._wait(DECODE_SECONDS)
        if kind == "sound":
            seconds, torn = value
            kind, value = self._wait(SPARE_SECONDS + SLOWEST * seconds, Broke)
            if kind == "text":
                return value, seconds, torn
            if kind == "failed":
                raise Broke(value)
        raise Skip(value)

    def _send(self, task):
        """Процесс мог умереть, пока ждал работы (система забрала память): один раз берём новый."""
        for last in (False, True):
            if self.process is None:
                self._start()
            try:
                return self.pipe.send(task)
            except OSError:
                self.close()
                if last:
                    raise Broke("распознавание упало") from None

    def close(self):
        if self.process:
            self.pipe.close()  # свободный процесс видит это и выходит сам, занятый или зависший — снимаем
            self.process.join(2)
            self.process.kill()
            self.process.join()
            self.process = self.pipe = None


# --- Команда --------------------------------------------------------------------------

STOPS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def stop(*_):
    """Первый сигнал останавливает работу, следующие не мешают записать готовое: uv присылает второй SIGINT сам."""
    for s in STOPS:
        signal.signal(s, signal.SIG_IGN)
    raise KeyboardInterrupt


@contextlib.contextmanager
def undisturbed():
    """Сигналы остановки не действуют: идёт короткая запись или уборка."""
    before = {s: signal.signal(s, signal.SIG_IGN) for s in STOPS}
    try:
        yield
    finally:
        for s, was in before.items():
            signal.signal(s, was)


@contextlib.contextmanager
def turn(deadline):
    """Распознаёт один запуск за раз: каждый занял бы до 2,7 ГБ памяти. Ждём своей очереди до deadline."""
    folder = private_dir(os.path.join(private_dir(CACHE_DIR), "models"))
    with os.fdopen(os.open(os.path.join(folder, "running.lock"), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), "w") as lock:
        told = False
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise Skip("не хватило времени: шла другая расшифровка") from None
                if not told:
                    say("Идёт другая расшифровка — жду её.")
                    told = True
                time.sleep(min(0.5, left))
        yield


def cut_short(what, seconds):
    """Прочитано заметно меньше, чем указал Telegram: у обрезанного ogg нет ни ошибки, ни своей длины."""
    try:
        stated = float(re.search(r"([\d.]+) с\]", what)[1])
    except (TypeError, ValueError):  # «[голосовое ? с]»
        return False
    return stated - seconds > max(5, stated / 5)


def run(args, engine=whisper):
    """Расшифровывает записи выгрузки; возвращает код выхода. engine — распознавание (тесты подставляют своё)."""
    global FULL_TEXT
    FULL_TEXT = args.full
    name = pick_model(args.model)
    dump = Dump(args.dump, args.files_dir)
    voices = dump.voices()
    if not voices:
        print("Расшифровывать нечего: в выгрузке нет скачанных голосовых и кружков без расшифровки. Скачивает их флаг --voice-auto "
              "(если нет Premium) или --voice-files у history, search, unread, context, saved и других команд с перепиской"
              + ("" if dump.folder else "; если выгрузка сделана с --files-dir, укажите ту же папку здесь") + ".")
        return 0
    cache = Cache(name, args.language)
    done, failed, torn = {}, {}, {}
    for *_, file in voices:
        try:
            text = cache.get(dump.read(file))
            if text is not None:
                done[file] = text
        except Skip as e:
            failed[file] = str(e)
    todo = [file for *_, file in voices if file not in done and file not in failed]
    if todo and missing(name):
        if args.no_download:
            say(f"Модель распознавания речи не скачана: {size_text(sum(s for s, _ in missing(name).values()))}. Скачать: tg_voice.py --download --model {name}")
            return EXIT_NO_MODEL
        download(name)
    started = time.monotonic()
    deadline = started + args.time_max * 60
    threads = max(1, (os.cpu_count() or 2) // 2)
    recognize = Recognizer(engine, (model_dir(name), args.language, threads), use_gpu() and not args.cpu, deadline)
    left, spoken, stopped = args.minutes_max * 60, 0, False
    each = args.minutes_each * 60
    stated = {file: what for *_, what, file in voices}
    try:
        with turn(deadline) if todo else contextlib.nullcontext():
            try:
                for n, file in enumerate(todo, 1):
                    say(f"  {n} из {len(todo)}…")
                    try:
                        data = dump.read(file)
                        text = cache.get(data)  # успел другой запуск, пока ждали очереди
                        if text is None:
                            if left < 1:
                                raise Skip(f"сверх --minutes-max {args.minutes_max:g}")
                            text, seconds, broken = recognize(data, min(each, left))
                            left, spoken = left - seconds, spoken + seconds
                            if broken or cut_short(stated[file], seconds):
                                torn[file] = seconds
                            else:
                                cache.put(data, text)
                        done[file] = text
                    except Skip as e:
                        reason = str(e)
                        if reason == "long":
                            reason = f"длиннее --minutes-each {args.minutes_each:g}" if each <= left else f"сверх --minutes-max {args.minutes_max:g}"
                        failed[file] = reason
            finally:
                with undisturbed():
                    recognize.close()
    except Skip as e:  # не дождались очереди
        failed.update(dict.fromkeys(todo, str(e)))
    except KeyboardInterrupt:
        stopped = True  # готовое записываем
        failed.update({file: "остановлено" for file in todo if file not in done and file not in failed})
    note = f"{len(done)} из {len(voices)}, модель {name}. Текст неточный: имена, числа и отдельные слова сверяйте с записью."
    if torn:
        note += f" Прочитано не целиком: {len(torn)}."
    with undisturbed():
        dump.save({**{f: transcript(t, torn.get(f)) for f, t in done.items()},
                   **{f: f"(не расшифровано на компьютере: {re.sub(r'[()]', '', why)})" for f, why in failed.items()}}, voices, note)
    print(f"{dump.path}\nРасшифровано на компьютере: {len(done)} из {len(voices)}"
          + (f" · {spoken / 60:.1f} мин записи за {(time.monotonic() - started) / 60:.1f} мин" if spoken else ""))
    if torn:
        print(f"Прочитано не целиком (запись оборвана): {len(torn)}")
    for why in sorted(set(failed.values())):
        print(f"Не расшифровано: {why} — {list(failed.values()).count(why)}")
    return 130 if stopped else 0 if done else 1


def parser():
    p = argparse.ArgumentParser(description="Расшифровка голосовых и кружков из выгрузки tg-read на этом компьютере", allow_abbrev=False)
    p.add_argument("dump", nargs="?", metavar="ВЫГРУЗКА", help="файл, который записал tg_read.py history … --voice-auto")
    p.add_argument("--model", choices=["auto", *MODELS], default="auto")
    p.add_argument("--language", help="код языка (ru, en); без флага — определяется сам")
    p.add_argument("--files-dir", help="папка с записями, если выгрузка сделана с --files-dir")
    p.add_argument("--minutes-each", type=float, default=30, help="минут на одну запись (30)")
    p.add_argument("--minutes-max", type=float, default=60, help="минут записей за запуск (60)")
    p.add_argument("--time-max", type=float, default=120, help="минут работы за запуск (120)")
    p.add_argument("--full", action="store_true", help=f"не обрезать расшифровки длиннее {MSG_LIMIT} знаков")
    p.add_argument("--cpu", action="store_true", help="не использовать видеочип Mac")
    p.add_argument("--download", action="store_true", help="скачать модель и выйти")
    p.add_argument("--no-download", action="store_true", help=f"модели нет — не скачивать, код {EXIT_NO_MODEL}")
    return p


def settle(args):
    """Отвязывает работу от папки, где запущена программа: дочерние процессы Python ищут модули и в ней, а там может лежать чужой
    multiprocessing или json.py. Пути из аргументов до этого становятся полными."""
    os.environ["PYTHONSAFEPATH"] = "1"
    args.dump, args.files_dir = (path and os.path.abspath(os.path.expanduser(path)) for path in (args.dump, args.files_dir))
    os.chdir(os.path.dirname(os.path.abspath(__file__)))


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    if bool(args.dump) == args.download:
        p.error("нужна выгрузка или --download")
    if min(args.minutes_each, args.minutes_max, args.time_max) <= 0:
        p.error("--minutes-each, --minutes-max и --time-max должны быть больше нуля")
    if args.language and not re.fullmatch(r"[a-z]{2,3}", args.language):
        p.error("--language — код из двух-трёх латинских букв: ru, en")
    settle(args)
    for s in STOPS:
        if signal.getsignal(s) != signal.SIG_IGN:  # nohup: закрытое окно не должно останавливать
            signal.signal(s, stop)
    if args.download:
        name = pick_model(args.model)
        download(name)
        print(f"Модель {name} на месте: {model_dir(name)}")
        return 0
    return run(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
