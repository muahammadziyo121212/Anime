# -*- coding: utf-8 -*-
"""AnimeHub: Anime Telegram boti + Mini App backend (aiogram 3 + aiohttp + sqlite)."""
import asyncio, hashlib, hmac, io, json, logging, os, time
from urllib.parse import parse_qsl

import aiosqlite
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType, ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import (ChatMemberUpdated, InlineKeyboardButton, InlineKeyboardMarkup,
                           KeyboardButton, Message, CallbackQuery, ReplyKeyboardMarkup, WebAppInfo)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("animehub")

BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_IDS = {int(x) for x in os.environ.get("ADMIN_IDS", "").replace(" ", "").split(",") if x}
DB_PATH = os.environ.get("DB_PATH", "anime.db")
PORT = int(os.environ.get("PORT", "8080"))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEBAPP_URL = (os.environ.get("WEBAPP_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")

bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()
router = Router()
dp.include_router(router)
db: aiosqlite.Connection = None  # type: ignore


# ───────────────────────── Ma'lumotlar bazasi ─────────────────────────
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, username TEXT, vip_until INTEGER DEFAULT 0, joined INTEGER);
CREATE TABLE IF NOT EXISTS animes(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT UNIQUE, genre TEXT DEFAULT '', year TEXT DEFAULT '',
  description TEXT DEFAULT '', poster TEXT DEFAULT '', created INTEGER);
CREATE TABLE IF NOT EXISTS episodes(id INTEGER PRIMARY KEY AUTOINCREMENT, anime_id INTEGER, number INTEGER, file_id TEXT,
  vip_only INTEGER DEFAULT 0, views INTEGER DEFAULT 0, created INTEGER, UNIQUE(anime_id, number));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""

async def q_all(sql, args=()):
    cur = await db.execute(sql, args)
    rows = await cur.fetchall()
    return [dict(zip([c[0] for c in cur.description], r)) for r in rows]

async def q_one(sql, args=()):
    rows = await q_all(sql, args)
    return rows[0] if rows else None

async def get_setting(key, default=""):
    r = await q_one("SELECT value FROM settings WHERE key=?", (key,))
    return r["value"] if r else default

async def set_setting(key, value):
    await db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    await db.commit()

async def upsert_user(u):
    await db.execute(
        "INSERT INTO users(id,name,username,joined) VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name, username=excluded.username",
        (u.id, u.full_name if hasattr(u, "full_name") else u.get("first_name", ""), getattr(u, "username", None) or (u.get("username") if isinstance(u, dict) else ""), int(time.time())))
    await db.commit()

async def is_vip(uid):
    r = await q_one("SELECT vip_until FROM users WHERE id=?", (uid,))
    return bool(r and r["vip_until"] > time.time())


# ───────────────────────── Yordamchilar ─────────────────────────
def episode_caption(a, number, vip_only=False):
    lines = [f"🎬 <b>{a['title']}</b>", f"📺 <b>{number}-qism</b>"]
    if a.get("genre"): lines.append(f"🎭 Janr: {a['genre']}")
    if a.get("year"): lines.append(f"📅 Yil: {a['year']}")
    if a.get("description"): lines.append(f"\n📝 {a['description'][:600]}")
    lines.append("\n🇺🇿 O'zbek tilida" + ("  |  👑 VIP" if vip_only else ""))
    lines.append("#anime " + " ".join("#" + g.strip().replace(" ", "_") for g in a.get("genre", "").split(",") if g.strip()))
    return "\n".join(lines)

