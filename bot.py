import asyncio
import hashlib
import logging
import os
import glob as _glob, os as _os
for _tmp in _glob.glob(_os.path.expanduser("~/downloads/*")):
    try:
        if _os.path.isfile(_tmp):
            _os.remove(_tmp)
    except Exception:
        pass
import re
import signal
import time
from datetime import datetime
from typing import Any, Optional

import aiosqlite
import pytz
from pyrogram import Client, enums, filters, idle
import pyrogram.session.session as _psess
_psess.Session.WAIT_TIMEOUT = 60
_psess.Session.START_TIMEOUT = 30

from pyrogram.errors import FloodWait, RPCError, SessionPasswordNeeded
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

signal.signal(signal.SIGINT, lambda *a: os._exit(0))

BOT_TOKEN = "9074844093:AAHt1WDudcGGgVABpnIL11YrjM8mtIL_mAE"
API_ID = 4402984
API_HASH = "aa95b6e3675cbda608ea311be9258d9b"

TZ = pytz.timezone("Asia/Kolkata")
os.makedirs("data", exist_ok=True)
os.makedirs("downloads", exist_ok=True)
for _f in os.listdir("downloads"):
    try: os.remove(os.path.join("downloads", _f))
    except Exception: pass
os.makedirs("posters", exist_ok=True)
DB_PATH = "data/bot_data.db"

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("cloned_bot")

loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)

bot = Client(
    "savepro_master_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    workers=2,
    sleep_threshold=1800,
    max_concurrent_transmissions=3,
)

USER_STATES: dict[int, dict[str, Any]] = {}
CANCEL_TASKS: set[int] = set()
LAST_LINK_ERR: dict[int, str] = {}
LOGIN_STATES: dict[int, dict[str, Any]] = {}


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH, timeout=30) as db:
        await db.execute("PRAGMA journal_mode=WAL;")
        await db.execute("CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT)")
        await db.execute(
            "CREATE TABLE IF NOT EXISTS users ("
            "user_id INTEGER PRIMARY KEY, name TEXT, username TEXT, allowed INTEGER DEFAULT 1, "
            "last_story_id INTEGER, created_at TEXT)"
        )
        for col in ("allowed INTEGER DEFAULT 1", "last_story_id INTEGER"):
            try:
                await db.execute(f"ALTER TABLE users ADD COLUMN {col}")
            except Exception:
                pass
        await db.execute(
            "CREATE TABLE IF NOT EXISTS stories ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, source_bot TEXT, title TEXT UNIQUE, "
            "caption TEXT, poster_path TEXT, updated_at TEXT)"
        )
        await db.execute(
            "CREATE TABLE IF NOT EXISTS subscriptions ("
            "user_id INTEGER PRIMARY KEY, plan TEXT DEFAULT 'free', expires_at TEXT)"
        )
        await db.execute(
            "CREATE TABLE IF NOT EXISTS cloned_bots ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, bot_token TEXT UNIQUE, bot_username TEXT, "
            "source_bot TEXT, created_at TEXT)"
        )
        await db.commit()


async def get_config(key: str, default: Optional[str] = None) -> Optional[str]:
    async with aiosqlite.connect(DB_PATH, timeout=30) as db:
        cur = await db.execute("SELECT value FROM config WHERE key = ?", (key,))
        row = await cur.fetchone()
        return row[0] if row else default


async def set_config(key: str, value: Optional[str]) -> None:
    async with aiosqlite.connect(DB_PATH, timeout=30) as db:
        if value is None:
            await db.execute("DELETE FROM config WHERE key = ?", (key,))
        else:
            await db.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", (key, value))
        await db.commit()


async def is_admin(user_id: int) -> bool:
    admin_id = await get_config("admin_id")
    if not admin_id:
        return True
    return str(user_id) == str(admin_id)


async def register_user(user_id: int, name: str = "User", username: Optional[str] = None) -> dict[str, Any]:
    async with aiosqlite.connect(DB_PATH, timeout=30) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        if not row:
            await db.execute(
                "INSERT INTO users(user_id, name, username, allowed, created_at) VALUES (?, ?, ?, 1, ?)",
                (user_id, name, username, datetime.now(TZ).isoformat()),
            )
            await db.commit()
            cur = await db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
            row = await cur.fetchone()
        return dict(row)


async def get_subscription(user_id: int) -> dict[str, Any]:
    async with aiosqlite.connect(DB_PATH, timeout=30) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM subscriptions WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        if not row:
            return {"user_id": user_id, "plan": "free", "expires_at": None}
        return dict(row)


async def set_subscription(user_id: int, plan: str, days: Optional[int] = None) -> str:
    await register_user(user_id)
    exp_iso: Optional[str] = None
    if plan.lower() != "free" and days and days > 0:
        exp_dt = datetime.now(TZ).timestamp() + (days * 86400)
        exp_iso = datetime.fromtimestamp(exp_dt, TZ).isoformat()
    async with aiosqlite.connect(DB_PATH, timeout=30) as db:
        await db.execute(
            "INSERT INTO subscriptions (user_id, plan, expires_at) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET plan=excluded.plan, expires_at=excluded.expires_at",
            (user_id, plan.lower(), exp_iso),
        )
        await db.commit()
    return exp_iso or "Lifetime / Free"


async def has_access(user_id: int) -> bool:
    if await is_admin(user_id):
        return True
    u = await register_user(user_id)
    if not bool(u.get("allowed", 1)):
        return False
    sub = await get_subscription(user_id)
    plan = (sub.get("plan") or "free").lower()
    if plan == "free":
        return await get_config("access_mode", "public") == "public"
    exp = sub.get("expires_at")
    if not exp:
        return True
    try:
        return datetime.fromisoformat(exp).timestamp() > datetime.now(TZ).timestamp()
    except Exception:
        return True


async def set_user_allowed(user_id: int, allowed: int) -> None:
    await register_user(user_id)
    async with aiosqlite.connect(DB_PATH, timeout=30) as db:
        await db.execute("UPDATE users SET allowed = ? WHERE user_id = ?", (allowed, user_id))
        await db.commit()


async def set_user_last_story(user_id: int, story_id: int) -> None:
    async with aiosqlite.connect(DB_PATH, timeout=30) as db:
        await db.execute("UPDATE users SET last_story_id = ? WHERE user_id = ?", (story_id, user_id))
        await db.commit()


async def get_all_stories(*args, **kwargs):
    rows = await _raw_get_all_stories(*args, **kwargs)
    src = (await get_config("source_bot") or "").strip().lstrip("@").lower()
    if not src:
        return rows
    return [r for r in rows if (r.get("source_bot") or "").strip().lstrip("@").lower() == src]

async def _raw_get_all_stories(search: Optional[str] = None) -> list[dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH, timeout=30) as db:
        db.row_factory = aiosqlite.Row
        if search:
            cur = await db.execute(
                "SELECT * FROM stories WHERE LOWER(title) LIKE ? ORDER BY id ASC",
                (f"%{search.strip().lower()}%",),
            )
        else:
            cur = await db.execute("SELECT * FROM stories ORDER BY id ASC")
        return [dict(r) for r in await cur.fetchall()]


async def get_story_by_id(story_id: int) -> Optional[dict[str, Any]]:
    async with aiosqlite.connect(DB_PATH, timeout=30) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM stories WHERE id = ?", (story_id,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def upsert_story(source_bot: str, title: str, caption: str, poster_path: Optional[str]) -> int:
    async with aiosqlite.connect(DB_PATH, timeout=30) as db:
        now = datetime.now(TZ).isoformat()
        await db.execute(
            "INSERT INTO stories (source_bot, title, caption, poster_path, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(title) DO UPDATE SET "
            "source_bot=excluded.source_bot, caption=excluded.caption, "
            "poster_path=COALESCE(excluded.poster_path, stories.poster_path), updated_at=excluded.updated_at",
            (source_bot, title, caption, poster_path, now),
        )
        await db.commit()
        cur = await db.execute("SELECT id FROM stories WHERE title = ?", (title,))
        row = await cur.fetchone()
        return int(row[0])


async def build_home_markup(user_id: int, page: int = 0, search: Optional[str] = None) -> InlineKeyboardMarkup:
    stories = await get_all_stories(search)
    per_page = 8
    total_pages = max(1, (len(stories) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    start = page * per_page
    chunk = stories[start : start + per_page]

    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(chunk), 2):
        row = [InlineKeyboardButton(f"📖 {chunk[i]['title']}", callback_data=f"st:{chunk[i]['id']}")]
        if i + 1 < len(chunk):
            row.append(InlineKeyboardButton(f"📖 {chunk[i + 1]['title']}", callback_data=f"st:{chunk[i + 1]['id']}"))
        rows.append(row)

    if stories:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"pg:{page - 1}"))
        nav.append(InlineKeyboardButton(f"📄 {page + 1}/{total_pages}", callback_data="noop"))
        if page + 1 < total_pages:
            nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"pg:{page + 1}"))
        rows.append(nav)

    tools = [InlineKeyboardButton("🔍 Search Story", callback_data="act:search")]
    if search:
        tools.append(InlineKeyboardButton("📚 All Stories", callback_data="pg:0"))
    rows.append(tools)

    if await is_admin(user_id):
        rows.append([
            InlineKeyboardButton("🔄 Sync Stories", callback_data="sync_now"),
            InlineKeyboardButton("🔄 Clone Full Bot", callback_data="adm:clone"),
            InlineKeyboardButton("⚙️ Admin Panel", callback_data="adm:panel"),
        ])
    return InlineKeyboardMarkup(rows)


async def build_admin_markup() -> InlineKeyboardMarkup:
    mode = await get_config("access_mode", "public")
    mode_label = "Public (All Access)" if mode == "public" else "VIP Only"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Clone / Sync Full Bot", callback_data="adm:clone")],
        [InlineKeyboardButton(f"👥 Access: {mode_label}", callback_data="adm:toggle_access")],
        [
            InlineKeyboardButton("💎 Plans", callback_data="adm:plan"),
            InlineKeyboardButton("🤖 New Clone Bot", callback_data="adm:newclone"),
        ],
        [
            InlineKeyboardButton("📊 Stats", callback_data="adm:stats"),
            InlineKeyboardButton("📢 Broadcast", callback_data="adm:broadcast"),
        ],
        [
            InlineKeyboardButton("🔐 Master Login", callback_data="login:phone"),
            InlineKeyboardButton("🏠 Home", callback_data="pg:0"),
        ],
    ])


