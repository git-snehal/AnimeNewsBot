import asyncio
import html
import io
import logging
import os
import shutil
import time
from contextlib import suppress
from datetime import datetime, timedelta

# Run from the bot's own folder, whatever folder systemd / pm2 / your shell starts it from: the database, cookies,
# downloads and logs are all relative paths.
os.chdir(os.path.dirname(os.path.abspath(__file__)))

import httpx  # noqa: E402
from pyrogram import Client, filters, idle  # noqa: E402
from pyrogram.enums import ParseMode  # noqa: E402
from pyrogram.errors import MessageNotModified  # noqa: E402

from config import (  # noqa: E402
    ADMIN_IDS, API_HASH, API_ID, BOT_TOKEN, CONTROL_GROUP_ID, COOKIES_PATH, RSS_FEEDS, TZ,
)
from helper.logfile import collect as collect_logs, setup_logging  # noqa: E402

setup_logging()

from database.db import Database  # noqa: E402
from helper import imdb, netflix, ui  # noqa: E402
from helper.commands import register_commands, set_admin_menu  # noqa: E402
from helper.downloader import (  # noqa: E402
    cleanup, cookie_summary, environment_info, purge_downloads, runtime_warnings, set_active_cfg)
from helper.fetcher import fetch_feed  # noqa: E402
from helper.news_job import broadcast_news_loop  # noqa: E402
from helper.parser import extract_youtube_url  # noqa: E402
from helper.startup import start_with_retry  # noqa: E402
from helper.state import state  # noqa: E402
from helper.stats import daily_stats_loop, day_bounds, day_report, week_report  # noqa: E402
from helper.trailer_test import clip_html, run_probe_report, run_trailer_test  # noqa: E402
from helper.updater import maybe_auto_update, report as update_report, restart_process, run_update  # noqa: E402

log = logging.getLogger("bot")

