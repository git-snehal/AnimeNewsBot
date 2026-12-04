"""The slash-command menu, hardcoded. Everyone sees PUBLIC_COMMANDS; admins see every section below.
Each entry: (command, text in the "/" menu, text in /help, usage example or "")."""
import logging

from pyrogram.types import BotCommand, BotCommandScopeChat

from config import ADMIN_IDS, CONTROL_GROUP_ID

log = logging.getLogger(__name__)

PUBLIC_COMMANDS = [
    BotCommand("start", "🏠 Home"),
    BotCommand("help", "📖 All commands"),
    BotCommand("ping", "🏓 Is the bot online?"),
]

ADMIN_SECTIONS = [
    ("📊 Overview", [
        ("status", "🩺 Health, feeds and features", "health, feeds and features", ""),
        ("stats", "📊 Posts today · yesterday · week", "posts today", "/stats yesterday · /stats week"),
    ]),
    ("📡 Posting", [
        ("fetchnow", "🔄 Check the feeds right now", "check the feeds right now", ""),
        ("feeds", "📡 Test every feed", "test every feed: which work, which are blocked", ""),
        ("pause", "⏸ Pause posting", "pause posting (nothing is skipped)", ""),
        ("resume", "▶️ Resume posting", "resume posting", ""),
    ]),
    ("🎬 Trailers & YouTube", [
        ("testtrailer", "🎬 Test the trailer lookup", "test the trailer lookup", "/testtrailer [link] [send]"),
        ("ytprobe", "🧪 Find a working YouTube setup", "find a working YouTube setup", "/ytprobe [YouTube link]"),
        ("updateytdlp", "⬆️ Update yt-dlp and restart", "update yt-dlp + its solver, restart if needed",
         "/updateytdlp stable"),
        ("setcookies", "🍪 Update YouTube cookies", "reply to a cookies.txt file with this", ""),
    ]),
    ("✨ Netflix & IMDb", [
        ("netflixtest", "📺 Preview the Netflix chart", "preview this week's Netflix chart (sent to you)", ""),
        ("imdbtest", "⭐ Preview an IMDb rating post", "check IMDb matching, preview a rating card", ""),
    ]),
    ("🛠 Logs", [
        ("logs", "📄 Log file as .txt", "the log as a .txt file", "/logs trailers · /logs errors · /logs 6h"),
    ]),
]

ADMIN_COMMANDS = PUBLIC_COMMANDS + [BotCommand(cmd, menu) for _, cmds in ADMIN_SECTIONS for cmd, menu, _, _ in cmds]


async def set_admin_menu(app, chat_id: int) -> bool:
    try:
        await app.set_bot_commands(ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id))
        return True
    except Exception as e:
        # Telegram only allows this once the admin has opened the bot (pressed Start)
        log.warning("Could not set the admin menu for %s yet (%s). It is set when they send /start.", chat_id, e)
        return False


async def register_commands(app):
    await app.set_bot_commands(PUBLIC_COMMANDS)  # default scope: everybody
    for admin_id in ADMIN_IDS:
        await set_admin_menu(app, admin_id)
    if CONTROL_GROUP_ID:
        await set_admin_menu(app, CONTROL_GROUP_ID)