def main_menu(uid):
    rows = []
    if WEBAPP_URL:
        rows.append([KeyboardButton(text="🌐 Anime katalogi", web_app=WebAppInfo(url=WEBAPP_URL + "/"))])
    rows.append([KeyboardButton(text="👑 VIP"), KeyboardButton(text="👤 Profil")])
    rows.append([KeyboardButton(text="ℹ️ Yordam")])
    if uid in ADMIN_IDS:
        if WEBAPP_URL:
            rows.append([KeyboardButton(text="🛠 Admin panel", web_app=WebAppInfo(url=WEBAPP_URL + "/?admin=1"))])
        rows.append([KeyboardButton(text="🔌 Guruhni uzish")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)

async def post_episode_to_group(ep_id):
    gid = await get_setting("group_id")
    if not gid:
        return False
    ep = await q_one("SELECT * FROM episodes WHERE id=?", (ep_id,))
    a = await q_one("SELECT * FROM animes WHERE id=?", (ep["anime_id"],))
    try:
        await bot.send_video(int(gid), ep["file_id"], caption=episode_caption(a, ep["number"], bool(ep["vip_only"])), protect_content=True)
        return True
    except Exception as e:
        log.warning("Guruhga yuborilmadi: %s", e)
        return False


# ───────────────────────── Bot: buyruqlar va menyular ─────────────────────────
@router.message(CommandStart())
async def cmd_start(m: Message):
    await upsert_user(m.from_user)
    await m.answer("🎌 <b>AnimeHub</b>ga xush kelibsiz!\n\nO'zbek tilidagi animelarni pastdagi <b>🌐 Anime katalogi</b> tugmasi orqali tomosha qiling.",
                   reply_markup=main_menu(m.from_user.id))

@router.message(F.text == "ℹ️ Yordam")
async def help_(m: Message):
    t = ("ℹ️ <b>Yordam</b>\n\n🌐 Katalog — barcha animelar, qidiruv va janrlar\n👑 VIP — maxsus qismlar va reklamasiz tomosha\n👤 Profil — VIP holatingiz")
    if m.from_user.id in ADMIN_IDS:
        t += ("\n\n🛠 <b>Admin:</b>\nVideo yuboring, izohiga yozing:\n<code>Nomi | Qism | Janr | Yil | Tavsif</code>\n"
              "Poster uchun rasm yuboring, izohiga anime nomini yozing.\nGuruhni ulash: botni maxfiy guruhga qo'shing.")
    await m.answer(t)

@router.message(F.text == "👤 Profil")
async def profile(m: Message):
    await upsert_user(m.from_user)
    r = await q_one("SELECT vip_until FROM users WHERE id=?", (m.from_user.id,))
    if r and r["vip_until"] > time.time():
        left = int((r["vip_until"] - time.time()) // 86400) + 1
        await m.answer(f"👤 <b>{m.from_user.full_name}</b>\n👑 VIP: faol ({left} kun qoldi)")
    else:
        await m.answer(f"👤 <b>{m.from_user.full_name}</b>\n👑 VIP: yo'q")

@router.message(F.text == "👑 VIP")
async def vip_info(m: Message):
    contact = await get_setting("vip_contact", "admin")
    price = await get_setting("vip_price", "Narx admin bilan kelishiladi")
    await m.answer(f"👑 <b>VIP obuna</b>\n\n✅ VIP qismlarni ko'rish\n✅ Yangi qismlarni birinchi bo'lib ko'rish\n\n💰 {price}\n📩 Olish uchun: {contact}")

@router.message(F.text == "🔌 Guruhni uzish")
async def disconnect_ask(m: Message):
    if m.from_user.id not in ADMIN_IDS: return
    gid = await get_setting("group_id")
    if not gid:
        return await m.answer("Hozir hech qanday guruh ulanmagan.")
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✅ Ha, uzish", callback_data="grp_off"),
                                                InlineKeyboardButton(text="❌ Yo'q", callback_data="grp_keep")]])
    await m.answer("Guruhni uzishni tasdiqlaysizmi? Bot guruhdan chiqib ketadi.", reply_markup=kb)

async def disconnect_group():
    gid = await get_setting("group_id")
    if gid:
        try: await bot.leave_chat(int(gid))
        except Exception as e: log.warning("leave_chat: %s", e)
    await set_setting("group_id", "")

@router.callback_query(F.data == "grp_off")
async def grp_off(c: CallbackQuery):
    if c.from_user.id not in ADMIN_IDS: return await c.answer()
    await disconnect_group()
    await c.message.edit_text("🔌 Guruh uzildi.")

@router.callback_query(F.data == "grp_keep")
async def grp_keep(c: CallbackQuery):
    await c.message.edit_text("Bekor qilindi.")

