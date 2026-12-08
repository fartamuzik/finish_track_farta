"""Telegram-бот «Сведение»: присылаешь дорожки бита и референс, выбираешь пресет — получаешь мастеры.

Работает в GitHub Actions (как клип-бот):
  python bot.py poll   — читает новые сообщения, отвечает, ставит задания в очередь (без тяжёлых библиотек)
  python bot.py run    — сводит и мастерит всё из очереди, присылает результат
  python bot.py kits   — киты ударных из чата → приватный репозиторий KITS_REPO (секрет KITS_TOKEN)

Секреты репозитория: TG_TOKEN, TG_ALLOWED (твой ник в Telegram, можно несколько через запятую).
Необязательно: TG_API_ID и TG_API_HASH (my.telegram.org) — тогда большие архивы можно кидать прямо в бот.
Без них бот принимает файлы до 20 МБ, а большие архивы — ссылкой на Яндекс Диск / Google Drive.
Состояние (очередь, что уже прислано) лежит в state.json — зашифровано токеном, репозиторий публичный.
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE = HERE / "state.json"
WORK = HERE / "work"
BEATMIX = HERE / "beatmix"
TOKEN = os.environ.get("TG_TOKEN", "").strip()
API = os.environ.get("TG_API", "https://api.telegram.org").rstrip("/")
ALLOWED = [re.sub(r"^(https?://)?(t\.me/)?@?", "", x.strip()).lower()
           for x in os.environ.get("TG_ALLOWED", "").replace(";", ",").replace(" ", ",").split(",") if x.strip()]
MTPROTO = bool(os.environ.get("TG_API_ID", "").strip() and os.environ.get("TG_API_HASH", "").strip())
UPLOAD_URL = os.environ.get("UPLOAD_URL", "").strip()  # страница загрузки больших файлов на Cloudflare-воркере
BIG_BUTTON = "📦 Большой файл"
ARCHIVE_EXT = (".zip", ".rar", ".7z")
AUDIO_EXT = (".wav", ".mp3", ".flac", ".aif", ".aiff", ".ogg", ".m4a")
REF_WORDS = ("реф", "ref", "оригинал", "original")
URL_RE = re.compile(r"https?://\S+")
# киты ударных: архив с подписью «кит» (или после сообщения «кит») не сводится, а сохраняется для Claude
KITS_REPO = os.environ.get("KITS_REPO", "fartamuzik/farta-drums").strip()
KIT_RE = re.compile(r"(?<![а-яёa-z])(кит|киты|кита|kit|kits|драмкит|drumkit|ударные|ударных)(?![а-яёa-z])")
KIT_WINDOW = 3600  # «кит» без файлов: следующий час всё присланное — киты
KIT_STOP = ("стоп", "готово", "хватит", "всё", "все", "stop")
GIT_FILE_MAX = 95 * 1024 * 1024  # GitHub не принимает файлы больше 100 МБ
KIT_CATS = [  # порядок важен: «kick loop» — луп, «open hat» — открытый раньше закрытого
    ("loop", ("loop", "break", "луп", "брейк", "groove")),
    ("kick", ("kick", "kik", "kck", "bd", "бочк", "кик")),
    ("snare", ("snare", "snr", "sd", "снейр", "снэр", "снер", "малый", "rim", "рим")),
    ("clap", ("clap", "clp", "клэп", "клеп", "клап", "хлоп")),
    ("openhat", ("open", "oh", "ohh", "ohat", "открыт")),
    ("hat", ("hat", "hh", "hihat", "chh", "хэт", "хет", "хай")),
    ("cymbal", ("crash", "ride", "cymbal", "cym", "крэш", "краш", "райд", "тарел")),
    ("perc", ("perc", "shaker", "shkr", "tamb", "conga", "bongo", "tom", "перк", "шейкер", "том")),
    ("808", ("808", "bass", "sub", "бас", "саб")),
    ("fx", ("fx", "riser", "impact", "sweep", "noise", "vinyl", "эффект", "шум")),
]
KIT_RU = {"kick": "бочки", "snare": "снейры", "clap": "клэпы", "hat": "хэты", "openhat": "открытые хэты",
          "cymbal": "тарелки", "perc": "перкуссия", "808": "808/бас", "fx": "эффекты", "loop": "лупы", "other": "прочее"}
BOTAPI_DOWNLOAD = 20 * 1024 * 1024
BOTAPI_UPLOAD = 48_000_000  # Telegram пускает от бота до 50 МБ (десятичных) вместе с обёрткой запроса
TIME_BUDGET = 50 * 60  # секунд на один запуск (лимит задания в workflow — 60 минут)
UA = {"User-Agent": "Mozilla/5.0 (beat-mix-bot)"}

HELP = (
    "Привет! Я свожу и мастерю биты.\n\n"
    "1) Пришли дорожки: архивом (zip/rar/7z — выгрузка FL «Split mixer tracks») или отдельными файлами. "
    + ("Архив любого размера (до 2 ГБ) можно кидать прямо сюда, как файл. Ссылка на Яндекс Диск или "
       "Google Drive тоже подходит.\n" if MTPROTO else
       f"Архив больше 20 МБ — кнопкой «{BIG_BUTTON}» внизу экрана (выбираешь файл, он загружается частями) "
       "или ссылкой на Яндекс Диск / Google Drive (доступ «всем, у кого есть ссылка»).\n" if UPLOAD_URL else
       "Архив больше 20 МБ — ссылкой на Яндекс Диск или Google Drive (доступ «всем, у кого есть ссылка»).\n") +
    "2) Пришли референс одним аудиофайлом (или ссылкой с подписью «реф»). Если дорожки идут отдельными "
    "файлами — подпиши референс словом «реф» (для перебива можно «оригинал»).\n"
    "3) Нажми пресет — «КБ Биты» или «Перебив». Минут через 10–20 пришлю mp3 послушать, WAV-мастеры "
    "и коротко, что было не так.\n\n"
    "4) Если что-то не так — просто напиши, например: «снейр тише», «бочка +1», «808 тише на 2», "
    "«хэты чуть громче», «мелодия тише». Пересведу последний бит с этими правками.\n"
    "Эффекты: «808 грязнее / чище», «ударные грязнее / чище», «мелодия влажнее / суше», «без ревера», "
    "«дилэй на мелодию» (или «на вокал»), «убери дилэй».\n"
    "5) Понравилось — напиши «дорожки»: пришлю этот бит по дорожкам с той же обработкой, без мастеринга "
    "(трекаут для артиста).\n\n"
    "Ссылки на YouTube не подходят — нужен файл.\n"
    "«отмена» — забыть присланное, /queue — что в очереди.\n\n"
    "🥁 Киты ударных для Claude: пришли архив (или ссылку) с подписью «кит» — не сведу, а распакую и сохраню "
    "звуки, Claude будет брать их для битов. Много архивов подряд: напиши «кит», потом кидай архивы "
    "(большие — кнопкой «📦 Большой файл»), в конце — «стоп»."
)


def log(msg):
    print(msg, flush=True)


# ------------------------------------------------------------------ Bot API

def tg(method, params=None, timeout=60, tries=5):
    """Bot API call with retries: from GitHub's servers Telegram sometimes drops the connection."""
    data = json.dumps(params or {}).encode("utf-8")
    for attempt in range(tries):
        req = urllib.request.Request(f"{API}/bot{TOKEN}/{method}", data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                res = json.loads(r.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:  # ответ Telegram с ошибкой: 429/5xx — повторяем, остальное — нет
            if e.code not in (409, 429, 500, 502, 503, 504) or attempt == tries - 1:
                raise RuntimeError(f"{method}: HTTP {e.code}")
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
            if attempt == tries - 1:
                raise
        time.sleep(2 * (attempt + 1))
    if not res.get("ok"):
        raise RuntimeError(f"{method}: {res.get('description')}")
    return res["result"]


def tg_upload(method, chat, field, path, caption="", silent=False):
    """sendAudio / sendDocument through the Bot API (files up to ~50 MB). Returns the sent message."""
    boundary = "----mix" + uuid.uuid4().hex
    parts = []
    fields = [("chat_id", str(chat)), ("caption", caption[:1000])] + (
        [("disable_notification", "true"), ("disable_content_type_detection", "true")] if silent else [])
    for k, v in fields:
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    fname = Path(path).name.replace("\\", "_").replace('"', "'").replace("\r", " ").replace("\n", " ")
    parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; "
                  f"filename=\"{fname}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode("utf-8"))
    parts.append(Path(path).read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    body = b"".join(parts)
    for attempt in range(3):
        req = urllib.request.Request(f"{API}/bot{TOKEN}/{method}", data=body,
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                res = json.loads(r.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            if e.code == 413:
                raise RuntimeError("too big") from None  # больше, чем Telegram принимает от бота
            if e.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise RuntimeError(f"{method}: HTTP {e.code}") from None
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
            if attempt == 2:
                raise RuntimeError(f"{method}: нет связи с Telegram") from None
        time.sleep(5 * (attempt + 1))
    if not res.get("ok"):
        raise RuntimeError(f"{method}: {res.get('description')}")
    return res["result"]


def say(chat, text, buttons=None, reply_to=None, keyboard=None):
    p = {"chat_id": chat, "text": text[:4000]}
    if buttons:
        p["reply_markup"] = {"inline_keyboard": buttons}
    elif keyboard:
        p["reply_markup"] = keyboard
    if reply_to:
        p["reply_to_message_id"] = reply_to
        p["allow_sending_without_reply"] = True
    try:
        return tg("sendMessage", p)
    except Exception as e:  # сообщение не дошло — не повод ронять бота
        log(f"sendMessage: {e}")


# ------------------------------------------------------------------ состояние

def _keystream(n):
    """Deterministic keystream from the bot token (a repository secret)."""
    import hashlib
    out, i = bytearray(), 0
    while len(out) < n:
        out += hashlib.sha256(f"{TOKEN}|state|{i}".encode()).digest()
        i += 1
    return bytes(out[:n])


def load_state():
    """state.json lives in a PUBLIC repo, so it is stored scrambled with the bot token."""
    import base64
    if STATE.exists():
        try:
            raw = base64.b64decode(STATE.read_text(encoding="ascii").strip())
            return json.loads(bytes(a ^ b for a, b in zip(raw, _keystream(len(raw)))).decode("utf-8"))
        except Exception:
            pass
    return {}


def save_state(st):
    import base64
    raw = json.dumps(st, ensure_ascii=False).encode("utf-8")
    STATE.write_text(base64.b64encode(bytes(a ^ b for a, b in zip(raw, _keystream(len(raw))))).decode("ascii"),
                     encoding="ascii")


def presets():
    return list(json.loads((BEATMIX / "presets.json").read_text(encoding="utf-8")))


# ------------------------------------------------------------------ кнопка «📦 Большой файл»
# Без ключей my.telegram.org Telegram отдаёт боту файлы только до 20 МБ. Поэтому большой файл грузится
# через мини-приложение (upload.html, его отдаёт Cloudflare-воркер): страница режет файл на куски по 19 МБ,
# воркер шлёт каждый кусок в этот же чат документом от бота, в конце — manifest.json со списком кусков,
# и страница передаёт боту (sendData) имя, размер и manifest. Бот скачивает куски, склеивает и удаляет их из чата.

def upload_link(chat):
    import hashlib
    import hmac
    sig = hmac.new(TOKEN.encode(), f"upload:{chat}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{UPLOAD_URL}?t={chat}.{sig}"


def upload_keyboard(chat):
    return {"keyboard": [[{"text": BIG_BUTTON, "web_app": {"url": upload_link(chat)}}]],
            "resize_keyboard": True, "is_persistent": True}


def offer_upload_button(st, chat, text=None):
    """Show the «📦 Большой файл» button under the input field (once per chat, or again on request)."""
    if not UPLOAD_URL:
        return False
    say(chat, text or f"Внизу появилась кнопка «{BIG_BUTTON}» — через неё можно прислать архив больше 20 МБ.",
        keyboard=upload_keyboard(chat))
    st.setdefault("kb", {})[str(chat)] = UPLOAD_URL
    return True


def parts_of(item):
    """Manifest of a «📦 Большой файл» upload: [[message_id, file_id], ...] and the total size."""
    info = tg("getFile", {"file_id": item["manifest"]})
    with urllib.request.urlopen(urllib.request.Request(f"{API}/file/bot{TOKEN}/{info['file_path']}", headers=UA),
                                timeout=120) as r:
        man = json.loads(r.read().decode("utf-8"))
    return man["parts"], int(man["size"])


def drop_parts(item, parts=None):
    """Delete the pieces of a big upload from the chat (they are only needed until the bot downloads them)."""
    try:
        parts = parts if parts is not None else parts_of(item)[0]
        mids = [int(m) for m, _ in parts] + [item["manifest_mid"]]
        for i in range(0, len(mids), 100):
            tg("deleteMessages", {"chat_id": item["chat"], "message_ids": mids[i:i + 100]})
    except Exception as e:  # не удалились — не страшно, просто останутся в чате
        log(f"drop parts: {type(e).__name__}")


def fetch_parts(item, dest_dir):
    parts, size = parts_of(item)
    path = Path(dest_dir) / re.sub(r'[\\/:*?"<>|]', "_", item["name"])
    with open(path, "wb") as fh:
        for _mid, fid in parts:
            for attempt in range(4):
                try:
                    info = tg("getFile", {"file_id": fid})
                    with urllib.request.urlopen(urllib.request.Request(
                            f"{API}/file/bot{TOKEN}/{info['file_path']}", headers=UA), timeout=300) as r:
                        data = r.read()  # кусок до 19 МБ
                    break
                except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
                    if attempt == 3:
                        raise
                    time.sleep(3 * (attempt + 1))
            fh.write(data)
    if path.stat().st_size != size:
        raise RuntimeError(f"«{item['name']}» собрался не целиком — загрузи его ещё раз кнопкой «{BIG_BUTTON}»")
    return path  # куски остаются в чате, пока это последний бит: по ним пересводится с правками


# ------------------------------------------------------------------ WAV больше 50 МБ — ссылкой
# Telegram пускает от бота файлы до 50 МБ, а отдаёт (getFile) до 20 МБ. Поэтому длинный мастер режется
# на куски по 19 МБ, куски уходят в чат документами, а ссылка /get на воркере склеивает их обратно на лету.
PIECE = 19 * 1024 * 1024


def worker_base():
    return UPLOAD_URL.rsplit("/upload", 1)[0] if UPLOAD_URL else ""


def worker_can_get():
    """The /get endpoint exists only in the updated worker (old one answers 200 with its status text)."""
    if not worker_base():
        return False
    try:
        urllib.request.urlopen(urllib.request.Request(worker_base() + "/get", headers=UA), timeout=30)
    except urllib.error.HTTPError as e:
        return e.code == 403
    except Exception:
        return False
    return False


def wav_link(fids, name, size):
    import hashlib
    import hmac
    p = ",".join(fids)
    k = hmac.new(TOKEN.encode(), ":".join(["get", p, name, str(size)]).encode(), hashlib.sha256).hexdigest()[:32]
    return worker_base() + "/get?" + urllib.parse.urlencode({"p": p, "n": name, "s": size, "k": k})


def send_in_pieces(chat, path):
    """Upload a big file as ≤19 MB documents; returns a download link that glues them back."""
    path = Path(path)
    size, fids = path.stat().st_size, []
    total = -(-size // PIECE)
    with open(path, "rb") as fh:
        for i in range(total):
            piece = path.parent / f"{path.stem} — часть {i + 1} из {total}.part"
            piece.write_bytes(fh.read(PIECE))
            res = tg_upload("sendDocument", chat, "document", piece, silent=True)
            fids.append(res["document"]["file_id"])
            piece.unlink()
    return wav_link(fids, path.name, size)


def is_allowed(user):
    if not ALLOWED:
        return True
    return (str(user.get("username", "")).lower() in ALLOWED) or (str(user.get("id")) in ALLOWED)


# ------------------------------------------------------------------ диалог

def items_of(msg):
    """Files or links in a message → list of items {kind, name, size, msg, file_id|url}."""
    out = []
    wad = msg.get("web_app_data")
    if wad:  # большой файл, загруженный кнопкой «📦 Большой файл»
        try:
            d = json.loads(wad.get("data") or "{}")
            name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(d["n"]))[:150] or "upload.bin"
            ext = Path(name).suffix.lower()
            kind = "archive" if ext in ARCHIVE_EXT else ("audio" if ext in AUDIO_EXT else "other")
            out.append({"kind": kind, "name": name, "size": int(d["s"]), "msg": msg["message_id"],
                        "manifest": str(d["f"]), "manifest_mid": int(d["m"]), "chat": msg["chat"]["id"],
                        "ref": bool(d.get("r"))})
        except (ValueError, KeyError, TypeError):
            out.append({"kind": "other", "name": "данные из кнопки"})
    for key in ("document", "audio"):
        f = msg.get(key)
        if f:
            name = f.get("file_name") or f"{key}_{msg['message_id']}.mp3"
            ext = Path(name).suffix.lower()
            kind = "archive" if ext in ARCHIVE_EXT else ("audio" if ext in AUDIO_EXT or key == "audio" else "other")
            out.append({"kind": kind, "name": name, "size": f.get("file_size", 0),
                        "msg": msg["message_id"], "file_id": f.get("file_id")})
    for url in URL_RE.findall(msg.get("text") or msg.get("caption") or ""):
        url = url.rstrip(").,»")
        if "youtu" in url:
            out.append({"kind": "youtube", "name": url})
        else:
            out.append({"kind": "link", "name": "ссылка", "url": url, "msg": msg["message_id"]})
    return out


def has_bundle(p):  # архив или ссылка = весь комплект дорожек
    return any(s["kind"] in ("archive", "link") for s in p.get("stems", []))


def status_text(p):
    stems = p.get("stems", [])
    if not stems:
        a = "Дорожки: жду (архив, ссылка или файлы)"
    elif has_bundle(p):
        a = "Дорожки: " + ("архив ✅" if any(s["kind"] == "archive" for s in stems) else "ссылка ✅")
    else:
        a = f"Дорожки: {len(stems)} файл(ов) ✅"
    r = p.get("ref")
    b = "Референс: " + (("✅ " + r["name"]) if r else "жду файл")
    return a + "\n" + b


def preset_buttons():
    return [[{"text": name, "callback_data": f"mix|{i}"}] for i, name in enumerate(presets())]


# ------------------------------------------------------------------ правки после прослушивания
TWEAK_PARTS = [  # порядок важен: «хай-хэт» раньше «хай», «808» раньше чисел
    ("snare", ("снейр", "снэр", "снеир", "снер", "малый", "малого", "клэп", "клеп", "клап", "хлоп", "snare", "clap")),
    ("kick", ("бочк", "кик", "kick")),
    ("hats", ("хэт", "хет", "хай-хэт", "хайхэт", "тарелк", "hat")),
    ("bass", ("808", "бас", "саб", "bass", "sub")),
    ("vocals", ("вокал", "голос", "vocal", "чоп")),
    ("other", ("мелоди", "музык", "клавиш", "синт", "пэд", "пед", "гитар", "melod")),
    ("drums", ("барабан", "ударн", "драм", "drums")),
]
TRACKS_WORDS = ("дорожк", "трекаут", "трек-аут", "trackout", "стем", "stems", "раздельн")
PART_RU = {"snare": "снейр", "kick": "бочка", "hats": "хэты", "bass": "808/бас", "vocals": "вокал",
           "other": "мелодия", "drums": "ударные"}
QUIETER = ("тише", "убав", "ниже", "меньше", "потиш", "приглуш", "quiet")
LOUDER = ("громче", "прибав", "выше", "больше", "погромч", "louder")


def parse_tweaks(text):
    """«снейр тише, бочка +1» → {"snare": -2.0, "kick": 1.0}; nothing recognised → {}."""
    out = {}
    for clause in re.split(r"(?<!\d),(?!\d)|[;\n]| и ", text.lower()):
        part = next((k for k, words in TWEAK_PARTS if any(w in clause for w in words)), None)
        if not part:
            continue
        rest = clause.replace("808", " ").replace("−", "-")
        num = re.search(r"([+-]?)\s*(\d+(?:[.,]\d+)?)", rest)
        sign = -1 if any(w in rest for w in QUIETER) else (1 if any(w in rest for w in LOUDER) else 0)
        if num and num.group(1):
            db = float(num.group(2).replace(",", ".")) * (-1 if num.group(1) == "-" else 1)
        elif sign and num:
            db = sign * float(num.group(2).replace(",", "."))
        elif sign:
            # «тише» без цифры = фейдер −3 дБ до сведения; компрессия ударных съедает часть, на слух выходит ~−2
            db = sign * (1.5 if any(w in rest for w in ("чуть", "немного", "слегка", "капельку")) else
                         5.0 if any(w in rest for w in ("сильно", "намного", "гораздо", "очень")) else 3.0)
        else:
            continue
        out[part] = round(out.get(part, 0.0) + max(-12.0, min(12.0, db)), 1)
    return {k: v for k, v in out.items() if v}


FX_WORDS = ("ревер", "реверб", "влажн", "мокр", "простран", "суше", "сух", "дилэ", "дилей", "дилай", "delay",
            "эхо", "грязн", "перегру", "сатур", "жирн", "сочн", "плёнк", "пленк", "теплее", "чище", "злее")


def parse_fx(text):
    """Effect requests: «808 грязнее», «ударные чище», «мелодия влажнее», «без ревера», «дилэй на мелодию»,
    «убери дилэй». Returns (changes, the rest of the text for parse_tweaks)."""
    fx, rest = {}, []
    for clause in re.split(r"(?<!\d),(?!\d)|[;\n]| и ", text.lower()):
        if not any(w in clause for w in FX_WORDS):
            rest.append(clause)
            continue
        neg = any(w in clause for w in ("убер", "без ", "убрать", "не надо", "выключ", "отключ"))
        if any(w in clause for w in ("дилэ", "дилей", "дилай", "delay", "эхо")):
            g = "vocals" if any(w in clause for w in ("вокал", "голос", "чоп")) else "other"
            fx.setdefault("delay", {})[g] = not neg
        elif any(w in clause for w in ("ревер", "реверб", "влажн", "мокр", "простран", "суше", "сух")):
            if neg:
                fx["wet"] = -60.0
            else:
                less = any(w in clause for w in ("суше", "сух", "меньше", "убав", "тише"))
                fx["wet"] = fx.get("wet", 0.0) + (-3.0 if less else 3.0)
        elif any(w in clause for w in ("808", "бас", "саб")):
            cleaner = neg or "чище" in clause
            fx["sat808"] = fx.get("sat808", 0.0) + (-3.0 if cleaner else 3.0)
        elif any(w in clause for w in ("ударн", "барабан", "драм", "бочк", "снейр", "хэт")):
            cleaner = neg or "чище" in clause
            fx["tape"] = round(fx.get("tape", 0.0) + (-0.15 if cleaner else 0.15), 2)
        else:
            rest.append(clause)
    return fx, ", ".join(rest)


def merge_fx(old, new):
    out = {k: v for k, v in (old or {}).items()}
    for k in ("sat808", "tape", "wet"):
        if k in new:
            out[k] = -60.0 if (k == "wet" and new[k] <= -30) else round(out.get(k, 0.0) + new[k], 2)
            if k == "wet" and new[k] > 0 and old and old.get("wet", 0) <= -30:
                out[k] = new[k]  # «без ревера», потом «влажнее» — начинаем заново
    if "delay" in new:
        d = set((old or {}).get("delay", []))
        for g, on in new["delay"].items():
            (d.add if on else d.discard)(g)
        out["delay"] = sorted(d)
    return {k: v for k, v in out.items() if v not in (0, 0.0, [], None)}


def fmt_fx(f):
    said = []
    if f.get("sat808"):
        said.append("808 " + ("грязнее" if f["sat808"] > 0 else "чище") + f" ({f['sat808']:+g} дБ перегруза)")
    if f.get("tape"):
        said.append("ударные " + ("грязнее" if f["tape"] > 0 else "чище") + f" ({f['tape'] * 100:+.0f}% плёнки)")
    if f.get("wet"):
        said.append("без ревера" if f["wet"] <= -30 else ("мелодия " + ("влажнее" if f["wet"] > 0 else "суше")
                                                          + f" ({f['wet']:+g} дБ ревера)"))
    if "delay" in f:
        ru = {"other": "мелодию", "vocals": "вокал"}
        d = f["delay"] if isinstance(f["delay"], dict) else {g: True for g in f["delay"]}
        on, off = [ru[g] for g, v in d.items() if v], [ru[g] for g, v in d.items() if not v]
        if on:
            said.append("дилэй на " + " и ".join(on))
        if off or not d:
            said.append("без дилэя" + (" на " + " и ".join(off) if off else ""))
    return ", ".join(said).replace("-", "−")


def fmt_gains(g):
    return ", ".join(f"{PART_RU.get(k, k)} {v:+g} дБ".replace("-", "−") for k, v in g.items())


def handle_message(st, msg):
    chat = msg["chat"]["id"]
    text = (msg.get("text") or msg.get("caption") or "").strip()
    low = text.lower()
    p = st.setdefault("pending", {})
    if low in ("/start", "/help", "помощь"):
        say(chat, HELP)
        offer_upload_button(st, chat, f"Кнопка «{BIG_BUTTON}» — внизу экрана.")
        return None
    if UPLOAD_URL and st.get("kb", {}).get(str(chat)) != UPLOAD_URL:
        offer_upload_button(st, chat)
    if low in ("отмена", "/cancel"):
        for it in p.get("stems", []) + [p.get("ref") or {}]:
            if it.get("manifest"):
                drop_parts(it)
        st["pending"] = {}
        say(chat, "Ок, забыла присланное. Можно начинать заново.")
        return None
    if low == "/queue":
        q = st.get("jobs", [])
        say(chat, "Очередь пуста." if not q else
            "В очереди: " + "; ".join(f"«{j['preset']}»" for j in q))
        return None
    items = items_of(msg)
    km = st.setdefault("kit_mode", {})
    kit_on = time.time() < km.get(str(chat), 0)
    kit_word = bool(KIT_RE.search(low))
    if not items and kit_word and len(low) <= 60:
        km[str(chat)] = int(time.time()) + KIT_WINDOW
        say(chat, "🥁 Принимаю киты ударных: присылай архивы (zip/rar/7z), ссылки на Яндекс Диск / Google Drive "
                  f"или отдельные звуки — сводить не буду, распакую и сохраню для Claude. Большие — кнопкой «{BIG_BUTTON}». "
                  "Закончишь — напиши «стоп».")
        return None
    if not items and kit_on and low in KIT_STOP:
        km.pop(str(chat), None)
        say(chat, "Ок, киты больше не принимаю — дальше снова свожу.")
        return None
    if items and (kit_word or kit_on or any(it.get("kit") for it in items)):
        took, skipped = [], []
        for it in items:
            if it["kind"] in ("archive", "link", "audio"):
                st.setdefault("kits", []).append(dict(it, chat=chat, t=int(time.time())))
                took.append(it["name"])
            else:
                skipped.append(it["name"])
                if it.get("manifest"):
                    drop_parts(it)
        if kit_on:
            km[str(chat)] = int(time.time()) + KIT_WINDOW  # продлеваем, пока кидают
        if took:
            say(chat, "🥁 В киты: " + ", ".join(f"«{n}»" for n in took) + ". Распакую и сохраню через пару минут, "
                      "потом напишу, сколько каких звуков.", reply_to=msg["message_id"])
        if skipped:
            say(chat, "Не аудио и не архив, пропускаю: " + ", ".join(f"«{n}»" for n in skipped))
        return None
    if not items:
        fxs, rest = parse_fx(text) if text else ({}, "")
        tweaks = parse_tweaks(rest) if rest else {}
        want_tracks = (any(w in low for w in TRACKS_WORDS)  # «сейчас пришлю дорожки» — это не просьба
                       and not any(w in low for w in ("пришлю", "скину", "отправлю", "кидаю", "закину", "загружу")))
        last = st.get("last", {}).get(str(chat))
        if want_tracks and last:
            gains = dict(last.get("gains", {}))
            for k, v in tweaks.items():
                gains[k] = round(gains.get(k, 0.0) + v, 1)
            gains = {k: v for k, v in gains.items() if v}
            st.setdefault("jobs", []).append(dict(last, gains=gains, fx=merge_fx(last.get("fx"), fxs),
                                                  t=int(time.time()), export=True, send_masters=bool(tweaks or fxs)))
            say(chat, f"📦 Готовлю последний бит («{last['preset']}») по дорожкам — каждая с той же обработкой, "
                      "без мастеринга, WAV 24 бит, одним архивом."
                      + (f"\nС правками: {fmt_gains(gains)}." if gains else "")
                      + (f"\nЭффекты: {fmt_fx(merge_fx(last.get('fx'), fxs))}." if fxs else "")
                      + ("\nМастеры с новыми правками тоже пришлю." if (tweaks or fxs) else "")
                      + "\nМинут через 10–20.")
            return None
        if want_tracks:
            say(chat, "Дорожки готовлю для последнего сведённого бита, а его у меня пока нет — пришли дорожки и референс.")
            return None
        if (tweaks or fxs) and last:
            gains = dict(last.get("gains", {}))
            for k, v in tweaks.items():
                gains[k] = round(gains.get(k, 0.0) + v, 1)
            gains = {k: v for k, v in gains.items() if v}
            fx_all = merge_fx(last.get("fx"), fxs)
            job = dict(last, gains=gains, fx=fx_all, t=int(time.time()))
            st.setdefault("jobs", []).append(job)
            now = ", ".join(x for x in (fmt_gains(tweaks), fmt_fx(fxs) if fxs else "") if x)
            total = ", ".join(x for x in (fmt_gains(gains), fmt_fx(fx_all)) if x)
            say(chat, f"🎚 Пересвожу последний бит («{last['preset']}»): {now}."
                      + (f"\nВсего правок к первому варианту: {total}." if total and total != now else
                         "\nДругих правок не остаётся — будет как первый вариант." if not total else "")
                      + "\nПришлю минут через 10–20.")
            return None  # задание уже в очереди; статус «жду дорожки» тут не нужен
        if tweaks or fxs:
            say(chat, "Правки применяются к последнему сведённому биту, а его у меня пока нет — пришли дорожки и референс.")
        elif text:
            say(chat, "Пришли дорожки и референс файлами или ссылками. /help — подробнее.")
        return None
    marked_ref = any(w in low for w in REF_WORDS)
    p["chat"] = chat
    for it in items:
        if it["kind"] == "youtube":
            say(chat, "С YouTube скачать не могу — нужен файл (или ссылка на Яндекс Диск / Google Drive).")
            continue
        if it["kind"] == "other":
            say(chat, f"«{it['name']}» — не аудио и не архив, пропускаю.", reply_to=msg["message_id"])
            if it.get("manifest"):
                drop_parts(it)
            continue
        if it.get("file_id") and it["size"] > BOTAPI_DOWNLOAD and not MTPROTO:
            if UPLOAD_URL:
                say(chat, f"«{it['name']}» больше 20 МБ — так Telegram боту не отдаёт. Нажми «{BIG_BUTTON}» "
                          "внизу экрана и выбери этот же файл (или пришли ссылку на Яндекс Диск / Google Drive).",
                    keyboard=upload_keyboard(chat))
            else:
                say(chat, f"«{it['name']}» больше 20 МБ — так Telegram боту не отдаёт. Загрузи на Яндекс Диск "
                          "или Google Drive и пришли ссылку.", reply_to=msg["message_id"])
            continue
        is_ref = marked_ref or it.get("ref") or any(w in it["name"].lower() for w in REF_WORDS)
        if it["kind"] in ("archive", "link") and not is_ref:
            for s in p.get("stems", []):
                if s["kind"] == "archive" and s.get("manifest"):
                    drop_parts(s)  # прислали новый архив вместо старого — куски старого из чата убираем
            p["stems"] = [s for s in p.get("stems", []) if s["kind"] not in ("archive", "link")] + [it]
        elif is_ref:
            p["ref"] = it
            p.pop("ref_guess", None)
        elif has_bundle(p) and not p.get("ref"):
            p["ref"] = it  # комплект дорожек уже есть — одиночный аудиофайл это референс
        elif not p.get("stems") and not p.get("ref"):
            p["ref"] = it  # первый одиночный файл: пока считаем референсом
            p["ref_guess"] = True
        else:
            if p.get("ref_guess") and p.get("ref"):  # пошли отдельные дорожки — угаданный «референс» тоже дорожка
                p.setdefault("stems", []).append(p.pop("ref"))
                p.pop("ref_guess", None)
            p.setdefault("stems", []).append(it)
    return chat


def send_status(st, chat):
    p = st.get("pending", {})
    if p.get("stems") and p.get("ref"):
        say(chat, status_text(p) + "\n\nЧем сводить?", buttons=preset_buttons())
    else:
        hint = ""
        if p.get("stems") and not p.get("ref") and not has_bundle(p):
            hint = "\n(Референс подпиши словом «реф»)"
        say(chat, status_text(p) + hint)


def answer_cb(cb, text):
    try:
        tg("answerCallbackQuery", {"callback_query_id": cb["id"], "text": text}, tries=1)
    except Exception:  # бот проснулся позже, чем Telegram ждёт ответа на кнопку, — не страшно
        pass


def handle_callback(st, cb):
    data = cb.get("data", "")
    chat = cb["message"]["chat"]["id"]
    p = st.get("pending", {})
    if not data.startswith("mix|"):
        return
    names = presets()
    try:
        preset = names[int(data.split("|")[1])]
    except (ValueError, IndexError):
        preset = names[0]
    if not (p.get("stems") and p.get("ref")):
        if any(j["chat"] == chat for j in st.get("jobs", [])):
            answer_cb(cb, "Уже свожу")
            return  # второе нажатие той же кнопки
        answer_cb(cb, "Сначала пришли дорожки и референс")
        say(chat, "Сначала пришли дорожки и референс.")
        return
    job = {"stems": p["stems"], "ref": p["ref"], "chat": chat, "preset": preset, "t": int(time.time())}
    st.setdefault("jobs", []).append(job)
    st["pending"] = {}
    n = len(st["jobs"])
    answer_cb(cb, f"Свожу: {preset}")
    say(chat, f"Принято: «{preset}». " + ("Начинаю" if n == 1 else f"В очереди {n}-й") +
        " — пришлю примерно через 10–20 минут.")


def poll():
    """Read all new updates, answer, queue jobs. Writes jobs=true/false for the workflow."""
    st = load_state()
    ups = tg("getUpdates", {"offset": st.get("offset", 0), "timeout": 0,
                            "allowed_updates": ["message", "callback_query"]})
    need_status = set()
    for u in ups:
        st["offset"] = u["update_id"] + 1
        try:
            if "message" in u:
                m = u["message"]
                if is_allowed(m.get("from", {})):
                    c = handle_message(st, m)
                    if c:
                        need_status.add(c)
                else:  # подсказка, что вписать в TG_ALLOWED (видит только сам написавший)
                    fr = m.get("from", {})
                    say(m["chat"]["id"], "Этот бот приватный. Если это твой бот — впиши в секрет TG_ALLOWED "
                        f"свой ник «{fr.get('username') or '(ника нет)'}» или id {fr.get('id')}.")
            elif "callback_query" in u:
                cb = u["callback_query"]
                if is_allowed(cb.get("from", {})):
                    handle_callback(st, cb)
        except Exception as e:
            log(f"update {u.get('update_id')}: {type(e).__name__}: {e}")
    for c in need_status:
        send_status(st, c)
    if ups:  # подтверждаем, чтобы будильник Cloudflare не будил бота повторно
        tg("getUpdates", {"offset": st["offset"], "timeout": 0, "limit": 1})
    save_state(st)
    has = bool(st.get("jobs"))
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as fh:
            fh.write(f"jobs={'true' if has else 'false'}\n")
            fh.write(f"kits={'true' if st.get('kits') else 'false'}\n")
    log(f"updates: {len(ups)}, jobs: {len(st.get('jobs', []))}")
    return has


# ------------------------------------------------------------------ скачивание

def _filename_from(resp, fallback):
    cd = resp.headers.get("Content-Disposition", "")
    m = re.search(r"filename\*=UTF-8''([^;]+)", cd) or re.search(r'filename="?([^";]+)"?', cd)
    return urllib.parse.unquote(m.group(1)) if m else fallback


def _stream(url, dest_dir, name=None):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=600) as r:
        if "text/html" in r.headers.get("Content-Type", ""):
            raise RuntimeError("по ссылке открывается страница, а не файл — открой доступ «всем, у кого есть ссылка»")
        fname = re.sub(r'[\\/:*?"<>|]', "_", name or _filename_from(r, "download.bin"))
        path = Path(dest_dir) / fname
        with open(path, "wb") as fh:
            shutil.copyfileobj(r, fh, 1024 * 1024)
    return path


def download_link(url, dest_dir):
    if "disk.yandex" in url or "yadi.sk" in url:
        q = urllib.parse.urlencode({"public_key": url})
        with urllib.request.urlopen(urllib.request.Request(
                f"https://cloud-api.yandex.net/v1/disk/public/resources?{q}&limit=1", headers=UA), timeout=60) as r:
            meta = json.loads(r.read().decode("utf-8"))
        name = meta.get("name") or "yandex"
        if meta.get("type") == "dir":
            name += ".zip"  # публичная папка скачивается одним zip
        with urllib.request.urlopen(urllib.request.Request(
                f"https://cloud-api.yandex.net/v1/disk/public/resources/download?{q}", headers=UA), timeout=60) as r:
            href = json.loads(r.read().decode("utf-8"))["href"]
        return _stream(href, dest_dir, name)
    if "google." in url:
        if "/folders/" in url:
            raise RuntimeError("папку Google Drive скачать не могу — заархивируй дорожки в zip и пришли ссылку на файл")
        m = re.search(r"/d/([\w-]{20,})", url) or re.search(r"[?&]id=([\w-]{20,})", url)
        if not m:
            raise RuntimeError("не поняла ссылку Google Drive")
        return _stream(f"https://drive.usercontent.google.com/download?id={m.group(1)}&export=download&confirm=t",
                       dest_dir)
    return _stream(url, dest_dir)  # прямая ссылка на файл


class Transport:
    """How files get in and out.

    Everything up to 20 MB in / 50 MB out goes through the ordinary Bot API. Only a bigger file opens
    an MTProto connection (Telethon, needs TG_API_ID/TG_API_HASH from my.telegram.org) — up to 2 GB
    each way. The connection is opened lazily, so ordinary jobs never log in through MTProto.
    """

    def __init__(self):
        self.client = None

    async def mtproto(self):
        if self.client is not None:
            return self.client
        if not MTPROTO:
            return None
        try:
            from telethon import TelegramClient
            from telethon.sessions import StringSession
            client = TelegramClient(StringSession(), int(os.environ["TG_API_ID"].strip()),
                                    os.environ["TG_API_HASH"].strip())
            await client.start(bot_token=TOKEN)
        except Exception as e:
            log(f"mtproto login failed: {type(e).__name__}")  # без подробностей: лог публичный
            raise RuntimeError("не получилось подключиться к Telegram для больших файлов — проверь секреты "
                               "TG_API_ID и TG_API_HASH (цифры и код с my.telegram.org)") from None
        self.client = client
        return client

    async def stop(self):
        if self.client:
            await self.client.disconnect()

    async def fetch(self, item, dest_dir):
        if item["kind"] == "link":
            return download_link(item["url"], dest_dir)
        if item.get("manifest"):
            return fetch_parts(item, dest_dir)
        if item.get("size", 0) <= BOTAPI_DOWNLOAD:
            info = tg("getFile", {"file_id": item["file_id"]})
            return _stream(f"{API}/file/bot{TOKEN}/{info['file_path']}", dest_dir, item["name"])
        client = await self.mtproto()
        if client is None:
            raise RuntimeError(f"«{item['name']}» больше 20 МБ — пришли его ссылкой на Яндекс Диск или Google Drive")
        from telethon.tl.functions.messages import GetMessagesRequest
        from telethon.tl.types import InputMessageID
        res = await client(GetMessagesRequest(id=[InputMessageID(item["msg"])]))
        msgs = [m for m in res.messages if getattr(m, "media", None)]
        if not msgs:
            raise RuntimeError(f"не нашла файл «{item['name']}» — пришли заново")
        t0 = time.time()
        got = await client.download_media(msgs[0], file=str(Path(dest_dir) / item["name"]))
        if not got:
            raise RuntimeError(f"«{item['name']}» не скачался — пришли заново")
        got = Path(got)
        log(f"mtproto download: {got.stat().st_size // 2**20} MB in {time.time() - t0:.0f} s")
        return got

    async def send(self, chat, path, caption="", audio=False):
        path = Path(path)
        if path.stat().st_size <= BOTAPI_UPLOAD:
            tg_upload("sendAudio" if audio else "sendDocument", chat, "audio" if audio else "document",
                      path, caption)
            return
        try:
            client = await self.mtproto()
        except RuntimeError:
            client = None
        if client is None:
            raise RuntimeError("too big")
        try:
            await client.send_file(chat, str(path), caption=caption, force_document=not audio)
        except Exception as e:
            log(f"mtproto send failed: {type(e).__name__}")
            raise RuntimeError("too big") from None


# ------------------------------------------------------------------ сведение

def unpack(path, dest):
    dest.mkdir(parents=True, exist_ok=True)
    with open(path, "rb") as fh:
        is_zip = fh.read(4) == b"PK\x03\x04"
    if is_zip:
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                name = info.filename
                if not info.flag_bits & 0x800:  # кириллица в zip, сделанных в Windows
                    try:
                        name = name.encode("cp437").decode("cp866")
                    except Exception:
                        pass
                target = (dest / name).resolve()
                if not str(target).startswith(str(dest.resolve())):
                    continue  # защита от путей вида ../
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
        return
    # RAR5 из WinRAR: unar иногда спотыкается на больших файлах, bsdtar (libarchive) справляется
    tries = [["bsdtar", "-xf", str(path), "-C", str(dest)],
             ["7z", "x", "-y", f"-o{dest}", str(path)],
             ["unar", "-q", "-f", "-o", str(dest), str(path)]]
    for cmd in tries:
        if shutil.which(cmd[0]) and subprocess.run(cmd, stdout=subprocess.DEVNULL,
                                                   stderr=subprocess.DEVNULL).returncode == 0:
            return
    raise RuntimeError("не получилось распаковать архив — пришли zip")


def is_archive(path):
    with open(path, "rb") as fh:
        head = fh.read(8)
    return head.startswith(b"PK\x03\x04") or head.startswith(b"Rar!") or head.startswith(b"7z\xbc\xaf")


def collect_stems(root, dest):
    """All audio files from unpacked archives (any sub-folders) into one flat folder."""
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix.lower() in AUDIO_EXT and "__MACOSX" not in p.parts:
            target = dest / p.name
            if target.exists():
                target = dest / f"{p.parent.name}_{p.name}"
            shutil.move(str(p), target)
            n += 1
    return n


def kit_category(rel):
    """Instrument of a drum sample from its file name, then its folder names."""
    parts = [p.lower() for p in Path(rel).with_suffix("").parts]
    for part in reversed(parts):  # имя файла важнее папки
        toks = [t for t in re.split(r"[^a-zа-яё0-9]+", part) if t]
        for cat, words in KIT_CATS:
            for w in words:
                if (len(w) <= 3 and w in toks) or (len(w) > 3 and w in part):
                    return cat
    return "other"


def _slug(name):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(" .") or "kit"
    return name[:80]


def _git(repo_dir, *args, check=True):
    auth = "AUTHORIZATION: basic " + __import__("base64").b64encode(
        f"x-access-token:{os.environ.get('KITS_TOKEN', '').strip()}".encode()).decode()
    r = subprocess.run(["git", "-c", f"http.extraheader={auth}", *args], cwd=repo_dir,
                       capture_output=True, text=True)
    if check and r.returncode != 0:
        log(f"git {args[0]} failed ({r.returncode})")  # без подробностей: лог публичный
        raise RuntimeError(f"git {args[0]}: не получилось — проверь секрет KITS_TOKEN (доступ Contents: Read and write "
                           f"к репозиторию {KITS_REPO})")
    return r


async def save_kits():
    """Kit archives from the chat → unpacked audio in the private repo KITS_REPO (kits/<name>/…), index.json."""
    st = load_state()
    kits = st.get("kits", [])
    if not kits:
        return
    if not os.environ.get("KITS_TOKEN", "").strip():
        if not st.get("kits_warned"):
            say(kits[0]["chat"], "🥁 Киты получила, но сохранить их некуда: нет секрета KITS_TOKEN. Создай приватный "
                                 f"репозиторий {KITS_REPO.split('/')[-1]} и токен с доступом Contents: Read and write к нему, "
                                 "добавь его в секреты репозитория finish_track_farta под именем KITS_TOKEN. Присланное "
                                 "не потеряется — сохраню, как только секрет появится.")
            st["kits_warned"] = True
            save_state(st)
        return
    repo = WORK / "kits_repo"
    if repo.exists():
        shutil.rmtree(repo)
    WORK.mkdir(parents=True, exist_ok=True)
    url = KITS_REPO if ("://" in KITS_REPO or KITS_REPO.startswith("/")) else f"https://github.com/{KITS_REPO}.git"
    _git(WORK, "clone", "-q", "--depth", "1", url, str(repo))
    if _git(repo, "rev-parse", "--verify", "HEAD", check=False).returncode != 0:
        _git(repo, "checkout", "-q", "-b", "main")
    _git(repo, "config", "user.name", "mix-bot")
    _git(repo, "config", "user.email", "mix-bot@users.noreply.github.com")
    idx_path = repo / "index.json"
    index = json.loads(idx_path.read_text(encoding="utf-8")) if idx_path.exists() else {"kits": []}
    tr = Transport()
    try:
        while kits:
            item = kits[0]
            chat = item["chat"]
            jd = WORK / f"kit_{item['t']}"
            if jd.exists():
                shutil.rmtree(jd)
            jd.mkdir(parents=True)
            try:
                f = await tr.fetch(item, jd)
                name = _slug(Path(f.name).stem if f.suffix.lower() in ARCHIVE_EXT or is_archive(f) else "отдельные звуки")
                src = jd / "x"
                if is_archive(f):
                    unpack(f, src)
                    f.unlink()
                else:
                    src.mkdir()
                    shutil.move(str(f), src / f.name)
                kids = [c for c in src.iterdir() if c.name != "__MACOSX"]
                while len(kids) == 1 and kids[0].is_dir():  # архив = одна папка с китом — без лишнего уровня
                    src = kids[0]
                    kids = [c for c in src.iterdir() if c.name != "__MACOSX"]
                dest_name, n = name, 2
                while (repo / "kits" / dest_name).exists() and name != "отдельные звуки":
                    dest_name, n = f"{name} ({n})", n + 1
                dest = repo / "kits" / dest_name
                counts, files, big = {}, [], 0
                for p in sorted(src.rglob("*")):
                    if not p.is_file() or p.suffix.lower() not in AUDIO_EXT or "__MACOSX" in p.parts or p.name.startswith("._"):
                        continue
                    if p.stat().st_size > GIT_FILE_MAX:
                        big += 1
                        continue
                    rel = p.relative_to(src)
                    cat = kit_category(rel)
                    target = dest / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(p), target)
                    counts[cat] = counts.get(cat, 0) + 1
                    files.append({"path": str(target.relative_to(repo)), "cat": cat})
                if not files:
                    raise RuntimeError("в архиве нет звуков (wav/mp3/flac/aif)")
                old = next((k for k in index["kits"] if k["name"] == dest_name), None)
                if old:  # «отдельные звуки» копятся в одной папке
                    for c, v in old.get("counts", {}).items():
                        counts[c] = counts.get(c, 0) + v
                    seen = {x["path"] for x in files}
                    files = [x for x in old.get("files", []) if x["path"] not in seen] + files
                index["kits"] = [k for k in index["kits"] if k["name"] != dest_name] + [
                    {"name": dest_name, "added": time.strftime("%Y-%m-%d"), "counts": counts, "files": files}]
                idx_path.write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
                _git(repo, "add", "-A")
                _git(repo, "commit", "-q", "-m", f"кит: {dest_name} ({len(files)} звуков)")
                _git(repo, "push", "-q", "origin", "HEAD:main")
                said = " · ".join(f"{KIT_RU.get(c, c)} {counts[c]}" for c in
                                  [c for c, _ in KIT_CATS] + ["other"] if counts.get(c))
                say(chat, f"✅ Кит «{dest_name}» сохранён: {len(files)} звуков — {said}."
                          + (f"\nПропустила {big} файл(ов) больше 95 МБ (GitHub такие не принимает)." if big else "")
                          + "\nClaude будет брать звуки отсюда.")
            except Exception as e:
                log(f"kit failed: {type(e).__name__}")
                say(chat, f"❌ Кит «{item.get('name', '?')}» не сохранился: {e}")
                _git(repo, "reset", "-q", "--hard", check=False)
            finally:
                shutil.rmtree(jd, ignore_errors=True)
                if item.get("manifest"):
                    drop_parts(item)
                st = load_state()
                st["kits"] = st.get("kits", [])[1:]
                st.pop("kits_warned", None)
                save_state(st)
                kits = st["kits"]
    finally:
        await tr.stop()


def summary_from_report(report_md, preset):
    txt = report_md.read_text(encoding="utf-8")
    m = re.search(r"## Что было не так.*?\n(.*?)\n## ", txt, re.S)
    wrong = (m.group(1).strip() if m else "").splitlines()[:8]
    rows = [ln for ln in txt.splitlines() if ln.startswith(("| Мастер:", "| Референс", "| Твой бит"))]
    out = [f"Готово — «{preset}».", ""]
    if wrong:
        out += ["Что было не так:"] + wrong + [""]
    if rows:
        out.append("Громкость (LUFS): " + "; ".join(
            f"{r.split('|')[1].strip()} {r.split('|')[2].strip()}" for r in rows))
    return "\n".join(out)


def fx_summary(out):
    """What the effects did, from mix_decisions.json."""
    try:
        d = json.loads((out / "mix_decisions.json").read_text(encoding="utf-8"))
    except Exception:
        return ""
    lines = []
    s = d.get("saturation_808") or {}
    if s.get("drive_db"):
        lines.append(f"808 — сатурация {s['drive_db']:g} дБ (стало слышнее в телефоне)")
    elif s.get("ref_harmonics_db") is not None:
        lines.append("808 — сатурация не нужна (гармоник уже не меньше, чем у рефа)")
    t = d.get("drum_tape") or {}
    if t.get("mix"):
        lines.append(f"ударные — «плёнка» {t['mix']:.0%}")
    r = d.get("reverb") or {}
    if r.get("wet_db") is not None:
        lines.append(f"мелодия — ревер {r['wet_db']:+.0f} дБ".replace("-", "−"))
    elif r:
        lines.append("мелодия — ревер не нужен (у рефа не «мокрее»)")
    dl = d.get("delay") or {}
    if dl.get("groups"):
        lines.append("дилэй на " + " и ".join({"other": "мелодию", "vocals": "вокал"}.get(g, g)
                                              for g in dl["groups"]) + f" ({dl.get('bpm', 0):.0f} BPM)")
    return ("\nЭффекты: " + "; ".join(lines)) if lines else ""


def ffmpeg(src, dest, *args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), *args, str(dest)], check=True)
    return dest


LINK_MAX = 23 * PIECE  # одна ссылка — до 23 кусков: у бесплатного воркера лимит 50 запросов на скачивание


async def send_tracks(chat, job, out, jd):
    """«дорожки»: every track of the beat, processed as in the mix, no mastering — zip (or several)."""
    wavs = sorted((out / "tracks").glob("*.wav"))
    if not wavs:
        say(chat, "Дорожки не получились — напиши Claude.")
        return
    base = re.sub(r'[\\/:*?"<>|]', "_", Path(job["stems"][0]["name"]).stem)[:60] or "бит"
    # сжатый размер каждой дорожки (тишина в дорожках жмётся почти в ноль), потом раскладываем по архивам
    sizes = {}
    for w in wavs:
        tmp = jd / "_one.zip"
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
            zf.write(w, w.name)
        sizes[w] = tmp.stat().st_size
        tmp.unlink()
    packs, cur, cur_size = [], [], 0
    for w in wavs:
        if cur and cur_size + sizes[w] > LINK_MAX - 2_000_000:
            packs.append(cur)
            cur, cur_size = [], 0
        cur.append(w)
        cur_size += sizes[w]
    packs.append(cur)
    zips = []
    for i, pack in enumerate(packs):
        z = jd / (f"{base} — дорожки.zip" if len(packs) == 1 else f"{base} — дорожки ({i + 1} из {len(packs)}).zip")
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
            for w in pack:
                zf.write(w, w.name)
        zips.append(z)
    note = (f"Дорожки: {len(wavs)} шт., WAV 24 бит, без мастеринга — вместе дают ровно это сведение."
            + (f" Правки учтены: {fmt_gains(job['gains'])}." if job.get("gains") else ""))
    if len(zips) == 1 and zips[0].stat().st_size <= BOTAPI_UPLOAD:
        tg_upload("sendDocument", chat, "document", zips[0], note[:1000])
        return
    if not worker_base():
        say(chat, "Архив дорожек больше 50 МБ, а ссылки на скачивание не настроены — напиши Claude.")
        return
    links = [(z, send_in_pieces(chat, z)) for z in zips]
    text = (note + "\n\nАрхив большой, поэтому — по кнопке" + ("ам" if len(links) > 1 else "") + ". Ссылку можно "
            "переслать артисту — скачается так же. Куски «часть … из …» выше нужны для ссылки, не удаляй их.")
    if not say(chat, text, buttons=[[{"text": f"⬇️ {z.name} ({z.stat().st_size / 1e6:.0f} МБ)", "url": u}]
                                    for z, u in links]):
        say(chat, text + "\n\n" + "\n\n".join(u for _, u in links))


async def do_job(tr, job, idx):
    chat = job["chat"]
    jd = WORK / f"job{idx}_{job['t']}"
    if jd.exists():
        shutil.rmtree(jd)
    raw, stems = jd / "raw", jd / "stems"
    raw.mkdir(parents=True)
    big = sum(s.get("size", 0) for s in job["stems"] + [job["ref"]] if s.get("file_id") or s.get("manifest"))
    say(chat, f"⏳ Скачиваю дорожки и референс… («{job['preset']}»)" +
        (f" — {big / 2**20:.0f} МБ, это займёт пару минут" if big > BOTAPI_DOWNLOAD else ""))
    for i, s in enumerate(job["stems"]):
        d = raw / f"s{i}"
        d.mkdir()
        f = await tr.fetch(s, d)
        if is_archive(f):
            unpack(f, d / "x")
            f.unlink()
    n = collect_stems(raw, stems)
    if n == 0:
        raise RuntimeError("не нашла в присланном аудиофайлов (wav/mp3/flac)")
    refdir = jd / "ref"
    refdir.mkdir()
    ref = await tr.fetch(job["ref"], refdir)
    if is_archive(ref):
        unpack(ref, refdir / "x")
        found = [p for p in (refdir / "x").rglob("*") if p.suffix.lower() in AUDIO_EXT]
        if not found:
            raise RuntimeError("в референсе нет аудио")
        ref = found[0]
    say(chat, f"🎛 Свожу {n} дорожек по пресету «{job['preset']}»… (обычно 5–15 минут)")
    out = jd / "out"
    cmd = [sys.executable, str(BEATMIX / "run.py"), "--stems", str(stems), "--ref", str(ref),
           "--out", str(out), "--preset", job["preset"]]
    for k, v in job.get("gains", {}).items():
        cmd += ["--gain", f"{k}={v}"]
    if job.get("export"):
        cmd.append("--export-tracks")
    f = job.get("fx", {})
    for k in ("sat808", "tape", "wet"):
        if f.get(k):
            cmd += [f"--{k}", str(f[k])]
    for g in f.get("delay", []):
        cmd += ["--delay", g]
    r = subprocess.run(cmd, capture_output=True, text=True)
    log(f"beatmix exit code {r.returncode}")  # подробностей в лог не пишем: репозиторий публичный
    if r.returncode != 0:
        tail = (r.stderr.strip().splitlines() or ["неизвестная ошибка"])[-1]
        names = sorted(f.name for f in stems.iterdir())
        logf = jd / "лог ошибки.txt"
        logf.write_text("Файлы дорожек (%d): %s\nРеференс: %s\nПресет: %s\n\n--- вывод ---\n%s\n\n--- ошибка ---\n%s\n" % (
            len(names), ", ".join(names), ref.name, job["preset"], r.stdout[-6000:], r.stderr[-6000:]), encoding="utf-8")
        try:
            await tr.send(chat, logf, "лог ошибки — перешли его Claude")
        except Exception:
            pass
        raise RuntimeError(f"сведение упало: {tail[:300]}")
    if job.get("export"):
        await send_tracks(chat, job, out, jd)
        if not job.get("send_masters"):
            shutil.rmtree(jd, ignore_errors=True)
            return
    masters = sorted(out.glob("master *.wav"))
    rep = out / "report.md"
    summary = summary_from_report(rep, job["preset"])
    if job.get("gains"):
        summary += f"\nТвои правки: {fmt_gains(job['gains'])}"
    summary += fx_summary(out)
    if masters:
        try:
            import soundfile
            dur = soundfile.info(str(masters[0])).duration
            log(f"master: {dur:.0f} s, {masters[0].stat().st_size / 1e6:.0f} MB")
            summary += f"\nДлина: {int(dur // 60)}:{int(dur % 60):02d}" + (
                " — длинновато для бита, проверь экспорт из FL (нет ли лишнего в конце проекта)" if dur > 600 else "")
        except Exception as e:
            log(f"duration: {type(e).__name__}")
    say(chat, summary)
    for w in masters:
        a = ffmpeg(w, out / (w.stem + ".mp3"), "-b:a", "320k")
        try:
            await tr.send(chat, a, f"{w.stem} — послушать", audio=True)
        except RuntimeError as e:
            log(f"mp3 send: {e}")
    # Telegram пускает от бота файлы до 50 МБ: WAV 24 бит — это примерно 3 минуты.
    # Длиннее — WAV целиком по ссылке (куски в чате + склейка на воркере); если воркер старый —
    # FLAC 24 бит (без потерь, FL открывает), ещё длиннее — FLAC 16 бит.
    links, big = [], [w for w in masters if w.stat().st_size > BOTAPI_UPLOAD and not MTPROTO]
    if big and worker_base():
        for w in big:
            try:
                links.append((w, send_in_pieces(chat, w)))
            except Exception as e:
                log(f"pieces: {type(e).__name__}: {e}")
        if links:
            text = ("⬇️ Мастеры WAV целиком — по кнопкам (откроется скачивание). Куски «часть … из …» выше "
                    "нужны для этих ссылок — не удаляй их.")
            if not say(chat, text, buttons=[[{"text": f"⬇️ {w.name} ({w.stat().st_size / 1e6:.0f} МБ)", "url": url}]
                                            for w, url in links]):
                say(chat, text.replace("по кнопкам", "по ссылкам") + "\n\n" +
                    "\n\n".join(f"{w.name}:\n{url}" for w, url in links))
    for w in masters:
        if any(w == lw for lw, _ in links):
            continue
        variants = [(lambda w=w: w, "WAV 24 бит"),
                    (lambda w=w: ffmpeg(w, out / (w.stem + ".flac")),
                     "FLAC 24 бит — без потерь, WAV не пролез в лимит Telegram 50 МБ"),
                    (lambda w=w: ffmpeg(w, out / (w.stem + " 16bit.flac"), "-af", "aresample=osf=s16:dither_method=triangular",
                                        "-sample_fmt", "s16"),
                     "FLAC 16 бит — 24-битный не пролез в лимит Telegram 50 МБ")]
        for make, what in variants:
            try:
                f = make()
                await tr.send(chat, f, f"{w.stem} — {what}")
                break
            except RuntimeError as e:
                if str(e) != "too big":
                    log(f"send master: {e}")
                    say(chat, f"«{w.name}» не отправился: {e}")
                    break
        else:
            say(chat, f"«{w.name}» не влезает в лимит Telegram 50 МБ даже во FLAC 16 бит — напиши Claude.")
    try:
        await tr.send(chat, rep, "полный отчёт")
    except RuntimeError as e:
        log(f"report send: {e}")
    shutil.rmtree(jd, ignore_errors=True)


async def run_all():
    tr = Transport()
    t0 = time.time()
    try:
        while time.time() - t0 < TIME_BUDGET:
            st = load_state()
            jobs = st.get("jobs", [])
            if not jobs:
                if not poll():  # пока сводили, могли прислать ещё
                    break
                continue
            job = jobs[0]
            ok = False
            try:
                await do_job(tr, job, 0)
                ok = True
            except Exception as e:
                log(f"job failed: {type(e).__name__}")
                say(job["chat"], f"❌ Не получилось: {e}\nПришли ещё раз или напиши Claude.")
            st = load_state()
            st["jobs"] = st.get("jobs", [])[1:]
            last = st.setdefault("last", {})
            prev = last.get(str(job["chat"]))
            keep, drop = (job, prev) if ok else (prev, job)
            keep_ids = {i.get("manifest") for i in ((keep or {}).get("stems", []) + [(keep or {}).get("ref") or {}])}
            for it in ((drop or {}).get("stems", []) + [(drop or {}).get("ref") or {}]):
                if it.get("manifest") and it["manifest"] not in keep_ids:
                    drop_parts(it)  # кусков, которые больше не нужны, в чате не держим
            if ok:
                last[str(job["chat"])] = {k: v for k, v in job.items() if k not in ("t", "export", "send_masters")}
            save_state(st)
    finally:
        await tr.stop()


def main(argv):
    if not TOKEN:
        raise SystemExit("Нет секрета TG_TOKEN")
    cmd = argv[1] if len(argv) > 1 else "poll"
    if cmd == "poll":
        poll()
    elif cmd == "run":
        asyncio.run(run_all())
    elif cmd == "kits":
        asyncio.run(save_kits())
    else:
        raise SystemExit("bot.py poll | run | kits")


if __name__ == "__main__":
    main(sys.argv)