def buttons_of(msg: Message) -> list[tuple[int, int, str]]:
    markup = msg.reply_markup
    if not markup or not markup.inline_keyboard:
        return []
    return [(r, c, btn.text or "") for r, row in enumerate(markup.inline_keyboard) for c, btn in enumerate(row)]


def is_nav_button(title: str) -> bool:
    t = title.strip().lower()
    if not t or re.match(r"^\d+\s*/\s*\d+$", t):
        return True
    nav_words = ["அடுத்த", "முந்தைய", "next", "prev", "previous", "back", "home", "menu", "close", "cancel", ">>", "<<", "▶", "◀", "➡", "⬅"]
    return any(w in t for w in nav_words)


def is_next_button(title: str) -> bool:
    t = title.strip().lower()
    return any(k in t for k in ["அடுத்த", "next", ">>", ">", "▶", "➡"]) and not any(k in t for k in ["முந்தைய", "prev", "<<", "<", "◀", "⬅"])


def parse_tg_link(link: str) -> Optional[tuple[Any, int]]:
    clean = link.strip()
    m_priv = re.search(r"https?://t\.me/c/(\d+)/(\d+)", clean)
    if m_priv:
        return int(f"-100{m_priv.group(1)}"), int(m_priv.group(2))
    m_pub = re.search(r"https?://t\.me/([^/]+)/(\d+)", clean)
    if m_pub and m_pub.group(1).lower() != "c":
        return m_pub.group(1), int(m_pub.group(2))
    return None




def parse_tg_link_range(text: str) -> Optional[tuple[Any, int, int]]:
    clean = text.strip()
    # Format 1: https://t.me/c/12345/10-20 or https://t.me/channel/10-20
    m_priv_r = re.search(r"https?://t\.me/c/(\d+)/(\d+)\s*-\s*(\d+)", clean)
    if m_priv_r:
        a, b = int(m_priv_r.group(2)), int(m_priv_r.group(3))
        return int(f"-100{m_priv_r.group(1)}"), min(a, b), max(a, b)
    m_pub_r = re.search(r"https?://t\.me/([^/\s]+)/(\d+)\s*-\s*(\d+)", clean)
    if m_pub_r and m_pub_r.group(1).lower() != "c":
        a, b = int(m_pub_r.group(2)), int(m_pub_r.group(3))
        return m_pub_r.group(1), min(a, b), max(a, b)
    # Format 2: Two links (link1 link2 or link1 - link2)
    links = re.findall(r"https?://t\.me/(?:c/\d+|[^/\s]+)/\d+", clean)
    if len(links) >= 2:
        p1 = parse_tg_link(links[0])
        p2 = parse_tg_link(links[1])
        if p1 and p2 and p1[0] == p2[0]:
            return p1[0], min(p1[1], p2[1]), max(p1[1], p2[1])
    if len(links) == 1:
        p1 = parse_tg_link(links[0])
        if p1:
            return p1[0], p1[1], p1[1]
    return None

async def safe_send(u_client: Client, chat_id: int, text: str, status_msg: Optional[Message] = None) -> Message:
    while True:
        try:
            return await u_client.send_message(chat_id, text)
        except FloodWait as fw:
            wait_s = int(getattr(fw, "value", 30)) + 3
            if status_msg:
                try:
                    await status_msg.edit_text(f"Telegram FloodWait: Waiting `{wait_s}s` before auto-resuming...")
                except Exception:
                    pass
            await asyncio.sleep(wait_s)


async def safe_click(msg: Message, r: int, c: int, delay: float = 1.5, status_msg: Optional[Message] = None) -> bool:
    while True:
        try:
            await msg.click(x=c, y=r)
            await asyncio.sleep(delay)
            return True
        except FloodWait as fw:
            wait_s = int(getattr(fw, "value", 30)) + 3
            if status_msg:
                try:
                    await status_msg.edit_text(f"Telegram FloodWait: Waiting `{wait_s}s` before auto-resuming...")
                except Exception:
                    pass
            await asyncio.sleep(wait_s)
        except Exception:
            await asyncio.sleep(delay)
            return False


def _get_media_ext_and_size(msg: Message) -> tuple[str, int, Optional[str]]:
    import mimetypes
    media = msg.audio or msg.video or msg.document or msg.voice or msg.animation or msg.video_note or msg.sticker
    orig_name = getattr(media, "file_name", None) if media else None
    expected_size = int(getattr(media, "file_size", 0) or 0) if media else 0
    ext = ""
    if orig_name and "." in orig_name:
        ext = os.path.splitext(orig_name)[1].lower()
    if not ext and media:
        mime = getattr(media, "mime_type", None) or ""
        mime_map = {
            "audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/mp4": ".m4a",
            "audio/x-m4a": ".m4a", "audio/ogg": ".ogg", "audio/opus": ".opus",
            "audio/flac": ".flac", "audio/wav": ".wav", "video/mp4": ".mp4",
            "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
        }
        ext = mime_map.get(mime.lower(), mimetypes.guess_extension(mime) or "")
    if not ext:
        if msg.audio: ext = ".mp3"
        elif msg.voice: ext = ".ogg"
        elif msg.video or msg.video_note: ext = ".mp4"
        elif msg.photo: ext = ".jpg"
        elif msg.sticker: ext = ".webp"
    if not orig_name and ext:
        orig_name = f"audio_{msg.id}{ext}"
    return ext, expected_size, orig_name


def _get_media_ext_and_size(msg: Message) -> tuple[str, int, Optional[str]]:
    import mimetypes
    media = msg.audio or msg.video or msg.document or msg.voice or msg.animation or msg.video_note or msg.sticker
    orig_name = getattr(media, "file_name", None) if media else None
    expected_size = int(getattr(media, "file_size", 0) or 0) if media else 0
    ext = ""
    if orig_name and "." in orig_name:
        ext = os.path.splitext(orig_name)[1].lower()
    if not ext and media:
        mime = getattr(media, "mime_type", None) or ""
        mime_map = {
            "audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/mp4": ".m4a",
            "audio/x-m4a": ".m4a", "audio/ogg": ".ogg", "audio/opus": ".opus",
            "audio/flac": ".flac", "audio/wav": ".wav", "video/mp4": ".mp4",
            "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
        }
        ext = mime_map.get(mime.lower(), mimetypes.guess_extension(mime) or "")
    if not ext:
        if msg.audio: ext = ".mp3"
        elif msg.voice: ext = ".ogg"
        elif msg.video or msg.video_note: ext = ".mp4"
        elif msg.photo: ext = ".jpg"
        elif msg.sticker: ext = ".webp"
    if not orig_name and ext:
        orig_name = f"audio_{msg.id}{ext}"
    return ext, expected_size, orig_name


async def _orig_download_with_sem(
    sem: asyncio.Semaphore, u_client: Client, tag: str, msg: Message, folder: str = "downloads"
) -> Optional[str]:
    ext, expected_size, _ = _get_media_ext_and_size(msg)
    target_path = f"{folder}/{tag}_{msg.id}{ext}"
    async with sem:
        for attempt in range(5):
            try:
                if os.path.exists(target_path):
                    os.remove(target_path)
                path = await asyncio.wait_for(
                    u_client.download_media(msg, file_name=target_path),
                    timeout=300,
                )
                if path and os.path.exists(path):
                    actual_size = os.path.getsize(path)
                    if actual_size > 0 and (expected_size == 0 or actual_size >= int(expected_size * 0.99)):
                        return path
                    log.warning("Incomplete download %s: %s/%s", msg.id, actual_size, expected_size)
                    try:
                        os.remove(path)
                    except Exception:
                        pass
            except Exception as e:
                log.warning("Download attempt %s failed for %s: %s", attempt + 1, msg.id, e)
                await asyncio.sleep(3.0)
        return None


async def download_with_sem(sem, u_client, tag, msg, folder="downloads", *args, **kwargs):
    cur_msg = msg
    uid = _V7_MSG_UID.get(getattr(msg, "id", 0))
    _v7_os.makedirs(folder, exist_ok=True)
    for attempt in range(1, 6):
        j = _V7_JOBS.get(uid)
        if j and j["cancelled"]: return None
        media = getattr(cur_msg, "audio", None) or getattr(cur_msg, "video", None) or getattr(cur_msg, "document", None) or getattr(cur_msg, "voice", None)
        orig_fn = getattr(media, "file_name", None) if media else None
        if orig_fn:
            t_path = _v7_os.path.join(folder, _v7_re.sub(r'[\\/:*?"<>|]+', "_", orig_fn)[:120])
        else:
            t_path = _v7_os.path.join(folder, f"{tag}_{getattr(cur_msg, 'id', 0)}.mp3" if getattr(cur_msg, "audio", None) else f"{tag}_{getattr(cur_msg, 'id', 0)}")
        if _v7_os.path.exists(t_path):
            try: _v7_os.remove(t_path)
            except Exception: pass
        last_t, last_b = _v7_time.monotonic(), 0
        def _dp(c, t):
            nonlocal last_t, last_b
            if c > last_b: last_b, last_t = c, _v7_time.monotonic()
            if uid: _v7_sched(uid, "dl", c, t)
        try:
            async with sem:
                task = _v7_aio.create_task(u_client.download_media(cur_msg, file_name=t_path, progress=_dp))
                while not task.done():
                    await _v7_aio.sleep(2)
                    if j and j["cancelled"]:
                        task.cancel(); return None
                    if _v7_time.monotonic() - last_t > 45:
                        task.cancel(); raise TimeoutError("stalled_45s")
                res = await task
            if res and _v7_os.path.exists(res) and _v7_os.path.getsize(res) > 0:
                if uid: _v7_sched(uid, "dl", 1, 1)
                return res
        except Exception as exc:
            print(f"V7_DL_RETRY {attempt}/5 ({tag}): {type(exc).__name__}", flush=True)
            if j: j["state"] = f"ரீட்ரை {attempt}/5..."
        for dc, ms in list(getattr(u_client, "media_sessions", {}).items()):
            try: await ms.stop()
            except Exception: pass
            u_client.media_sessions.pop(dc, None)
        try:
            if getattr(cur_msg, "chat", None) and getattr(cur_msg, "id", None):
                ref = await u_client.get_messages(cur_msg.chat.id, cur_msg.id)
                if ref: cur_msg = ref
        except Exception:
            pass
        await _v7_aio.sleep(min(attempt * 2, 8))
    return None