# Botni guruhga qo'shganda avtomatik ulash
@router.my_chat_member()
async def on_added(ev: ChatMemberUpdated):
    if ev.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP, ChatType.CHANNEL): return
    if ev.new_chat_member.status in ("member", "administrator"):
        if ev.from_user.id in ADMIN_IDS:
            await set_setting("group_id", str(ev.chat.id))
            try: await bot.send_message(ev.from_user.id, f"✅ Guruh ulandi: <b>{ev.chat.title}</b>\nEndi qo'shilgan videolar shu guruhga avtomatik yuboriladi.")
            except Exception: pass
        else:
            try: await bot.leave_chat(ev.chat.id)
            except Exception: pass
    elif ev.new_chat_member.status in ("left", "kicked"):
        if await get_setting("group_id") == str(ev.chat.id):
            await set_setting("group_id", "")

# Admin: video yuklash
@router.message(F.chat.type == ChatType.PRIVATE, F.video | F.document)
async def admin_video(m: Message):
    if m.from_user.id not in ADMIN_IDS: return
    media = m.video or m.document
    if m.document and not (m.document.mime_type or "").startswith("video"): return
    parts = [p.strip() for p in (m.caption or "").split("|")]
    if len(parts) < 2 or not parts[1].isdigit():
        return await m.answer("Izoh formati:\n<code>Nomi | Qism | Janr | Yil | Tavsif</code>")
    title, number = parts[0], int(parts[1])
    genre, year, desc = (parts + ["", "", ""])[2:5]
    a = await q_one("SELECT * FROM animes WHERE title=?", (title,))
    if not a:
        await db.execute("INSERT INTO animes(title,genre,year,description,created) VALUES(?,?,?,?,?)", (title, genre, year, desc, int(time.time())))
    else:
        await db.execute("UPDATE animes SET genre=COALESCE(NULLIF(?,''),genre), year=COALESCE(NULLIF(?,''),year), description=COALESCE(NULLIF(?,''),description) WHERE id=?",
                         (genre, year, desc, a["id"]))
    a = await q_one("SELECT * FROM animes WHERE title=?", (title,))
    await db.execute("INSERT INTO episodes(anime_id,number,file_id,created) VALUES(?,?,?,?) ON CONFLICT(anime_id,number) DO UPDATE SET file_id=excluded.file_id",
                     (a["id"], number, media.file_id, int(time.time())))
    await db.commit()
    ep = await q_one("SELECT id FROM episodes WHERE anime_id=? AND number=?", (a["id"], number))
    sent = await post_episode_to_group(ep["id"])
    await m.answer(f"✅ <b>{title}</b> — {number}-qism saqlandi." + ("\n📤 Guruhga yuborildi." if sent else "\n⚠️ Guruh ulanmagan, yuborilmadi."))

# Admin: poster
@router.message(F.chat.type == ChatType.PRIVATE, F.photo)
async def admin_poster(m: Message):
    if m.from_user.id not in ADMIN_IDS: return
    title = (m.caption or "").strip()
    a = await q_one("SELECT id FROM animes WHERE title=?", (title,))
    if not a:
        return await m.answer("Poster uchun izohga mavjud anime nomini aniq yozing.")
    await db.execute("UPDATE animes SET poster=? WHERE id=?", (m.photo[-1].file_id, a["id"]))
    await db.commit()
    await m.answer("🖼 Poster saqlandi.")


# ───────────────────────── Web API ─────────────────────────
def verify_init(init_data: str):
    try:
        data = dict(parse_qsl(init_data, keep_blank_values=True))
        got = data.pop("hash", "")
        check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(hmac.new(secret, check.encode(), hashlib.sha256).hexdigest(), got): return None
        if time.time() - int(data.get("auth_date", 0)) > 86400 * 3: return None
        return json.loads(data["user"])
    except Exception:
        return None

def api(admin=False):
    def deco(fn):
        async def wrapper(request: web.Request):
            user = verify_init(request.headers.get("X-Init-Data", ""))
            if not user:
                return web.json_response({"error": "auth"}, status=401)
            if admin and user["id"] not in ADMIN_IDS:
                return web.json_response({"error": "forbidden"}, status=403)
            request["user"] = user
            try:
                return web.json_response(await fn(request), dumps=lambda o: json.dumps(o, ensure_ascii=False))
            except web.HTTPException: raise
            except Exception as e:
                log.exception("API xato")
                return web.json_response({"error": str(e)}, status=500)
        return wrapper
    return deco

