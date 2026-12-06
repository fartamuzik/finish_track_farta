"""Telegram-бот «Сведение»: присылаешь дорожки бита и референс, выбираешь пресет — получаешь мастеры.

Работает в GitHub Actions (как клип-бот):
  python bot.py poll   — читает новые сообщения, отвечает, ставит задания в очередь (без тяжёлых библиотек)
  python bot.py run    — сводит и мастерит всё из очереди, присылает результат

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
ARCHIVE_EXT = (".zip", ".rar", ".7z")
AUDIO_EXT = (".wav", ".mp3", ".flac", ".aif", ".aiff", ".ogg", ".m4a")
REF_WORDS = ("реф", "ref", "оригинал", "original")
URL_RE = re.compile(r"https?://\S+")
BOTAPI_DOWNLOAD = 20 * 1024 * 1024
BOTAPI_UPLOAD = 49 * 1024 * 1024
TIME_BUDGET = 50 * 60  # секунд на один запуск (лимит задания в workflow — 60 минут)
UA = {"User-Agent": "Mozilla/5.0 (beat-mix-bot)"}

HELP = (
    "Привет! Я свожу и мастерю биты.\n\n"
    "1) Пришли дорожки: архивом (zip/rar/7z — выгрузка FL «Split mixer tracks») или отдельными файлами. "
    "Большой архив — ссылкой на Яндекс Диск или Google Drive (доступ «всем, у кого есть ссылка»).\n"
    "2) Пришли референс одним аудиофайлом (или ссылкой с подписью «реф»). Если дорожки идут отдельными "
    "файлами — подпиши референс словом «реф» (для перебива можно «оригинал»).\n"
    "3) Нажми пресет — «КБ Биты» или «Перебив». Минут через 10–20 пришлю mp3 послушать, WAV-мастеры "
    "и коротко, что было не так.\n\n"
    "Ссылки на YouTube не подходят — нужен файл.\n"
    "«отмена» — забыть присланное, /queue — что в очереди."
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


def tg_upload(method, chat, field, path, caption=""):
    """sendAudio / sendDocument through the Bot API (files up to ~50 MB)."""
    boundary = "----mix" + uuid.uuid4().hex
    parts = []
    for k, v in (("chat_id", str(chat)), ("caption", caption[:1000])):
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode())
    fname = urllib.parse.quote(Path(path).name)
    parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; "
                  f"filename*=UTF-8''{fname}\r\nContent-Type: application/octet-stream\r\n\r\n").encode())
    parts.append(Path(path).read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    req = urllib.request.Request(f"{API}/bot{TOKEN}/{method}", data=b"".join(parts),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=600) as r:
        res = json.loads(r.read().decode("utf-8"))
    if not res.get("ok"):
        raise RuntimeError(f"{method}: {res.get('description')}")


def say(chat, text, buttons=None, reply_to=None):
    p = {"chat_id": chat, "text": text[:4000]}
    if buttons:
        p["reply_markup"] = {"inline_keyboard": buttons}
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


def is_allowed(user):
    if not ALLOWED:
        return True
    return (str(user.get("username", "")).lower() in ALLOWED) or (str(user.get("id")) in ALLOWED)


# ------------------------------------------------------------------ диалог

def items_of(msg):
    """Files or links in a message → list of items {kind, name, size, msg, file_id|url}."""
    out = []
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


def handle_message(st, msg):
    chat = msg["chat"]["id"]
    text = (msg.get("text") or msg.get("caption") or "").strip()
    low = text.lower()
    p = st.setdefault("pending", {})
    if low in ("/start", "/help", "помощь"):
        say(chat, HELP)
        return None
    if low in ("отмена", "/cancel"):
        st["pending"] = {}
        say(chat, "Ок, забыла присланное. Можно начинать заново.")
        return None
    if low == "/queue":
        q = st.get("jobs", [])
        say(chat, "Очередь пуста." if not q else
            "В очереди: " + "; ".join(f"«{j['preset']}»" for j in q))
        return None
    items = items_of(msg)
    if not items:
        if text:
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
            continue
        if it.get("file_id") and it["size"] > BOTAPI_DOWNLOAD and not MTPROTO:
            say(chat, f"«{it['name']}» больше 20 МБ — так Telegram боту не отдаёт. Загрузи на Яндекс Диск "
                      "или Google Drive и пришли ссылку.", reply_to=msg["message_id"])
            continue
        is_ref = marked_ref or any(w in it["name"].lower() for w in REF_WORDS)
        if it["kind"] in ("archive", "link") and not is_ref:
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
        tg("answerCallbackQuery", {"callback_query_id": cb["id"], "text": "Сначала пришли дорожки и референс"})
        return
    job = {"stems": p["stems"], "ref": p["ref"], "chat": chat, "preset": preset, "t": int(time.time())}
    st.setdefault("jobs", []).append(job)
    st["pending"] = {}
    n = len(st["jobs"])
    tg("answerCallbackQuery", {"callback_query_id": cb["id"], "text": f"Свожу: {preset}"})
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
    """How files get in and out: MTProto (big files) when TG_API_ID is set, else the Bot API."""

    def __init__(self):
        self.client = None

    async def start(self):
        if MTPROTO:
            from telethon import TelegramClient
            from telethon.sessions import StringSession
            self.client = TelegramClient(StringSession(), int(os.environ["TG_API_ID"]),
                                         os.environ["TG_API_HASH"].strip())
            await self.client.start(bot_token=TOKEN)

    async def stop(self):
        if self.client:
            await self.client.disconnect()

    async def fetch(self, item, dest_dir):
        if item["kind"] == "link":
            return download_link(item["url"], dest_dir)
        if self.client:
            from telethon.tl.functions.messages import GetMessagesRequest
            from telethon.tl.types import InputMessageID
            res = await self.client(GetMessagesRequest(id=[InputMessageID(item["msg"])]))
            msgs = [m for m in res.messages if getattr(m, "media", None)]
            if not msgs:
                raise RuntimeError(f"не нашла файл «{item['name']}» — пришли заново")
            return Path(await self.client.download_media(msgs[0], file=str(Path(dest_dir) / item["name"])))
        info = tg("getFile", {"file_id": item["file_id"]})
        return _stream(f"{API}/file/bot{TOKEN}/{info['file_path']}", dest_dir, item["name"])

    async def send(self, chat, path, caption="", audio=False):
        path = Path(path)
        if self.client:
            try:
                await self.client.send_file(chat, str(path), caption=caption, force_document=not audio)
                return
            except Exception as e:  # например, бот ещё «не знает» чат в этой сессии — тогда через Bot API
                log(f"mtproto send: {type(e).__name__}")
        if path.stat().st_size > BOTAPI_UPLOAD:
            raise RuntimeError("too big")
        tg_upload("sendAudio" if audio else "sendDocument", chat, "audio" if audio else "document",
                  path, caption)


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


def ffmpeg(src, dest, *args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), *args, str(dest)], check=True)
    return dest


async def do_job(tr, job, idx):
    chat = job["chat"]
    jd = WORK / f"job{idx}_{job['t']}"
    if jd.exists():
        shutil.rmtree(jd)
    raw, stems = jd / "raw", jd / "stems"
    raw.mkdir(parents=True)
    say(chat, f"⏳ Скачиваю дорожки и референс… («{job['preset']}»)")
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
    r = subprocess.run(cmd, capture_output=True, text=True)
    log(f"beatmix exit code {r.returncode}")  # подробностей в лог не пишем: репозиторий публичный
    if r.returncode != 0:
        tail = (r.stderr.strip().splitlines() or ["неизвестная ошибка"])[-1]
        raise RuntimeError(f"сведение упало: {tail[:300]}")
    masters = sorted(out.glob("master *.wav"))
    rep = out / "report.md"
    say(chat, summary_from_report(rep, job["preset"]))
    for w in masters:
        a = ffmpeg(w, out / (w.stem + ".mp3"), "-b:a", "320k")
        await tr.send(chat, a, f"{w.stem} — послушать", audio=True)
    if tr.client:  # большие файлы можно — одним архивом
        z = jd / f"Мастеры WAV - {job['preset']}.zip"
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            for w in masters + [out / "premaster.wav"]:
                zf.write(w, w.name)
            zf.write(rep, "report.md")
        await tr.send(chat, z, "WAV-мастеры, сведение без мастеринга и полный отчёт")
    else:  # Bot API: до 50 МБ на файл — WAV, а если не влезает, то FLAC (без потерь, в ~2 раза меньше)
        for w in masters:
            f = w if w.stat().st_size <= BOTAPI_UPLOAD else ffmpeg(w, out / (w.stem + ".flac"))
            try:
                await tr.send(chat, f, f"{f.name} — для FL / выгрузки")
            except RuntimeError:
                say(chat, f"«{w.name}» не влезает в 50 МБ даже во FLAC — пришлю, когда подключим коды my.telegram.org.")
        await tr.send(chat, rep, "полный отчёт")
    shutil.rmtree(jd, ignore_errors=True)


async def run_all():
    tr = Transport()
    await tr.start()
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
            try:
                await do_job(tr, job, 0)
            except Exception as e:
                log(f"job failed: {type(e).__name__}")
                say(job["chat"], f"❌ Не получилось: {e}\nПришли ещё раз или напиши Claude.")
            st = load_state()
            st["jobs"] = st.get("jobs", [])[1:]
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
    else:
        raise SystemExit("bot.py poll | run")


if __name__ == "__main__":
    main(sys.argv)