async def upload_file(
    bot_client: Client, chat_id: int, msg: Message, file_path: Optional[str], delete_after: bool = True, thumb_path: Optional[str] = None
) -> bool:
    if not file_path or not os.path.exists(file_path) or os.path.getsize(file_path) == 0:
        return False
    try:
        caption = msg.caption or ""
        low = file_path.lower()
        for _ in range(5):
            try:
                if msg.audio or low.endswith((".mp3", ".m4a", ".opus", ".wav", ".flac", ".ogg")):
                    await bot_client.send_audio(
                        chat_id=chat_id,
                        audio=file_path,
                        caption=caption,
                        thumb=thumb_path if (thumb_path and os.path.exists(thumb_path)) else None,
                        duration=getattr(msg.audio, "duration", 0) if msg.audio else 0,
                        title=getattr(msg.audio, "title", None) if msg.audio else None,
                        performer=getattr(msg.audio, "performer", None) if msg.audio else None,
                        file_name=_get_media_ext_and_size(msg)[2] or os.path.basename(file_path),
                    )
                elif msg.photo or low.endswith((".jpg", ".jpeg", ".png", ".webp")):
                    try:
                        await bot_client.send_photo(chat_id=chat_id, photo=file_path, caption=caption)
                    except Exception:
                        await bot_client.send_document(chat_id=chat_id, document=file_path, caption=caption)
                elif msg.sticker or low.endswith((".webp", ".tgs", ".webm")) and msg.sticker:
                    await bot_client.send_sticker(chat_id=chat_id, sticker=file_path)
                elif msg.voice:
                    await bot_client.send_voice(chat_id=chat_id, voice=file_path, caption=caption)
                elif msg.video_note:
                    await bot_client.send_video_note(chat_id=chat_id, video_note=file_path)
                elif msg.animation:
                    await bot_client.send_animation(chat_id=chat_id, animation=file_path, caption=caption)
                elif msg.video or low.endswith((".mp4", ".mkv", ".webm", ".mov")):
                    await bot_client.send_video(chat_id=chat_id, video=file_path, caption=caption)
                else:
                    await bot_client.send_document(chat_id=chat_id, document=file_path, caption=caption)
                return True
            except Exception as e:
                log.warning("Upload retry %s: %s", msg.id, e)
                await asyncio.sleep(3.0)
        return False
    finally:
        if delete_after:
            for p in (file_path, thumb_path):
                if p and os.path.exists(p):
                    try:
                        os.remove(p)
                    except Exception:
                        pass


async def _orig_send_any_message(
    bot_client: Client,
    u_client: Optional[Client],
    dest_chat_id: int,
    src_msg: Message,
    dl_sem: asyncio.Semaphore,
    tag: str = "item",
) -> bool:
    # 1. Instant Copy/Forward (Public or bot-accessible channels)
    try:
        await _v7_no_copy(dest_chat_id, src_msg.chat.id, src_msg.id)
        return True
    except Exception:
        pass

    # 2. Poll / Location / Contact
    if src_msg.poll:
        try:
            opts = [o.text for o in src_msg.poll.options]
            await bot_client.send_poll(dest_chat_id, src_msg.poll.question, opts, is_anonymous=src_msg.poll.is_anonymous)
            return True
        except Exception as e:
            LAST_LINK_ERR[dest_chat_id] = f"Poll: {e}"
            return False
    if src_msg.location:
        try:
            await bot_client.send_location(dest_chat_id, src_msg.location.latitude, src_msg.location.longitude)
            return True
        except Exception as e:
            LAST_LINK_ERR[dest_chat_id] = f"Location: {e}"
            return False
    if src_msg.contact:
        try:
            await bot_client.send_contact(dest_chat_id, src_msg.contact.phone_number, src_msg.contact.first_name or "Contact")
            return True
        except Exception as e:
            LAST_LINK_ERR[dest_chat_id] = f"Contact: {e}"
            return False

    # 3. Actual Downloadable Media (ignores WebPage link previews)
    has_file = bool(
        src_msg.audio or src_msg.voice or src_msg.video or src_msg.video_note
        or src_msg.photo or src_msg.document or src_msg.animation or src_msg.sticker
    )
    if u_client and has_file:
        try:
            file_path = await download_with_sem(dl_sem, u_client, tag, src_msg, folder="downloads")
            if not file_path:
                LAST_LINK_ERR[dest_chat_id] = "Download failed (4G timeout)"
                return False
            thumb_path = None
            try:
                thumbs = getattr(src_msg.audio, "thumbs", None) if src_msg.audio else None
                if thumbs:
                    thumb_path = await u_client.download_media(thumbs[0].file_id, file_name=f"downloads/th_{tag}_{src_msg.id}.jpg")
            except Exception:
                thumb_path = None
            ok = await upload_file(bot_client, dest_chat_id, src_msg, file_path, delete_after=True, thumb_path=thumb_path)
            if not ok:
                LAST_LINK_ERR[dest_chat_id] = "Upload failed (4G timeout)"
            return ok
        except Exception as e:
            LAST_LINK_ERR[dest_chat_id] = f"Media: {e}"
            return False

    # 4. Text & Links
    txt = src_msg.caption or src_msg.text or ""
    if txt:
        try:
            await bot_client.send_message(dest_chat_id, txt[:4096], entities=src_msg.entities, disable_web_page_preview=False)
            return True
        except Exception:
            try:
                await bot_client.send_message(dest_chat_id, txt[:4096], parse_mode=enums.ParseMode.DISABLED)
                return True
            except Exception as e:
                LAST_LINK_ERR[dest_chat_id] = f"Text: {e}"
                return False

    LAST_LINK_ERR[dest_chat_id] = "Empty or unsupported message"
    return False


async def send_any_message(*args, **kwargs):
    b = _v7_ins.signature(_orig_send_any_message).bind(*args, **kwargs)
    b.apply_defaults()
    bc = b.arguments.get("bot_client")
    uc = b.arguments.get("u_client")
    uid = b.arguments.get("dest_chat_id")
    msg = b.arguments.get("src_msg")
    _bc = bc or globals().get("bot")
    if uid and uid not in _V7_JOBS:
        _V7_JOBS[uid] = {"bot": _bc, "msg": None, "lock": _v7_aio.Lock(), "last": 0.0, "dl": 0, "up": 0, "sent": 0, "failed": [], "paused": False, "cancelled": False, "label": "Episode", "state": "தொடங்குகிறது..."}
    j = _V7_JOBS.get(uid)
    if j:
        if not j.get("bot"): j["bot"] = _bc
        if j.get("bot") and id(j["bot"]) not in _V7_HOOKED:
            j["bot"].add_handler(_V7CBH(_v7_cb, _V7F.regex(r"^v7:(pause|resume|cancel):")), group=-1)
            _V7_HOOKED.add(id(j["bot"]))
        while j["paused"] and not j["cancelled"]:
            await _v7_aio.sleep(1)
        if j["cancelled"]: return False
        lbl = (getattr(getattr(msg, "audio", None), "title", None) or getattr(getattr(msg, "document", None), "file_name", None) or f"Episode {getattr(msg, 'id', '')}")[:42]
        j["label"], j["dl"], j["up"], j["state"] = lbl, 0, 0, "டவுன்லோட் ஆகிறது..."
        if getattr(msg, "id", None): _V7_MSG_UID[msg.id] = uid
        await _v7_refresh(uid, force=True)
    ok = False
    for tr in range(1, 3):
        try:
            ok = await _orig_send_any_message(*args, **kwargs)
            if ok: break
        except _V7FW as fw:
            await _v7_aio.sleep(fw.value + 1)
        except Exception as exc:
            print(f"V7_SEND_RETRY {tr}/2: {exc}", flush=True)
            await _v7_aio.sleep(2)
    if j:
        if ok:
            j["sent"] += 1; j["dl"] = j["up"] = 100; j["state"] = "✅ முடிந்தது"
        elif not j["cancelled"]:
            j["failed"].append((bc, uc, uid, msg, args, kwargs, j["label"]))
        await _v7_refresh(uid, force=True)
    return ok


async def create_new_clone_bot(new_bot_token: str, source_bot: str) -> tuple[bool, str]:
    ss = await get_config("master_session")
    if not ss:
        return False, "🔐 Master Login இல்லை! முதலில் `/login` செய்யவும்."
    child = Client(
        f"child_{int(time.time() * 1000)}",
        api_id=API_ID,
        api_hash=API_HASH,
        bot_token=new_bot_token.strip(),
        sleep_threshold=1800,
        no_updates=True,
    )
    try:
        await child.start()
        me = await child.get_me()
        async with aiosqlite.connect(DB_PATH, timeout=30) as db:
            await db.execute(
                "INSERT INTO cloned_bots (bot_token, bot_username, source_bot, created_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(bot_token) DO UPDATE SET bot_username=excluded.bot_username, source_bot=excluded.source_bot",
                (new_bot_token.strip(), me.username or "", source_bot.strip(), datetime.now(TZ).isoformat()),
            )
            await db.commit()
        await set_config("source_bot", source_bot.strip())
        return True, f"@{me.username}"
    except Exception as exc:
        return False, str(exc)
    finally:
        if child.is_connected:
            try:
                await child.stop()
            except Exception:
                pass


async def find_and_open_story(u_client: Client, bot_id: int, keyword: str, max_pages: int = 25) -> bool:
    if isinstance(bot_id, str):
        bot_id = (await u_client.get_users(bot_id.lstrip('@'))).id
    await safe_send(u_client, bot_id, "/start")
    await asyncio.sleep(1.5)
    kw = keyword.strip().casefold()
    for _ in range(max_pages):
        menu: Optional[Message] = None
        async for m in u_client.get_chat_history(bot_id, limit=15):
            if m.from_user and m.from_user.id == bot_id and buttons_of(m):
                menu = m
                break
        if not menu:
            await asyncio.sleep(0.8)
            continue
        btns = buttons_of(menu)
        match = next(
            ((r, c) for r, c, title in btns if not is_nav_button(title) and (kw == title.strip().casefold() or kw in title.casefold())),
            None,
        )
        if match:
            await safe_click(menu, match[0], match[1], delay=1.5)
            return True
        nxt = next(((r, c) for r, c, title in btns if is_next_button(title)), None)
        if not nxt:
            break
        await safe_click(menu, nxt[0], nxt[1], delay=1.2)
    return False