@api()
async def api_me(r):
    u = r["user"]
    await db.execute("INSERT INTO users(id,name,username,joined) VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name",
                     (u["id"], u.get("first_name", ""), u.get("username", ""), int(time.time())))
    await db.commit()
    row = await q_one("SELECT vip_until FROM users WHERE id=?", (u["id"],))
    return {"id": u["id"], "name": u.get("first_name", ""), "is_admin": u["id"] in ADMIN_IDS,
            "vip": row["vip_until"] > time.time(), "vip_until": row["vip_until"],
            "vip_price": await get_setting("vip_price"), "vip_contact": await get_setting("vip_contact")}

@api()
async def api_animes(r):
    q = r.query.get("q", "").strip().lower()
    rows = await q_all("SELECT a.*, (SELECT COUNT(*) FROM episodes e WHERE e.anime_id=a.id) AS eps FROM animes a ORDER BY a.id DESC")
    for a in rows:
        a["poster"] = f"/api/poster/{a['id']}" if a["poster"] else ""
    if q:
        rows = [a for a in rows if q in a["title"].lower() or q in a["genre"].lower()]
    genres = sorted({g.strip() for a in rows for g in a["genre"].split(",") if g.strip()})
    return {"animes": rows, "genres": genres}

@api()
async def api_anime(r):
    a = await q_one("SELECT * FROM animes WHERE id=?", (int(r.match_info["id"]),))
    if not a: raise web.HTTPNotFound()
    a["poster"] = f"/api/poster/{a['id']}" if a["poster"] else ""
    eps = await q_all("SELECT id,number,vip_only,views FROM episodes WHERE anime_id=? ORDER BY number", (a["id"],))
    return {"anime": a, "episodes": eps}

_poster_cache = {}
async def api_poster(r):
    a = await q_one("SELECT poster FROM animes WHERE id=?", (int(r.match_info["id"]),))
    if not a or not a["poster"]: raise web.HTTPNotFound()
    fid = a["poster"]
    if fid not in _poster_cache:
        buf = io.BytesIO()
        f = await bot.get_file(fid)
        await bot.download_file(f.file_path, buf)
        _poster_cache[fid] = buf.getvalue()
    return web.Response(body=_poster_cache[fid], content_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})

@api()
async def api_watch(r):
    body = await r.json()
    uid = r["user"]["id"]
    ep = await q_one("SELECT * FROM episodes WHERE id=?", (int(body["episode_id"]),))
    if not ep: raise web.HTTPNotFound()
    if ep["vip_only"] and not (await is_vip(uid) or uid in ADMIN_IDS):
        return {"ok": False, "reason": "vip"}
    a = await q_one("SELECT * FROM animes WHERE id=?", (ep["anime_id"],))
    await bot.send_video(uid, ep["file_id"], caption=episode_caption(a, ep["number"], bool(ep["vip_only"])), protect_content=True)
    await db.execute("UPDATE episodes SET views=views+1 WHERE id=?", (ep["id"],)); await db.commit()
    return {"ok": True}

# ── Admin API ──
@api(admin=True)
async def adm_stats(r):
    now = int(time.time())
    return {"users": (await q_one("SELECT COUNT(*) c FROM users"))["c"],
            "vips": (await q_one("SELECT COUNT(*) c FROM users WHERE vip_until>?", (now,)))["c"],
            "animes": (await q_one("SELECT COUNT(*) c FROM animes"))["c"],
            "episodes": (await q_one("SELECT COUNT(*) c FROM episodes"))["c"],
            "views": (await q_one("SELECT COALESCE(SUM(views),0) c FROM episodes"))["c"],
            "group_id": await get_setting("group_id"),
            "vip_price": await get_setting("vip_price"), "vip_contact": await get_setting("vip_contact")}

@api(admin=True)
async def adm_users(r):
    return {"users": await q_all("SELECT id,name,username,vip_until FROM users ORDER BY joined DESC LIMIT 200")}

@api(admin=True)
async def adm_vip(r):
    b = await r.json()
    uid, days = int(b["user_id"]), int(b["days"])
    cur = await q_one("SELECT vip_until FROM users WHERE id=?", (uid,))
    if not cur: return {"ok": False, "error": "Foydalanuvchi topilmadi (botga /start bosgan bo'lishi kerak)"}
    base = max(cur["vip_until"], int(time.time()))
    new = base + days * 86400 if days > 0 else 0
    await db.execute("UPDATE users SET vip_until=? WHERE id=?", (new, uid)); await db.commit()
    if days > 0:
        try: await bot.send_message(uid, f"👑 Sizga {days} kunlik VIP berildi!")
        except Exception: pass
    return {"ok": True}