app = Client("anime_news_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)
db = Database()
admin_only = filters.user(ADMIN_IDS)
# where log files may be sent: private chats with an admin, or the admins-only control group
private_or_control = filters.private | (filters.chat(CONTROL_GROUP_ID) if CONTROL_GROUP_ID else filters.private)
HTML = ParseMode.HTML


def _is_admin(user) -> bool:
    return bool(user and user.id in ADMIN_IDS)


def _today_posts() -> int:
    return db.stats(*day_bounds(datetime.now(TZ).date()))["posted"]


async def _reply(message, text, **kw):
    return await message.reply_text(text, parse_mode=HTML, disable_web_page_preview=True, **kw)


# ------------------------------------------------------------------ everyone
@app.on_message(filters.private & filters.command("start"))
async def start_cmd(client, message):
    if _is_admin(message.from_user):
        await set_admin_menu(client, message.chat.id)  # makes sure this admin's "/" menu is up to date
        text, kb = ui.admin_menu(state, db, _today_posts(), message.from_user.first_name or "")
    else:
        text, kb = ui.public_start()
    await _reply(message, text, reply_markup=kb)


@app.on_message(filters.command("help"))
async def help_cmd(client, message):
    await _reply(message, ui.help_text(_is_admin(message.from_user)))


@app.on_message(filters.command("ping"))
async def ping_cmd(client, message):
    t = time.monotonic()
    m = await _reply(message, "🏓 <b>Pong!</b>")
    await m.edit_text(ui.ping_text((time.monotonic() - t) * 1000, state), parse_mode=HTML)


# ------------------------------------------------------------------ the /start control panel buttons
def _screen(key: str):
    """(text, keyboard) for one panel screen."""
    today = datetime.now(TZ).date()
    if key == "status":
        return ui.status_text(state, db, _today_posts()), ui.back_keyboard("ui:status")
    if key == "today":
        return day_report(db, today, title="Today so far"), ui.back_keyboard("ui:today")
    if key == "week":
        return week_report(db, today), ui.back_keyboard("ui:week")
    if key == "help":
        return ui.help_text(True), ui.back_keyboard()
    return None


@app.on_callback_query(filters.regex(r"^ui:"))
async def panel_cb(client, query):
    if not _is_admin(query.from_user):
        await query.answer("This panel is for the bot's admins.", show_alert=True)
        return
    key = query.data.split(":", 1)[1]
    toast = None
    if key == "fetch":
        if state.paused:
            toast = "Posting is paused. Resume first."
        else:
            state.wake.set()
            toast = "🔄 Checking the feeds now"
        key = "menu"
    elif key == "toggle":
        state.paused = not state.paused
        if not state.paused:
            state.wake.set()
        toast = "⏸ Posting paused" if state.paused else "▶️ Posting resumed"
        log.warning("Posting %s by admin %s (panel button)", "PAUSED" if state.paused else "resumed", query.from_user.id)
        key = "menu"
    screen = _screen(key)
    if screen is None:  # menu
        screen = ui.admin_menu(state, db, _today_posts(), query.from_user.first_name or "")
    text, kb = screen
    with suppress(MessageNotModified):
        await query.message.edit_text(text, parse_mode=HTML, reply_markup=kb, disable_web_page_preview=True)
    await query.answer(toast or ("Updated" if query.data.endswith(("status", "today", "week")) else None))


# ------------------------------------------------------------------ admins
@app.on_message(admin_only & filters.command("stats"))
async def stats_cmd(client, message):
    arg = (message.command[1].lower() if len(message.command) > 1 else "today")
    today = datetime.now(TZ).date()
    if arg in ("week", "7", "7d"):
        text = week_report(db, today)
    elif arg in ("yesterday", "y"):
        text = day_report(db, today - timedelta(days=1), title="Yesterday")
    else:
        text = day_report(db, today, title="Today so far")
    await _reply(message, text)


@app.on_message(admin_only & filters.command("status"))
async def status_cmd(client, message):
    await _reply(message, ui.status_text(state, db, _today_posts()), reply_markup=ui.back_keyboard("ui:status"))


@app.on_message(admin_only & filters.command("feeds"))
async def feeds_cmd(client, message):
    status = await _reply(message, ui.busy("Checking every feed…", "This takes up to a minute."))
    async with httpx.AsyncClient() as http:
        await asyncio.gather(*(fetch_feed(http, n, u, force=True) for n, u in RSS_FEEDS.items()))
    await status.edit_text(clip_html(ui.feeds_text(state.feeds)), parse_mode=HTML)


@app.on_message(admin_only & private_or_control & filters.command("logs"))
async def logs_cmd(client, message):
    """/logs · /logs trailers · /logs errors · /logs 6h · /logs trailers 24h"""
    text, desc, n = await asyncio.to_thread(collect_logs, message.command[1:])
    if not n:
        await _reply(message, ui.info("No log lines for that", desc))
        return
    f = io.BytesIO(text.encode("utf-8"))
    f.name = f"bot-logs-{datetime.now(TZ).strftime('%Y%m%d-%H%M')}.txt"
    await message.reply_document(f, caption=f"📄 <b>{html.escape(desc[:1].upper() + desc[1:])}</b>\n<i>{n:,} lines</i>",
                                 parse_mode=HTML)


@app.on_message(admin_only & filters.command("netflixtest"))
async def netflixtest_cmd(client, message):
    status = await _reply(message, ui.busy("Reading this week's Netflix lists…",
                                           "The first run checks a few hundred titles and can take several minutes."))
    try:
        async with httpx.AsyncClient() as http:
            res = await netflix.post_week(client, db, http, message.chat.id, force=True)
        if res and res["items"]:
            await status.edit_text(ui.done(f"Preview sent: {len(res['items'])} anime",
                                           f"Week ending {res['week']}. The channel gets this automatically every week."),
                                   parse_mode=HTML)
        else:
            await status.edit_text(ui.info("No anime in any country's Top 10 this week",
                                           f"Week ending {res and res['week']}. Nothing will be posted."), parse_mode=HTML)
    except Exception as e:
        log.exception("Netflix test failed")
        await status.edit_text(ui.fail("Netflix test failed", str(e)), parse_mode=HTML)


@app.on_message(admin_only & filters.command("imdbtest"))
async def imdbtest_cmd(client, message):
    status = await _reply(message, ui.busy("Checking airing shows and IMDb ratings…",
                                           "The first run downloads about 300 MB and can take several minutes."))
    try:
        async with httpx.AsyncClient() as http:
            text = await imdb.test_report(client, db, http, message.chat.id)
        await status.edit_text(clip_html(text), parse_mode=HTML)
    except Exception as e:
        log.exception("IMDb test failed")
        await status.edit_text(ui.fail("IMDb test failed", str(e)), parse_mode=HTML)


async def _restart_soon(client, delay: float = 3):
    await asyncio.sleep(delay)
    try:
        await client.stop(block=False)
    except Exception:
        pass
    restart_process()


@app.on_message(admin_only & filters.command("updateytdlp"))
async def updateytdlp_cmd(client, message):
    status = await _reply(message, ui.busy("Updating yt-dlp and the YouTube solver…", "This can take a couple of minutes."))
    res = await run_update(pre=False if "stable" in message.command[1:] else None)
    text = update_report(res)
    if res["ok"] and res["changed"]:
        text += "\n\n🔄 <b>Restarting to load the new version…</b>"
    elif res["ok"]:
        text += "\n\n<i>Nothing new to install. If downloads still fail, try /ytprobe.</i>"
    await status.edit_text(text, parse_mode=HTML)
    if res["ok"] and res["changed"]:
        await _restart_soon(client)


async def ytdlp_update_loop(client):
    """Once a day (and shortly after start): update yt-dlp; restart only when something actually changed."""
    await asyncio.sleep(45)
    while True:
        try:
            res = await maybe_auto_update()
            if res and res["ok"] and res["changed"]:
                for admin in ADMIN_IDS:
                    with suppress(Exception):
                        await client.send_message(admin, "🔄 <b>yt-dlp was updated automatically</b>\n\n"
                                                  + update_report(res) + "\n\n<i>Restarting now.</i>", parse_mode=HTML)
                await _restart_soon(client, 2)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("yt-dlp auto-update failed")
        await asyncio.sleep(6 * 3600)


@app.on_message(admin_only & filters.command("ytprobe"))
async def ytprobe_cmd(client, message):
    arg = message.command[1] if len(message.command) > 1 else ""
    url = extract_youtube_url(arg) or state.last_youtube_url or "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    status = await _reply(message, ui.busy("Trying different YouTube setups…", "JS runtime, client, cookies. Up to a minute."))
    try:
        await status.edit_text(await run_probe_report(url), parse_mode=HTML, disable_web_page_preview=True)
    except Exception as e:
        await status.edit_text(ui.fail("Probe crashed", str(e)), parse_mode=HTML)


@app.on_message(admin_only & filters.command("testtrailer"))
async def testtrailer_cmd(client, message):
    args = message.command[1:]
    send = any(a.lower() == "send" for a in args)
    arg = next((a for a in args if a.lower() != "send"), None)
    status = await _reply(message, ui.busy("Testing the trailer lookup…", "This can take up to a minute."))
    video = None
    try:
        async with httpx.AsyncClient() as http:
            text, video = await run_trailer_test(http, arg, send)
        await status.edit_text(text, parse_mode=HTML, disable_web_page_preview=True)
        if video:
            try:
                await message.reply_video(
                    video["path"], caption="✅ <b>Test download</b>", parse_mode=HTML, supports_streaming=True,
                    duration=video["duration"], width=video["width"], height=video["height"])
            except Exception as e:
                await _reply(message, ui.fail("Upload failed", str(e)))
    except Exception as e:
        await status.edit_text(ui.fail("Test crashed", str(e)), parse_mode=HTML)
    finally:
        if video:
            cleanup(video["path"])


@app.on_message(admin_only & filters.command("fetchnow"))
async def fetchnow_cmd(client, message):
    if state.paused:
        await _reply(message, ui.info("Posting is paused", "Send /resume first."))
        return
    state.wake.set()
    await _reply(message, "🔄 <b>Checking the feeds now</b>\n<i>New posts will appear in the channel shortly.</i>")


@app.on_message(admin_only & filters.command("pause"))
async def pause_cmd(client, message):
    state.paused = True
    log.warning("Posting PAUSED by admin %s (/pause)", message.from_user.id)
    await _reply(message, "⏸ <b>Posting paused</b>\n<i>Nothing is skipped: new articles are posted after /resume.</i>")


@app.on_message(admin_only & filters.command("resume"))
async def resume_cmd(client, message):
    state.paused = False
    state.wake.set()
    log.info("Posting resumed by admin %s (/resume)", message.from_user.id)
    await _reply(message, "▶️ <b>Posting resumed</b>\n<i>Checking the feeds now.</i>")


@app.on_message(admin_only & filters.private & filters.command("setcookies"))
async def set_cookies_cmd(client, message):
    doc = message.reply_to_message.document if message.reply_to_message else None
    if not doc:
        await _reply(message, ui.info("Reply to a cookies.txt file", "Send the file first, then reply to it with /setcookies."))
        return
    if doc.file_size and doc.file_size > 2 * 1024 * 1024:
        await _reply(message, ui.fail("That file is too large for a cookies file"))
        return
    try:
        tmp = await client.download_media(message.reply_to_message, file_name="downloads/cookies_upload.txt")
        shutil.move(tmp, COOKIES_PATH)
        set_active_cfg(None)          # new cookies: forget the old setup and let the bot search again
        state.last_probe_at = 0
        c = cookie_summary()
        if c.get("logged_in"):
            check = f"✅ Valid Google login inside ({c['cookies']} cookies)"
        else:
            check = "⚠️ No valid Google login found: export again while logged in"
        await _reply(message, f"🍪 <b>Cookies saved</b>\n<blockquote>{html.escape(check)}\n"
                              f"<code>{html.escape(os.path.abspath(COOKIES_PATH))}</code></blockquote>")
    except Exception as e:
        await _reply(message, ui.fail("Failed to save cookies", str(e)))


async def main():
    await start_with_retry(app, "anime_news_bot")
    await register_commands(app)
    log.info("Bot started. Admins: %s", ADMIN_IDS)
    removed = purge_downloads()
    if removed:
        log.info("Removed %d leftover files from the downloads folder", removed)
    try:
        for w in runtime_warnings(await asyncio.to_thread(environment_info)):
            log.warning("YouTube downloads: %s", w)
    except Exception:
        log.exception("Could not check the YouTube setup")
    tasks = [
        asyncio.create_task(broadcast_news_loop(app, db)),
        asyncio.create_task(daily_stats_loop(app, db)),
        asyncio.create_task(ytdlp_update_loop(app)),
        asyncio.create_task(netflix.netflix_loop(app, db)),
        asyncio.create_task(imdb.imdb_loop(app, db)),
    ]
    try:
        await idle()
    finally:
        for t in tasks:
            t.cancel()
        for t in tasks:
            with suppress(asyncio.CancelledError):
                await t
        db.checkpoint()   # bot.db alone is complete after a stop (no rows left behind in bot.db-wal)
        await app.stop()


if __name__ == "__main__":
    app.run(main())