async def fetch_missing_poster(story: dict[str, Any]) -> Optional[str]:
    import shutil as _shutil
    ss = await get_config("master_session")
    src = (story.get("source_bot") or "@AkTamilStoryLibraryBot").strip() or "@AkTamilStoryLibraryBot"
    title = (story.get("title") or "").strip()
    existing_poster = story.get("poster_path")
    if not ss or not title:
        return existing_poster
    u_client = Client(
        f"card_{int(time.time() * 1000)}",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=ss,
        in_memory=True,
        no_updates=True,
    )
    saved_poster = existing_poster
    try:
        await u_client.connect()
        bot_user = await u_client.get_users(src.lstrip("@"))
        if not await find_and_open_story(u_client, bot_user.id, title):
            return existing_poster
        if "ACTIVE_SOURCE_STORY" in globals():
            ACTIVE_SOURCE_STORY[src.lower()] = (title.lower(), time.time())
        os.makedirs(os.path.expanduser("~/posters"), exist_ok=True)
        async for m in u_client.get_chat_history(bot_user.id, limit=5):
            if not (m.from_user and m.from_user.id == bot_user.id):
                continue
            raw_cap = (m.caption or m.text or "").strip()
            if raw_cap and ("Total Episodes" in raw_cap or "Language:" in raw_cap or title.lower() in raw_cap.lower()):
                story["caption"] = raw_cap
            if m.photo or (m.document and (m.document.mime_type or "").startswith("image/")):
                if not (saved_poster and os.path.exists(saved_poster) and os.path.getsize(saved_poster) > 0):
                    target_jpg = os.path.expanduser(f"~/posters/poster_{abs(hash(title))}.jpg")
                    dl_path = await u_client.download_media(m, file_name=target_jpg)
                    if dl_path and os.path.exists(dl_path):
                        if not dl_path.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                            _shutil.copyfile(dl_path, target_jpg)
                            saved_poster = target_jpg
                        else:
                            saved_poster = dl_path
                story["poster_path"] = saved_poster
            if story.get("caption") or saved_poster:
                await upsert_story(src, title, story.get("caption") or title, saved_poster)
                break
    except Exception as exc:
        log.warning("Card metadata fetch failed for %s: %s", title, exc)
    finally:
        if u_client.is_connected:
            try:
                await u_client.disconnect()
            except Exception:
                pass
    return saved_poster

ACTIVE_SOURCE_STORY: dict[str, tuple[str, float]] = {}

async def _orig_execute_story_batch(
    bot_client: Client, message: Message, story: dict[str, Any], start_ep: int, end_ep: int
) -> None:
    user_id = message.chat.id
    ss = await get_config("master_session")
    if not ss:
        await message.reply_text("Bot backend login aagala. Admin `/login` pannanum.")
        return

    target_bot = story["source_bot"]
    keyword = story["title"]
    await set_user_last_story(user_id, story["id"])
    total = (end_ep - start_ep) + 1
    CANCEL_TASKS.discard(user_id)
    cancel_kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel Download", callback_data="act:cancel")]])
    status = await message.reply_text(f"⏳ **{keyword}** (`{start_ep}-{end_ep}`) டவுன்லோட் ஆகிறது...", reply_markup=cancel_kb)

    u_client: Optional[Client] = None
    try:
        u_client = Client(
            f"batch_{user_id}_{int(time.time() * 1000)}",
            api_id=API_ID,
            api_hash=API_HASH,
            session_string=ss,
            in_memory=True,
            no_updates=True,
            sleep_threshold=30,
        )
        await u_client.connect()
        bot_user = await u_client.get_users(target_bot.lstrip("@"))
        src_key = target_bot.strip().lower()
        kw_norm = keyword.strip().lower()
        cached_active = ACTIVE_SOURCE_STORY.get(src_key)
        already_open = bool(cached_active and cached_active[0] == kw_norm and (time.time() - cached_active[1]) < 1800)
        if not already_open:
            async for hm in u_client.get_chat_history(bot_user.id, limit=4):
                if hm.from_user and hm.from_user.id == bot_user.id:
                    htxt = (hm.text or hm.caption or "").lower()
                    if kw_norm in htxt and ("அடுத்த எபிசோடு" in htxt or "எபிசோடு எண்ணை" in htxt or "total episodes" in htxt):
                        already_open = True
                        break
        if not already_open:
            if not await find_and_open_story(u_client, bot_user.id, keyword):
                await status.edit_text(f"`{keyword}` original bot-la open aagala. Story name / source bot check pannunga.")
                return
        last_seen_id = 0
        async for h_msg in u_client.get_chat_history(bot_user.id, limit=1):
            last_seen_id = h_msg.id
        await safe_send(u_client, bot_user.id, f"{start_ep}-{end_ep}")

        collected: list[Message] = []
        seen: set[int] = set()
        idle_ticks = 0
        deadline = time.monotonic() + max(90.0, total * 5.0)

        while len(collected) < total and time.monotonic() < deadline:
            new_msgs: list[Message] = []
            async for m in u_client.get_chat_history(bot_user.id, limit=max(40, total + 15)):
                if m.id <= last_seen_id:
                    break
                if m.from_user and m.from_user.id == bot_user.id and m.media and m.id not in seen:
                    new_msgs.append(m)
            if new_msgs:
                new_msgs.sort(key=lambda x: x.id)
                for m in new_msgs:
                    seen.add(m.id)
                    collected.append(m)
                idle_ticks = 0
            else:
                idle_ticks += 1
                if collected and idle_ticks >= 30:
                    break
            await asyncio.sleep(0.5)

        if already_open and (not collected or (len(collected) == 1 and not (collected[0].audio or collected[0].document or collected[0].video))):
            ACTIVE_SOURCE_STORY.pop(src_key, None)
            if not await find_and_open_story(u_client, bot_user.id, keyword):
                await status.edit_text(f"`{keyword}` original bot-la open aagala.")
                return
            last_seen_id = 0
            async for h_msg in u_client.get_chat_history(bot_user.id, limit=1):
                last_seen_id = h_msg.id
            await safe_send(u_client, bot_user.id, f"{start_ep}-{end_ep}")
            collected.clear()
            seen.clear()
            idle_ticks = 0
            deadline = time.monotonic() + max(90.0, total * 5.0)
            while len(collected) < total and time.monotonic() < deadline:
                new_msgs = []
                async for m in u_client.get_chat_history(bot_user.id, limit=25):
                    if m.id <= last_seen_id:
                        break
                    if m.from_user and m.from_user.id == bot_user.id and m.id not in seen:
                        new_msgs.append(m)
                if new_msgs:
                    new_msgs.sort(key=lambda x: x.id)
                    for m in new_msgs:
                        seen.add(m.id)
                        collected.append(m)
                    idle_ticks = 0
                else:
                    idle_ticks += 1
                    if collected and idle_ticks >= 30:
                        break
                await asyncio.sleep(0.5)
        sent = 0
        failed = 0
        dl_sem = asyncio.Semaphore(1)

        for idx, media_msg in enumerate(collected, start=1):
            if user_id in CANCEL_TASKS:

                CANCEL_TASKS.discard(user_id)

                await status.edit_text(f"🛑 **{keyword}** டவுன்லோட் கேன்சல் செய்யப்பட்டது! (`{sent}/{total}` அனுப்பப்பட்டது)")

                return

            ok = await send_any_message(bot_client, u_client, user_id, media_msg, dl_sem, tag=f"{user_id}")
            if ok:
                sent += 1
            else:
                failed += 1
            if idx % 2 == 0 or idx == len(collected):
                try:
                    await status.edit_text(f"⏳ **{keyword}** • அனுப்பப்பட்டது: `{sent}/{total}`", reply_markup=cancel_kb)
                except Exception:
                    pass
            await asyncio.sleep(0.4)

        if sent > 0:
            ACTIVE_SOURCE_STORY[src_key] = (kw_norm, time.time())
        next_start = end_ep + 1
        next_end = end_ep + total
        await status.edit_text(
            f"**Task Complete!**\n"
            f"Story: **{keyword}**\n"
            f"Sent: `{sent}/{total}` • Failed: `{failed}`\n\n"
            f"💡 அடுத்த எபிசோடுகளுக்கு நேரடியாக `{next_start}-{next_end}` என அனுப்பவும்.",
            reply_markup=await build_home_markup(user_id, 0),
        )
    except RPCError as exc:
        await status.edit_text(f"Telegram Error: {exc.MESSAGE}")
    except Exception as exc:
        log.exception("Batch error")
        await status.edit_text(f"Error: {exc}")
    finally:
        if u_client and u_client.is_connected:
            try:
                await u_client.disconnect()
            except Exception:
                pass


async def execute_story_batch(*args, **kwargs):
    b = _v7_ins.signature(_orig_execute_story_batch).bind(*args, **kwargs)
    b.apply_defaults()
    bc = next((v for v in b.arguments.values() if isinstance(v, Client)), None) or globals().get("bot")
    uid = b.arguments.get("user_id") or b.arguments.get("uid") or b.arguments.get("chat_id") or next((v for v in b.arguments.values() if isinstance(v, int) and not isinstance(v, bool) and v > 1000), None)
    st = next((v for v in b.arguments.values() if isinstance(v, dict) and "title" in v), None)
    title = (st.get("title") if st else "Story") or "Story"
    if bc and id(bc) not in _V7_HOOKED:
        bc.add_handler(_V7CBH(_v7_cb, _V7F.regex(r"^v7:(pause|resume|cancel):")), group=-1)
        _V7_HOOKED.add(id(bc))
    if uid:
        _V7_JOBS[uid] = {"bot": bc, "msg": None, "lock": _v7_aio.Lock(), "last": 0.0, "dl": 0, "up": 0, "sent": 0, "failed": [], "paused": False, "cancelled": False, "label": title, "state": "தொடங்குகிறது..."}
    try:
        return await _orig_execute_story_batch(*args, **kwargs)
    finally:
        j = _V7_JOBS.get(uid)
        if j:
            if j["failed"] and not j["cancelled"]:
                rem = list(j["failed"]); j["failed"] = []
                for f_bc, f_uc, f_uid, f_msg, fa, fkw, flbl in rem:
                    if j["cancelled"]: j["failed"].append((f_bc, f_uc, f_uid, f_msg, fa, fkw, flbl)); continue
                    rec_ok, re_conn = False, False
                    try:
                        if f_uc and not f_uc.is_connected:
                            await f_uc.connect(); re_conn = True
                        for dc, ms in list(getattr(f_uc, "media_sessions", {}).items()):
                            try: await ms.stop()
                            except Exception: pass
                            f_uc.media_sessions.pop(dc, None)
                        j["label"], j["dl"], j["up"], j["state"] = flbl, 0, 0, "🔄 மிஸ் ஆன எபிசோடு மீட்டெடுக்கப்படுகிறது..."
                        await _v7_refresh(uid, force=True)
                        await _v7_aio.sleep(4)
                        if f_uc and getattr(f_msg, "chat", None):
                            ref = await f_uc.get_messages(f_msg.chat.id, f_msg.id)
                            if ref:
                                fb = _v7_ins.signature(_orig_send_any_message).bind(*fa, **fkw)
                                fb.arguments["src_msg"] = ref
                                fa, fkw = fb.args, fb.kwargs
                        rec_ok = await _orig_send_any_message(*fa, **fkw)
                    except Exception as rexc:
                        print("V7_RECOVER_ERR:", rexc, flush=True)
                    finally:
                        if re_conn and f_uc and f_uc.is_connected:
                            try: await f_uc.disconnect()
                            except Exception: pass
                    if rec_ok: j["sent"] += 1
                    else: j["failed"].append((f_bc, f_uc, f_uid, f_msg, fa, fkw, flbl))
            miss = [x[-1] for x in j["failed"]]
            fin = (
                f"📦 டவுன்லோட் முடிந்தது ({'நிறுத்தப்பட்டது' if j['cancelled'] else '100%'})\n"
                f"✅ அனுப்பப்பட்டது: {j['sent']} | ❌ மிஸ் ஆனது: {len(miss)}"
            )
            if miss: fin += "\n⚠️ மிஸ்: " + ", ".join(miss[:5])
            try:
                if j["msg"]: await j["msg"].edit_text(fin)
                elif bc: await bc.send_message(uid, fin)
            except Exception:
                pass
            _V7_JOBS.pop(uid, None)