@api(admin=True)
async def adm_settings(r):
    b = await r.json()
    for k in ("vip_price", "vip_contact"):
        if k in b: await set_setting(k, str(b[k]))
    return {"ok": True}

@api(admin=True)
async def adm_anime_save(r):
    b = await r.json()
    if b.get("id"):
        await db.execute("UPDATE animes SET title=?,genre=?,year=?,description=? WHERE id=?",
                         (b["title"], b.get("genre", ""), b.get("year", ""), b.get("description", ""), int(b["id"])))
    else:
        await db.execute("INSERT INTO animes(title,genre,year,description,created) VALUES(?,?,?,?,?)",
                         (b["title"], b.get("genre", ""), b.get("year", ""), b.get("description", ""), int(time.time())))
    await db.commit(); return {"ok": True}

@api(admin=True)
async def adm_anime_del(r):
    aid = int(r.match_info["id"])
    await db.execute("DELETE FROM episodes WHERE anime_id=?", (aid,))
    await db.execute("DELETE FROM animes WHERE id=?", (aid,)); await db.commit(); return {"ok": True}

@api(admin=True)
async def adm_episode_edit(r):
    b = await r.json()
    await db.execute("UPDATE episodes SET vip_only=? WHERE id=?", (1 if b.get("vip_only") else 0, int(r.match_info["id"]))); await db.commit()
    return {"ok": True}

@api(admin=True)
async def adm_episode_del(r):
    await db.execute("DELETE FROM episodes WHERE id=?", (int(r.match_info["id"]),)); await db.commit(); return {"ok": True}

@api(admin=True)
async def adm_repost(r):
    return {"ok": await post_episode_to_group(int(r.match_info["id"]))}

@api(admin=True)
async def adm_group_off(r):
    await disconnect_group(); return {"ok": True}

@api(admin=True)
async def adm_broadcast(r):
    text = (await r.json()).get("text", "").strip()
    if not text: return {"ok": False}
    ok = 0
    for u in await q_all("SELECT id FROM users"):
        try: await bot.send_message(u["id"], text); ok += 1
        except Exception: pass
        await asyncio.sleep(0.05)
    return {"ok": True, "sent": ok}

async def index_page(request):
    for p in (os.path.join(BASE_DIR, "web", "index.html"), os.path.join(BASE_DIR, "index.html")):
        if os.path.isfile(p): return web.FileResponse(p)
    return web.Response(text="index.html topilmadi", status=404)

async def health(request): return web.Response(text="ok")

def build_app():
    app = web.Application()
    g = app.router.add_get; p = app.router.add_post; d = app.router.add_delete
    g("/", index_page); g("/index.html", index_page); g("/health", health)
    g("/api/me", api_me); g("/api/animes", api_animes); g("/api/anime/{id}", api_anime); g("/api/poster/{id}", api_poster)
    p("/api/watch", api_watch)
    g("/api/admin/stats", adm_stats); g("/api/admin/users", adm_users)
    p("/api/admin/vip", adm_vip); p("/api/admin/settings", adm_settings); p("/api/admin/broadcast", adm_broadcast)
    p("/api/admin/anime", adm_anime_save); d("/api/admin/anime/{id}", adm_anime_del)
    p("/api/admin/episode/{id}", adm_episode_edit); d("/api/admin/episode/{id}", adm_episode_del)
    p("/api/admin/repost/{id}", adm_repost); p("/api/admin/group/disconnect", adm_group_off)
    return app


# ───────────────────────── Ishga tushirish ─────────────────────────
async def main():
    global db
    db = await aiosqlite.connect(DB_PATH)
    await db.executescript(SCHEMA); await db.commit()
    runner = web.AppRunner(build_app()); await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("Web server :%s, WEBAPP_URL=%s", PORT, WEBAPP_URL)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot, allowed_updates=["message", "callback_query", "my_chat_member"])

if __name__ == "__main__":
    asyncio.run(main())