async def send_story_card(client: Client, user_id: int, story: dict[str, Any]) -> None:
    await set_user_last_story(user_id, story["id"])
    USER_STATES[user_id] = {"step": "WAITING_RANGE", "story_id": story["id"]}
    cap = (story.get("caption") or story["title"]).split("✍️")[0].strip()
    poster = story.get("poster_path")
    has_poster = bool(poster and os.path.exists(poster) and os.path.getsize(poster) > 0)
    has_full_cap = ("Total Episodes" in cap or "Language:" in cap)
    if not has_poster or not has_full_cap:
        poster = await fetch_missing_poster(story)
        cap = (story.get("caption") or story["title"]).split("✍️")[0].strip()
    prompt_text = f"{cap}\n\nஉங்களுக்கு வேண்டிய எபிசோட் ரேஞ்சை அனுப்பவும் (எ.கா: 1-10):"
    if poster and not poster.lower().endswith((".jpg", ".jpeg", ".png", ".webp")) and os.path.exists(poster + ".jpg"):
        poster = poster + ".jpg"
    if poster and os.path.exists(poster) and os.path.getsize(poster) > 0:
        if not poster.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
            import shutil as _sh
            _jpg_p = poster + ".jpg"
            if not os.path.exists(_jpg_p):
                _sh.copyfile(poster, _jpg_p)
            poster = _jpg_p
        try:
            with open(poster, "rb") as f:
                await client.send_photo(
                    user_id,
                    photo=f,
                    caption=prompt_text[:1020],
                    parse_mode=enums.ParseMode.DISABLED,
                )
            return
        except Exception as exc:
            log.warning("Poster send failed for %s: %s", story.get("title"), exc)
    await client.send_message(user_id, prompt_text[:4000], parse_mode=enums.ParseMode.DISABLED)


@bot.on_message(filters.command("start") & filters.private)
async def start_handler(_: Client, msg: Message) -> None:
    if not msg.from_user:
        return
    user_id = msg.chat.id
    USER_STATES.pop(user_id, None)
    LOGIN_STATES.pop(user_id, None)
    await register_user(user_id, msg.from_user.first_name or "User", msg.from_user.username)
    if not await has_access(user_id):
        await msg.reply_text(f"VIP Subscription required. Your ID: `{user_id}`")
        return
    stories = await get_all_stories()
    await msg.reply_text(
        f"⭐ **Welcome to Fast Copy & Story Library**\n"
        f"📚 மொத்த கதைகள் (Stories): `{len(stories)}`\n\n"
        f"🔹 கீழே உள்ள கதை பட்டனை கிளிக் செய்யவும்\n"
        f"🔹 அல்லது Telegram Link (`t.me/...`) / `@botusername` அனுப்பவும்:",
        reply_markup=await build_home_markup(user_id, 0),
    )


@bot.on_message(filters.command("admin") & filters.private)
async def admin_cmd(_: Client, msg: Message) -> None:
    if await is_admin(msg.chat.id):
        await msg.reply_text("**Admin Control Panel:**", reply_markup=await build_admin_markup())


@bot.on_message(filters.command("login") & filters.private)
async def login_cmd(_: Client, msg: Message) -> None:
    if await is_admin(msg.chat.id):
        LOGIN_STATES[msg.chat.id] = {"step": "PHONE"}
        await msg.reply_text("Country code-உடன் உங்கள் மொபைல் எண்ணை அனுப்பவும் (எ.கா: `+919876543210`):")


@bot.on_message(filters.command("plan") & filters.private)
async def plan_cmd(_: Client, msg: Message) -> None:
    if not msg.from_user:
        return
    uid = msg.chat.id
    if await is_admin(uid):
        parts = (msg.text or "").split()
        if len(parts) >= 3 and parts[1].isdigit():
            target_uid = int(parts[1])
            plan_name = parts[2].lower()
            days = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else 30
            exp_txt = await set_subscription(target_uid, plan_name, None if plan_name == "free" else days)
            await msg.reply_text(f"User `{target_uid}` -> Plan: **{plan_name.upper()}** | Expiry: `{exp_txt}`")
            return
        await msg.reply_text("Usage: `/plan <user_id> <vip|pro|free> <days>` (eg: `/plan 123456789 vip 30`)")
        return
    sub = await get_subscription(uid)
    active = await has_access(uid)
    await msg.reply_text(
        f"**Your Plan**\nPlan: **{(sub.get('plan') or 'free').upper()}**\n"
        f"Active: `{'Yes' if active else 'Locked'}`\nExpires: `{sub.get('expires_at') or 'N/A'}`"
    )


@bot.on_message(filters.command("newclone") & filters.private)
async def newclone_cmd(_: Client, msg: Message) -> None:
    if not await is_admin(msg.chat.id):
        return
    USER_STATES[msg.chat.id] = {"step": "CREATE_CLONE_BOT_TOKEN"}
    await msg.reply_text("🤖 புதிய பாட்டின் **BotFather Token**-ஐ அனுப்பவும்:")


@bot.on_message(filters.command("allow") & filters.private)
async def allow_cmd(_: Client, msg: Message) -> None:
    if not await is_admin(msg.chat.id):
        return
    parts = (msg.text or "").split()
    if len(parts) >= 2 and parts[1].isdigit():
        await set_user_allowed(int(parts[1]), 1)
        await msg.reply_text(f"User `{parts[1]}`-ku Access kodukkappattathu.")


@bot.on_message(filters.command("ban") & filters.private)
async def ban_cmd(_: Client, msg: Message) -> None:
    if not await is_admin(msg.chat.id):
        return
    parts = (msg.text or "").split()
    if len(parts) >= 2 and parts[1].isdigit():
        await set_user_allowed(int(parts[1]), 0)
        await msg.reply_text(f"User `{parts[1]}` access remove seiyappattathu.")


@bot.on_message(
    (filters.document | filters.audio | filters.voice | filters.video | filters.video_note | filters.photo | filters.animation | filters.sticker)
    & filters.private
)
async def media_share_handler(client: Client, msg: Message) -> None:
    if not msg.from_user:
        return
    user_id = msg.chat.id
    if not await has_access(user_id):
        await msg.reply_text(f"VIP Subscription required. Your ID: `{user_id}`")
        return
    file_path = await download_with_sem(asyncio.Semaphore(1), client, f"u_{user_id}", msg, folder="downloads")
    if file_path:
        ok = await upload_file(client, user_id, msg, file_path, delete_after=True)
        if not ok:
            await msg.reply_text("Media share panna mudiyala.")
    else:
        await msg.reply_text("Media download panna mudiyala.")


@bot.on_callback_query()
async def callback_router(client: Client, q: CallbackQuery) -> None:
    if (q.data or "").startswith("v7:"):
        parts = (q.data or "").split(":")
        if len(parts) == 3:
            act, uid = parts[1], int(parts[2])
            j = _V7_JOBS.get(uid)
            if not j:
                await q.answer("ஏற்கனவே முடிந்துவிட்டது", show_alert=False)
                return
            if act == "pause":
                j["paused"] = True
                await q.answer("⏸ Pause செய்யப்பட்டது", show_alert=False)
            elif act == "resume":
                j["paused"] = False
                await q.answer("▶️ தொடர்கிறது", show_alert=False)
            elif act == "cancel":
                j["cancelled"] = True; CANCEL_TASKS.add(uid)
                j["paused"] = False
                await q.answer("🛑 நிறுத்தப்படுகிறது...", show_alert=False)
            await _v7_refresh(uid, force=True)
        return
    if (q.data or "") == "sync_now":
        await q.answer("🔄 புதிய கதைகள் அப்டேட் ஆகிறது...", show_alert=False)
        await sync_source_bot(notify_uid=q.from_user.id)
        try:
            await q.message.edit_reply_markup(await build_home_markup(q.from_user.id, 0))
        except Exception:
            pass
        return
    try:
        await q.answer()
    except Exception:
        pass
    if not q.from_user or not q.message:
        return
    user_id = q.from_user.id
    data = q.data or ""
    if data == "noop":
        return
    if not await has_access(user_id):
        await client.send_message(user_id, f"Access denied. Your ID: `{user_id}`")
        return
    try:
        if data.startswith("pg:"):
            USER_STATES.pop(user_id, None)
            await q.message.edit_reply_markup(reply_markup=await build_home_markup(user_id, int(data.split(":", 1)[1])))
        elif data.startswith("st:"):
            story = await get_story_by_id(int(data.split(":", 1)[1]))
            if story:
                await send_story_card(client, user_id, story)
        elif data == "act:search":
            USER_STATES[user_id] = {"step": "SEARCH_STORY"}
            await client.send_message(user_id, "🔍 தேட வேண்டிய கதையின் பெயரை அனுப்பவும்:")
        elif data == "login:phone" and await is_admin(user_id):
            LOGIN_STATES[user_id] = {"step": "PHONE"}
            await client.send_message(user_id, "Country code-உடன் உங்கள் மொபைல் எண்ணை அனுப்பவும் (எ.கா: `+919876543210`):")
        elif data == "adm:clone" and await is_admin(user_id):
            src = await get_config("source_bot")
            if src:
                await client.send_message(user_id, f"🔄 `{src}` Sync ஆகிறது... (புதிய பாட் மாற்ற `@username` அனுப்பவும்)")
                asyncio.create_task(sync_source_bot(src, notify_uid=user_id))
            else:
                await client.send_message(user_id, "🔄 Clone செய்ய வேண்டிய Source Bot `@username` அனுப்பவும் (எ.கா: `@AkTamilStoryLibraryBot`):")
        elif data == "adm:panel" and await is_admin(user_id):
            await client.send_message(user_id, "**Admin Control Panel:**", reply_markup=await build_admin_markup())
        elif data == "adm:toggle_access" and await is_admin(user_id):
            cur = await get_config("access_mode", "public")
            await set_config("access_mode", "private" if cur == "public" else "public")
            await q.message.edit_reply_markup(reply_markup=await build_admin_markup())
        elif data == "adm:plan" and await is_admin(user_id):
        
            USER_STATES[user_id] = {"step": "SET_USER_PLAN"}
            await client.send_message(user_id, "Anuppunga: `<user_id> <vip|pro|free> <days>` (eg: `123456789 vip 30`)")
        elif data == "adm:newclone" and await is_admin(user_id):
            USER_STATES[user_id] = {"step": "CREATE_CLONE_BOT_TOKEN"}
            await client.send_message(user_id, "🤖 புதிய பாட்டின் **BotFather Token**-ஐ அனுப்பவும்:")
        elif data == "adm:stats" and await is_admin(user_id):
            async with aiosqlite.connect(DB_PATH, timeout=30) as db:
                u_cnt = (await (await db.execute("SELECT COUNT(*) FROM users")).fetchone())[0]
                s_cnt = (await (await db.execute("SELECT COUNT(*) FROM stories")).fetchone())[0]
                b_cnt = (await (await db.execute("SELECT COUNT(*) FROM cloned_bots")).fetchone())[0]
            src = await get_config("source_bot", "Not set")
            await client.send_message(
                user_id,
                f"**Bot Stats**\nSource: `{src}`\nStories: `{s_cnt}`\nUsers: `{u_cnt}`\nClone Bots: `{b_cnt}`",
                reply_markup=await build_admin_markup(),
            )
        elif data == "adm:broadcast" and await is_admin(user_id):
            USER_STATES[user_id] = {"step": "BROADCAST_MSG"}
            await client.send_message(user_id, "📢 அனைத்து பயனர்களுக்கும் அனுப்ப வேண்டிய மெசேஜை டைப் செய்யவும்:")
    except Exception as exc:
        log.exception("Callback error")
        await client.send_message(user_id, f"Button error: {exc}")


@bot.on_message(filters.text & filters.private)
async def text_handler(client: Client, msg: Message) -> None:
    if not msg.from_user:
        return
    user_id = msg.chat.id
    text = (msg.text or "").strip()
    if not text or text.startswith("/"):
        return

    login_state = LOGIN_STATES.get(user_id)
    if login_state and await is_admin(user_id):
        step = login_state.get("step")
        if step == "PHONE":
            clean_phone = re.sub(r"\s+", "", text)
            u_client = Client(f"otp_{user_id}_{int(time.time())}", api_id=API_ID, api_hash=API_HASH, in_memory=True, no_updates=True)
            try:
                await u_client.connect()
                sent = await u_client.send_code(clean_phone)
                LOGIN_STATES[user_id] = {"step": "OTP", "client": u_client, "phone": clean_phone, "phone_code_hash": sent.phone_code_hash}
                await msg.reply_text("OTP அனுப்பப்பட்டுள்ளது. அந்த OTP எண்ணை அனுப்பவும்:")
            except Exception as exc:
                LOGIN_STATES.pop(user_id, None)
                await msg.reply_text(f"Login error: {exc}")
            return
        if step == "OTP":
            u_client = login_state.get("client")
            code = "".join(ch for ch in text if ch.isdigit())
            try:
                await u_client.sign_in(login_state["phone"], login_state["phone_code_hash"], code)
                ss = await u_client.export_session_string()
                me = await u_client.get_me()
                await set_config("master_session", ss)
                await set_config("admin_id", str(user_id))
                LOGIN_STATES.pop(user_id, None)
                await u_client.disconnect()
                await msg.reply_text(f"**Master Login Success:** {me.first_name}", reply_markup=await build_admin_markup())
            except SessionPasswordNeeded:
                LOGIN_STATES[user_id]["step"] = "2FA"
                await msg.reply_text("உங்கள் Two-Step Password-ஐ அனுப்பவும்:")
            except Exception as exc:
                LOGIN_STATES.pop(user_id, None)
                await msg.reply_text(f"OTP error: {exc}")
            return
        if step == "2FA":
            u_client = login_state.get("client")
            try:
                await u_client.check_password(text)
                ss = await u_client.export_session_string()
                me = await u_client.get_me()
                await set_config("master_session", ss)
                await set_config("admin_id", str(user_id))
                LOGIN_STATES.pop(user_id, None)
                await u_client.disconnect()
                await msg.reply_text(f"**Master 2FA Login Success:** {me.first_name}", reply_markup=await build_admin_markup())
            except Exception as exc:
                LOGIN_STATES.pop(user_id, None)
                await msg.reply_text(f"2FA error: {exc}")
            return

    if not await has_access(user_id):
        await msg.reply_text(f"VIP Subscription required. Your ID: `{user_id}`")
        return

    state = USER_STATES.get(user_id)
    if state:
        step = state.get("step")
        if step == "CREATE_CLONE_BOT_TOKEN" and await is_admin(user_id):
            USER_STATES[user_id] = {"step": "CREATE_CLONE_SOURCE_BOT", "new_token": text}
            await msg.reply_text("🔗 Source Bot `@username` அல்லது சேனல்/குரூப் லிங்க் (`https://t.me/...`) அனுப்பவும்:")
            return
        if step == "CREATE_CLONE_SOURCE_BOT" and await is_admin(user_id):
            new_tok = state.get("new_token", "")
            USER_STATES.pop(user_id, None)
            ok, info = await create_new_clone_bot(new_tok, text)
            await msg.reply_text(f"Clone Bot Created: **{info}** (`{text}`)" if ok else f"Clone Bot Error: {info}")
            return
        if step == "SET_USER_PLAN" and await is_admin(user_id):
            USER_STATES.pop(user_id, None)
            parts = text.split()
            if len(parts) >= 2 and parts[0].isdigit():
                uid_t, pln = int(parts[0]), parts[1].lower()
                dys = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else 30
                exp_t = await set_subscription(uid_t, pln, None if pln == "free" else dys)
                await msg.reply_text(f"Updated User `{uid_t}` -> **{pln.upper()}** (`{exp_t}`)")
            else:
                await msg.reply_text("Format: `<user_id> <vip|pro|free> <days>`")
            return
        if step == "BROADCAST_MSG" and await is_admin(user_id):
            USER_STATES.pop(user_id, None)
            async with aiosqlite.connect(DB_PATH, timeout=30) as db:
                rows = await (await db.execute("SELECT user_id FROM users")).fetchall()
            ok = 0
            for (uid,) in rows:
                try:
                    await client.send_message(uid, text)
                    ok += 1
                    await asyncio.sleep(0.1)
                except Exception:
                    pass
            await msg.reply_text(f"Broadcast sent to `{ok}/{len(rows)}` users.")
            return
        if step == "SEARCH_STORY":
            USER_STATES.pop(user_id, None)
            matches = await get_all_stories(text)
            if not matches:
                await msg.reply_text(f"`{text}` peyaril story kidaikkala.", reply_markup=await build_home_markup(user_id, 0))
            else:
                await msg.reply_text(f"Search results for **{text}** (`{len(matches)}`):", reply_markup=await build_home_markup(user_id, 0, search=text))
            return
        if step == "WAITING_RANGE":
            m = re.match(r"^\s*(\d+)\s*-\s*(\d+)\s*$", text)
            if not m:
                await msg.reply_text("⚠️ தவறான ரேஞ்ச்! `1-10` என சரியாக அனுப்பவும்.")
                return
            start_ep, end_ep = int(m.group(1)), int(m.group(2))
            story = await get_story_by_id(state["story_id"])
            USER_STATES.pop(user_id, None)
            if story and start_ep <= end_ep:
                await execute_story_batch(client, msg, story, start_ep, end_ep)
            return

    rm = re.match(r"^\s*(\d+)\s*-\s*(\d+)\s*$", text)
    if rm:
        u = await register_user(user_id)
        last_sid = u.get("last_story_id")
        if last_sid:
            story = await get_story_by_id(int(last_sid))
            start_ep, end_ep = int(rm.group(1)), int(rm.group(2))
            if story and start_ep <= end_ep:
                await execute_story_batch(client, msg, story, start_ep, end_ep)
                return

    inv_m = re.search(r"https?://t\.me/(?:\+|joinchat/)[A-Za-z0-9_-]+", text)
    if inv_m:
        ss = await get_config("master_session")
        if not ss:
            await msg.reply_text("🔐 Master Login இல்லை! முதலில் `/login` செய்யவும்.")
            return
        inv_link = inv_m.group(0)
        st = await msg.reply_text("🔗 சேனல் லிங்க் செக் ஆகிறது (Joining channel)...")
        u_client = Client(
            f"join_{user_id}_{int(time.time() * 1000)}",
            api_id=API_ID,
            api_hash=API_HASH,
            session_string=ss,
            in_memory=True,
            no_updates=True,
        )
        try:
            await u_client.connect()
            try:
                chat = await u_client.join_chat(inv_link)
                join_note = "✅ சேனலில் ஜாயின் ஆகிவிட்டது!"
            except Exception as je:
                if "USER_ALREADY_PARTICIPANT" in str(je):
                    chat = await u_client.get_chat(inv_link)
                    join_note = "✅ ஏற்கனவே இந்த சேனலில் உள்ளீர்கள்!"
                elif "INVITE_REQUEST_SENT" in str(je):
                    await st.edit_text("⏳ Join Request அனுப்பப்பட்டுள்ளது. அட்மின் அப்ரூவ் செய்ததும் இந்த சேனலை ஆக்சஸ் செய்யலாம்.")
                    return
                else:
                    raise je

            last_id = 1
            try:
                async for lm in u_client.get_chat_history(chat.id, limit=1):
                    last_id = lm.id
                    break
            except Exception:
                pass

            clean_cid = str(chat.id).replace("-100", "")
            await st.edit_text(
                f"{join_note}\n\n"
                f"📢 **சேனல்:** `{chat.title}`\n"
                f"🆔 **ID:** `{chat.id}`\n"
                f"🔢 **கடைசி போஸ்ட் ID:** `{last_id}`\n\n"
                f"📥 **டவுன்லோட் செய்ய இந்த லிங்கை அனுப்பவும்:**\n"
                f"• கடைசி 5 போஸ்ட்: `https://t.me/c/{clean_cid}/{max(1, last_id-4)}-{last_id}`\n"
                f"• குறிப்பிட்ட போஸ்ட்: `https://t.me/c/{clean_cid}/{last_id}`"
            )
        except Exception as e:
            await st.edit_text(f"❌ சேனலில் ஜாயின் ஆக முடியவில்லை:\n`{e}`")
        finally:
            if u_client.is_connected:
                try:
                    await u_client.disconnect()
                except Exception:
                    pass
        return

    parsed_range = parse_tg_link_range(text)
    if parsed_range:
        ss = await get_config("master_session")
        if not ss:
            await msg.reply_text("🔐 Master Login இல்லை! Admin `/login` செய்யவும்.")
            return
        src_chat, start_id, end_id = parsed_range
        total_ids = (end_id - start_id) + 1
        CANCEL_TASKS.discard(user_id)
        cancel_kb = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel Download", callback_data="act:cancel")]])
        status = await msg.reply_text(
            f"⏳ **Link Download** (`{start_id}` - `{end_id}` | மொத்தம்: `{total_ids}`)...",
            reply_markup=cancel_kb if total_ids > 1 else None,
        )
        u_client = Client(
            f"share_{user_id}_{int(time.time() * 1000)}",
            api_id=API_ID,
            api_hash=API_HASH,
            session_string=ss,
            in_memory=True,
            no_updates=True,
            sleep_threshold=30,
        )
        try:
            await u_client.connect()
            try:
                await u_client.get_chat(src_chat)
            except Exception:
                async for _ in u_client.get_dialogs():
                    pass

            sent, failed, skipped = 0, 0, 0
            dl_sem = asyncio.Semaphore(1)

            for idx, mid in enumerate(range(start_id, end_id + 1), start=1):
                if user_id in CANCEL_TASKS:
                    CANCEL_TASKS.discard(user_id)
                    await status.edit_text(f"🛑 **Cancelled!** Sent: `{sent}/{total_ids}` • Failed: `{failed}`")
                    return
                try:
                    src_msg = await u_client.get_messages(src_chat, mid)
                except Exception as e:
                    print(f"[LINK FETCH ERR] {mid}: {e}", flush=True)
                    LAST_LINK_ERR[user_id] = f"Fetch: {e}"
                    failed += 1
                    continue

                if not src_msg or src_msg.empty or src_msg.service:
                    skipped += 1
                    continue

                ok = await send_any_message(client, u_client, user_id, src_msg, dl_sem, tag=f"lnk_{user_id}")
                if ok:
                    sent += 1
                else:
                    failed += 1

                if total_ids > 1 and (idx % 2 == 0 or idx == total_ids):
                    try:
                        await status.edit_text(
                            f"⏳ **Link Batch:** `{idx}/{total_ids}`\n✅ Sent: `{sent}` • ❌ Failed: `{failed}` • ⏭️ Skipped: `{skipped}`",
                            reply_markup=cancel_kb,
                        )
                    except Exception:
                        pass
                await asyncio.sleep(0.5)

            if total_ids == 1:
                if sent:
                    await status.edit_text("✅ வெற்றிகரமாக அனுப்பப்பட்டது!")
                elif skipped:
                    await status.edit_text("⚠️ இந்த லிங்கில் மெசேஜ் இல்லை அல்லது டெலிட் செய்யப்பட்டுள்ளது.")
                else:
                    await status.edit_text(f"❌ அனுப்ப முடியவில்லை.\nReason: `{LAST_LINK_ERR.get(user_id, 'Unknown')}`")
            else:
                await status.edit_text(
                    f"✅ **Link Batch Complete!**\nSent: `{sent}/{total_ids}` • Failed: `{failed}` • Skipped: `{skipped}`"
                )
        except Exception as exc:
            log.warning("Link share error: %s", exc)
            await status.edit_text(f"⚠️ Share error: `{exc}`")
        finally:
            if u_client.is_connected:
                try:
                    await u_client.disconnect()
                except Exception:
                    pass
        return

    if text.startswith("@"):
        new_src = text.strip().split()[0]
        await set_config("source_bot", new_src)
        stories = await get_all_stories()
        if not stories:
            st = await msg.reply_text(f"🔄 Active source `{new_src}` set aagivittathu! Pudhu bot stories Sync aagudhu...")
            added = await sync_source_bot(new_src)
            stories = await get_all_stories()
            await st.edit_text(
                f"✅ `{new_src}` Sync Complete! (`{added}` stories)",
                reply_markup=await build_home_markup(user_id, 0),
            )
        else:
            await msg.reply_text(
                f"✅ Active source `{new_src}` set aagivittathu (`{len(stories)}` stories):",
                reply_markup=await build_home_markup(user_id, 0),
            )
        return

    await msg.reply_text("👇 கீழே உள்ள கதை பட்டனைத் தேர்ந்தெடுக்கவும்:", reply_markup=await build_home_markup(user_id, 0))



SYNC_LOCK = asyncio.Lock()

def _build_sync_client(name: str, ss: Optional[str], no_updates: bool = True) -> Optional[Client]:
    if ss:
        return Client(name, api_id=API_ID, api_hash=API_HASH, session_string=ss, in_memory=True, no_updates=no_updates)
    for sfile in ("story_user_session", "my_account"):
        if os.path.exists(os.path.expanduser(f"~/{sfile}.session")):
            return Client(os.path.expanduser(f"~/{sfile}"), api_id=API_ID, api_hash=API_HASH, no_updates=no_updates)
    return None

async def sync_source_bot(source_username: Optional[str] = None, notify_uid: Optional[int] = None) -> int:
    if SYNC_LOCK.locked():
        if notify_uid:
            await bot.send_message(notify_uid, "⏳ Sync ஏற்கனவே நடந்து கொண்டிருக்கிறது...")
        return 0
    async with SYNC_LOCK:
        ss = await get_config("master_session")
        src = (source_username or await get_config("source_bot") or "@AkTamilStoryLibraryBot").strip() or "@AkTamilStoryLibraryBot"
        u_client = _build_sync_client(f"sync_{int(time.time() * 1000)}", ss, no_updates=True)
        if not u_client:
            if notify_uid:
                await bot.send_message(notify_uid, "⚠️ User session கிடைக்கவில்லை. முதலில் /login செய்யவும்.")
            return 0
        added = 0
        try:
            await u_client.connect()
            bot_user = await u_client.get_users(src.lstrip("@"))
            await safe_send(u_client, bot_user.id, "/start")
            await asyncio.sleep(2.2)
            seen_pages = set()
            for _ in range(45):
                menu = None
                async for m in u_client.get_chat_history(bot_user.id, limit=10):
                    if m.from_user and m.from_user.id == bot_user.id and buttons_of(m):
                        menu = m
                        break
                if not menu:
                    break
                btns = buttons_of(menu)
                page_sig = tuple(t.strip() for _, _, t in btns)
                if page_sig in seen_pages:
                    await asyncio.sleep(1.5)
                    async for m in u_client.get_chat_history(bot_user.id, limit=5):
                        if m.from_user and m.from_user.id == bot_user.id and buttons_of(m):
                            menu = m
                            btns = buttons_of(m)
                            page_sig = tuple(t.strip() for _, _, t in btns)
                            break
                    if page_sig in seen_pages:
                        break
                seen_pages.add(page_sig)
                for _, _, title in btns:
                    clean_t = title.strip()
                    if clean_t and not is_nav_button(clean_t):
                        await upsert_story(src, clean_t, clean_t, None)
                        added += 1
                nxt = next(((r, c) for r, c, title in btns if is_next_button(title)), None)
                if not nxt:
                    break
                await safe_click(menu, nxt[0], nxt[1], delay=1.8)
            log.info("Synced %s stories from %s", added, src)
            if notify_uid:
                await bot.send_message(notify_uid, f"✅ **Sync Complete!**\nSource: `{src}`\nSynced Stories: `{added}`")
        except Exception as exc:
            log.warning("Auto-sync error: %s", exc)
            if notify_uid:
                await bot.send_message(notify_uid, f"⚠️ Sync Error: `{exc}`")
        finally:
            if u_client.is_connected:
                try:
                    await u_client.disconnect()
                except Exception:
                    pass
        return added

async def _auto_sync_loop():
    return
    await asyncio.sleep(3)
    try:
        await set_config("source_bot", "@AkTamilStoryLibraryBot")
        await sync_source_bot()
    except Exception:
        pass

    while True:
        ss = await get_config("master_session")
        src = (await get_config("source_bot") or "@AkTamilStoryLibraryBot").strip()
        watcher = _build_sync_client(f"watch_{int(time.time() * 1000)}", ss, no_updates=False)
        if not watcher:
            await asyncio.sleep(60)
            continue
        trigger_event = asyncio.Event()
        try:
            await watcher.connect()
            bot_user = await watcher.get_users(src.lstrip("@"))

            @watcher.on_message()
            async def _on_src_update(_, m):
                if m.chat and m.chat.id == bot_user.id and m.from_user and m.from_user.id == bot_user.id:
                    trigger_event.set()

            while True:
                try:
                    await asyncio.wait_for(trigger_event.wait(), timeout=900)
                except asyncio.TimeoutError:
                    pass
                trigger_event.clear()
                if watcher.is_connected:
                    await watcher.disconnect()
                await sync_source_bot()
                break
        except Exception as exc:
            log.warning("Watcher loop retry: %s", exc)
            await asyncio.sleep(30)
        finally:
            if watcher.is_connected:
                try:
                    await watcher.disconnect()
                except Exception:
                    pass

async def main() -> None:
    await init_db()
    await bot.start()
    asyncio.create_task(_auto_sync_loop())
    me = await bot.get_me()
    log.info("Full Cloned Bot started as @%s", me.username)
    await idle()
    await bot.stop()



import asyncio as _aio
from pyrogram import Client as _Cli
_orig_send_photo = _Cli.send_photo
async def _safe_send_photo(self, chat_id, photo, *args, **kwargs):
    for attempt in range(3):
        try:
            return await _aio.wait_for(_orig_send_photo(self, chat_id, photo, *args, **kwargs), timeout=300)
        except Exception as exc:
            msg = str(exc)
            if "PHOTO_EXT_INVALID" in msg or "PHOTO_INVALID_DIMENSIONS" in msg:
                return await _aio.wait_for(self.send_document(chat_id, photo, caption=kwargs.get("caption"), reply_markup=kwargs.get("reply_markup")), timeout=300)
            if attempt < 2:
                await _aio.sleep(2.0 * (attempt + 1))
            else:
                raise
_Cli.send_photo = _safe_send_photo

_orig_save_file = _Cli.save_file
async def _safe_save_file(self, path, *args, **kwargs):
    for attempt in range(4):
        try:
            return await _aio.wait_for(_orig_save_file(self, path, *args, **kwargs), timeout=300)
        except Exception:
            if attempt < 3:
                await _aio.sleep(2.5 * (attempt + 1))
            else:
                raise
_Cli.save_file = _safe_save_file


from pyrogram import filters as _flt
from pyrogram.types import InlineKeyboardButton as _Btn, InlineKeyboardMarkup as _Markup

def _classic_dashboard_kb():
    return _Markup([
        [_Btn("📚 All Stories", callback_data="cm:home"), _Btn("🔍 Search", callback_data="cm:search")],
        [_Btn("▶️ Continue Reading", callback_data="cm:continue"), _Btn("💎 My Access", callback_data="cm:plan")],
        [_Btn("📦 Episode Guide", callback_data="cm:batch"), _Btn("❓ Help", callback_data="cm:help")],
        [_Btn("🏠 Main Menu", callback_data="cm:home")],
        [_Btn("⚙️ Admin Panel", callback_data="cm:admin")],
    ])

@bot.on_message(_flt.command(["menu", "dashboard"]) & _flt.private)
async def _classic_menu_cmd(client, msg):
    await msg.reply_text(
        "✨ **Classic Dashboard**",
        reply_markup=_classic_dashboard_kb(),
    )

@bot.on_callback_query(_flt.regex(r"^act:cancel$"), group=-1)
async def _cancel_dl_cb(client, q):
    CANCEL_TASKS.add(q.from_user.id)
    await q.answer("🛑 டவுன்லோட் நிறுத்தப்படுகிறது...", show_alert=True)

@bot.on_callback_query(_flt.regex(r"^cm:"), group=-1)
async def _classic_menu_cb(client, q):
    await q.answer()
    act = q.data.split(":", 1)[1]
    uid = q.from_user.id
    if act == "search":
        USER_STATES[uid] = {"step": "SEARCH_STORY"}
        await q.message.reply_text("🔍 தேட வேண்டிய கதையின் பெயரை அனுப்பவும்:")
    elif act == "continue":
        u = await register_user(uid)
        last_sid = u.get("last_story_id")
        story = await get_story_by_id(int(last_sid)) if last_sid else None
        if story:
            await send_story_card(client, uid, story)
        else:
            await q.message.reply_text("▶️ இன்னும் எந்தக் கதையும் தொடங்கவில்லை. `/start` மூலம் கதையைத் தேர்ந்தெடுக்கவும்.")
    elif act == "batch":
        await q.message.reply_text("📦 **Episode Guide:**\n1️⃣ கதையை செலக்ட் செய்யவும்\n2️⃣ எபிசோட் ரேஞ்ச் அனுப்பவும் (எ.கா: `1-10`)\n3️⃣ தேவை இல்லை என்றால் `❌ Cancel Download` கிளிக் செய்யலாம்.")
    elif act == "plan":
        sub = await get_subscription(uid)
        await q.message.reply_text(f"💎 **My Access**\nID: `{uid}`\nPlan: **{(sub.get('plan') or 'free').upper()}**")
    elif act == "help":
        await q.message.reply_text("❓ **Help**\n• `/start` - All Stories\n• `/menu` - Classic Dashboard\n• `/admin` - Admin Panel\n• `t.me/...` link - Direct Copy")
    elif act == "admin":
        if await is_admin(uid):
            await q.message.reply_text("⚙️ **Admin Panel:**", reply_markup=await build_admin_markup())
        else:
            await q.message.reply_text("⛔ Admin-க்கு மட்டுமே அனுமதி உள்ளது.")
    elif act == "home":
        stories = await get_all_stories()
        await q.message.reply_text(f"📚 **All Stories** (`{len(stories)}`)", reply_markup=await build_home_markup(uid, 0))

from pyrogram.types import Message as _SafeMsg

# === V7 ZERO-MISS ENGINE + LIVE PROGRESS BAR ===
import asyncio as _v7_aio, inspect as _v7_ins, os as _v7_os, re as _v7_re, time as _v7_time
from pyrogram import filters as _V7F
from pyrogram.errors import FloodWait as _V7FW
from pyrogram.handlers import CallbackQueryHandler as _V7CBH
from pyrogram.types import InlineKeyboardButton as _V7Btn, InlineKeyboardMarkup as _V7KM

_v7_os.makedirs("downloads", exist_ok=True)
for _tf in _v7_os.listdir("downloads"):
    try: _v7_os.remove(_v7_os.path.join("downloads", _tf))
    except Exception: pass

try:
    from pyrogram.session import Session as _V7S
    _V7S.WAIT_TIMEOUT, _V7S.MAX_RETRIES = 25, 5
    if not getattr(_V7S.invoke, "_v7p", 0):
        _v7_oi, _v7_sg = _V7S.invoke, _v7_ins.signature(_V7S.invoke)
        async def _v7_ni(self, *a, **kw):
            b = _v7_sg.bind(self, *a, **kw); b.apply_defaults()
            if "timeout" in b.arguments: b.arguments["timeout"] = 25
            if "retries" in b.arguments: b.arguments["retries"] = 5
            return await _v7_oi(*b.args, **b.kwargs)
        _v7_ni._v7p = 1; _V7S.invoke = _v7_ni
except Exception:
    pass

_V7_JOBS, _V7_MSG_UID, _V7_HOOKED = {}, {}, set()

async def _v7_no_copy(*a, **kw):
    raise RuntimeError("v7_direct_only")


def _v7_enrich_card_text(text: str, story: dict) -> str:
    if not text or not isinstance(story, dict):
        return text
    lang = (story.get("language") or story.get("lang") or "").strip()
    eps = story.get("total_episodes") or story.get("episodes_count") or story.get("total_eps")
    extra = []
    if lang and "language" not in text.lower() and "மொழி" not in text:
        extra.append(f"🌐 Language: {lang}")
    if eps and "total episodes" not in text.lower() and "எபிசோடு" not in text:
        extra.append(f"🎞️ Total Episodes: {eps}")
    if not extra:
        return text
    lines = text.splitlines()
    ins_at = next((i for i, l in enumerate(lines) if "ரேஞ்சை அனுப்பவும்" in l or "range" in l.lower()), len(lines))
    for item in extra:
        lines.insert(ins_at, item)
        ins_at += 1
    return "\n".join(lines)

def _v7_bar(pct: int) -> str:
    f = max(0, min(10, pct // 10))
    return "▓" * f + "░" * (10 - f) + f" {pct}%"

def _v7_kb(uid: int, paused: bool):
    pbtn = _V7Btn("▶️ Resume", callback_data=f"v7:resume:{uid}") if paused else _V7Btn("⏸ Pause", callback_data=f"v7:pause:{uid}")
    return _V7KM([[pbtn, _V7Btn("🛑 Cancel", callback_data=f"v7:cancel:{uid}")]])

async def _v7_refresh(uid: int, force: bool = False):
    j = _V7_JOBS.get(uid)
    if not j or not j.get("bot"): return
    now = _v7_time.monotonic()
    if not force and now - j["last"] < 4.0: return
    j["last"] = now
    st = "⏸ Pause ஆகியுள்ளது" if j["paused"] else ("🛑 நிறுத்தப்படுகிறது..." if j["cancelled"] else j["state"])
    txt = (
        f"🎧 {j['label']}\n"
        f"⬇️ Download: {_v7_bar(j['dl'])}\n"
        f"⬆️ Upload:   {_v7_bar(j['up'])}\n"
        f"📊 அனுப்பப்பட்டது: {j['sent']} | மிஸ்: {len(j['failed'])}\n"
        f"📌 {st}"
    )
    async with j["lock"]:
        try:
            if j["msg"] is None:
                j["msg"] = await j["bot"].send_message(uid, txt, reply_markup=_v7_kb(uid, j["paused"]))
            else:
                await j["msg"].edit_text(txt, reply_markup=_v7_kb(uid, j["paused"]))
        except Exception as _be:
            if "MESSAGE_NOT_MODIFIED" not in str(_be):
                print("V7_BAR_ERR:", _be, flush=True)

def _v7_sched(uid: int, kind: str, cur: int, tot: int):
    j = _V7_JOBS.get(uid)
    if not j or not tot: return
    j[kind] = min(100, int(cur * 100 / tot))
    if _v7_time.monotonic() - j["last"] >= 4.0:
        try: _v7_aio.get_running_loop().create_task(_v7_refresh(uid))
        except Exception: pass

async def _v7_cb(client, q):
    p = (q.data or "").split(":")
    if len(p) != 3: return
    act, uid = p[1], int(p[2])
    j = _V7_JOBS.get(uid)
    if not j:
        await q.answer("ஏற்கனவே முடிந்துவிட்டது", show_alert=False); return
    if act == "pause": j["paused"] = True; await q.answer("⏸ Pause செய்யப்பட்டது")
    elif act == "resume": j["paused"] = False; await q.answer("▶️ தொடர்கிறது")
    elif act == "cancel": j["cancelled"] = True; j["paused"] = False; await q.answer("🛑 நிறுத்தப்படுகிறது...")
    await _v7_refresh(uid, force=True)
    q.stop_propagation()

for _mn in ("send_audio", "send_video", "send_document"):
    _of = getattr(Client, _mn, None)
    if _of and not getattr(_of, "_v7w", 0):
        def _mk(fn):
            async def _w(self, *a, **kw):
                cid = a[0] if a else kw.get("chat_id")
                if cid in _V7_JOBS and "progress" not in kw:
                    kw["progress"] = lambda c, t: _v7_sched(cid, "up", c, t)
                return await fn(self, *a, **kw)
            _w._v7w = 1; return _w
        setattr(Client, _mn, _mk(_of))

_orig_erm = _SafeMsg.edit_reply_markup
async def _safe_erm(self, *a, **kw):
    try:
        return await _orig_erm(self, *a, **kw)
    except Exception as e:
        if "MESSAGE_NOT_MODIFIED" in str(e):
            return self
        raise
_SafeMsg.edit_reply_markup = _safe_erm

_orig_etx = _SafeMsg.edit_text
async def _safe_etx(self, *a, **kw):
    try:
        return await _orig_etx(self, *a, **kw)
    except Exception as e:
        if "MESSAGE_NOT_MODIFIED" in str(e):
            return self
        raise
_SafeMsg.edit_text = _safe_etx

if __name__ == "__main__":
    loop.run_until_complete(main())
