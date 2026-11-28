"""How the bot's own messages look: /start control panel, /help, /status, /feeds, /ping and friends.
Everything is Telegram HTML: bold titles, tree-style blocks inside quotes, long lists in tap-to-expand quotes."""
import html
import os
from datetime import datetime, timedelta, timezone

from pyrogram.types import InlineKeyboardButton as Button, InlineKeyboardMarkup as Keyboard

from config import (CHANNEL_ID, COOKIES_PATH, DAILY_STATS, DISCUSSION_LINK, DOWNLOAD_TRAILERS, IMDB_RATINGS,
                    NETFLIX_TOP10, PAGE_PROXY, POLL_INTERVAL, STATS_TIME, TIMEZONE, TZ)
from helper.commands import ADMIN_SECTIONS

BRAND = "❖ <b>Anime News Bot</b>"


# ------------------------------------------------------------------ small building blocks
def esc(s) -> str:
    return html.escape(str(s), quote=False)


def title(subtitle: str) -> str:
    return f"{BRAND}  ·  <i>{esc(subtitle)}</i>"


def tree(rows: list) -> str:
    rows = [r for r in rows if r]
    return "\n".join(("└ " if i == len(rows) - 1 else "├ ") + r for i, r in enumerate(rows))


def quote(body: str, expandable: bool = False) -> str:
    return f"<blockquote{' expandable' if expandable else ''}>{body}</blockquote>"


def on(flag) -> str:
    return "✅" if flag else "➖"


def num(n) -> str:
    return f"{n:,}"


def span(secs: float) -> str:
    secs = int(max(secs, 0))
    d, rem = divmod(secs, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    return f"{m}m" if m else f"{secs}s"


def ago(dt) -> str:
    if not dt:
        return "not yet"
    return span((datetime.now(timezone.utc) - dt).total_seconds()) + " ago"


def channel_url():
    if isinstance(CHANNEL_ID, str) and CHANNEL_ID.startswith("@"):
        return f"https://t.me/{CHANNEL_ID[1:]}"
    return None


def channel_buttons() -> list:
    row = []
    if channel_url():
        row.append(Button("📢 Open the channel", url=channel_url()))
    if DISCUSSION_LINK:
        row.append(Button("💬 Discussion", url=DISCUSSION_LINK))
    return row


# ------------------------------------------------------------------ /start
def public_start() -> tuple:
    text = "\n\n".join([
        BRAND,
        "Fresh anime news, official trailers, weekly <b>Netflix</b> charts and <b>IMDb</b> episode ratings, "
        "posted automatically to the channel.",
        quote(tree(["🎬 Trailers with the video attached", "📰 Each story posted once",
                    "📺 Netflix worldwide chart every week", "⭐ The best-rated episodes on IMDb"])),
    ])
    row = channel_buttons()
    return text, (Keyboard([row]) if row else None)


def _status_line(state, db, today_posts: int) -> str:
    head = "⏸ <b>Paused</b>" if state.paused else "🟢 <b>Running</b>"
    up = span((datetime.now(timezone.utc) - state.started_at).total_seconds())
    return quote(f"{head}  ·  up {up}\n" + tree([f"Last check · {ago(state.last_cycle_at)}",
                                                    f"Posted today · <b>{num(today_posts)}</b>"]))


def admin_menu(state, db, today_posts: int, name: str = "") -> tuple:
    text = "\n\n".join([
        title("Control panel"),
        f"Hi <b>{esc(name)}</b> 👋" if name else "Hi 👋",
        _status_line(state, db, today_posts),
        "<i>Pick a section below, or type / for every command.</i>",
    ])
    rows = [
        [Button("🩺 Status", callback_data="ui:status"), Button("📊 Today", callback_data="ui:today"),
         Button("📈 Week", callback_data="ui:week")],
        [Button("🔄 Fetch now", callback_data="ui:fetch"),
         Button("▶️ Resume" if state.paused else "⏸ Pause", callback_data="ui:toggle")],
        [Button("📖 All commands", callback_data="ui:help")],
    ]
    if channel_buttons():
        rows.append(channel_buttons())
    return text, Keyboard(rows)


def back_keyboard(refresh: str = None) -> Keyboard:
    row = [Button("« Back", callback_data="ui:menu")]
    if refresh:
        row.append(Button("🔄 Refresh", callback_data=refresh))
    return Keyboard([row])


# ------------------------------------------------------------------ /help
def help_text(is_admin: bool) -> str:
    if not is_admin:
        return "\n\n".join([title("Commands"), quote("/start — what this bot does\n/ping — is the bot online?")])
    parts = [title("Commands")]
    for section, cmds in ADMIN_SECTIONS:
        lines = []
        for cmd, _menu, desc, usage in cmds:
            lines.append(f"/{cmd} — {esc(desc)}" + (f"\n      <code>{esc(usage)}</code>" if usage else ""))
        parts.append(f"<b>{section}</b>\n" + quote("\n".join(lines)))
    parts.append("<i>Tap a command to send it.</i>")
    return "\n\n".join(parts)


# ------------------------------------------------------------------ /status
def status_text(state, db, today_posts: int) -> str:
    up = span((datetime.now(timezone.utc) - state.started_at).total_seconds())
    if state.paused:
        nxt = "after /resume"
    elif state.last_cycle_at:
        left = (state.last_cycle_at + timedelta(seconds=POLL_INTERVAL) - datetime.now(timezone.utc)).total_seconds()
        nxt = "any moment" if left <= 0 else f"in {span(left)}"
    else:
        nxt = "starting"
    head = "⏸ <b>Paused</b>" if state.paused else "🟢 <b>Running</b>"
    overview = quote(f"{head}  ·  up {up}\n" + tree([
        f"Last check · {ago(state.last_cycle_at)} ({state.last_cycle_found} new)",
        f"Next check · {nxt} (every {POLL_INTERVAL // 60} min)",
        f"Posted · <b>{num(today_posts)}</b> today · {num(db.total_posted())} all-time",
    ]))

    feeds = state.feeds
    ok = sum(1 for f in feeds.values() if f["ok"])
    if feeds:
        feed_lines = [f"{'✅' if f['ok'] else '❌'} {esc(n)} · " + (f"{f['entries']}" if f["ok"] else esc(_short_error(f)))
                      for n, f in sorted(feeds.items(), key=lambda kv: (kv[1]["ok"], kv[0]))]
        feed_block = f"<b>📡 Feeds</b>  <i>{ok}/{len(feeds)} working</i>\n" + quote("\n".join(feed_lines), expandable=True)
    else:
        feed_block = "<b>📡 Feeds</b>\n" + quote("<i>Not checked yet</i>")

    features = quote("\n".join([
        f"🎬 Trailers {on(DOWNLOAD_TRAILERS)}   🌐 Proxy {on(PAGE_PROXY)}   🍪 Cookies {on(os.path.exists(COOKIES_PATH))}",
        f"📺 Netflix {on(NETFLIX_TOP10)}   ⭐ IMDb {on(IMDB_RATINGS)}   📊 Report {on(DAILY_STATS)}"
        + (f" {esc(STATS_TIME)}" if DAILY_STATS else ""),
    ]))
    return "\n\n".join([title("Status"), overview, feed_block, "<b>⚙️ Features</b>\n" + features,
                        f"<i>🕒 {esc(datetime.now(TZ).strftime('%d %b, %H:%M'))} · {esc(TIMEZONE)}</i>"])


def _short_error(f: dict) -> str:
    e = f.get("error") or "failed"
    if "403" in e:
        return "blocked (403)"
    if "web page" in e:
        return "not a feed"
    return e[:40]


# ------------------------------------------------------------------ /feeds
def feeds_text(feeds: dict) -> str:
    ok = sum(1 for f in feeds.values() if f["ok"])
    good, bad = [], []
    for name, f in sorted(feeds.items()):
        if f["ok"]:
            host = f["url"].split("/")[2] if "//" in f["url"] else f["url"]
            via = " · via proxy" if "proxy" in f["url"] else ""
            good.append(f"✅ <b>{esc(name)}</b> · {f['entries']} items\n      <i>{esc(host)}{via}</i>")
        else:
            bad.append(f"❌ <b>{esc(name)}</b> · {esc(_short_error(f))}\n      <i>tried: {esc(', '.join(f['attempts']) or '-')}</i>")
    parts = [title("Feeds"), f"<b>{ok}/{len(feeds)}</b> feeds working"]
    if bad:
        parts.append("<b>⚠️ Not working</b>\n" + quote("\n".join(bad)))
    if good:
        parts.append("<b>📡 Working</b>\n" + quote("\n".join(good), expandable=len(good) > 4))
    return "\n\n".join(parts)


# ------------------------------------------------------------------ small replies
def ping_text(ms: float, state) -> str:
    up = span((datetime.now(timezone.utc) - state.started_at).total_seconds())
    return f"🏓 <b>Pong!</b>\n" + quote(tree([f"Response · <b>{ms:.0f} ms</b>", f"Online for · {up}",
                                             "Posting · " + ("paused ⏸" if state.paused else "active 🟢")]))


def busy(what: str, note: str = "") -> str:
    return f"⏳ <b>{esc(what)}</b>" + (f"\n<i>{esc(note)}</i>" if note else "")


def done(what: str, note: str = "") -> str:
    return f"✅ <b>{esc(what)}</b>" + (f"\n<i>{esc(note)}</i>" if note else "")


def info(what: str, note: str = "") -> str:
    return f"ℹ️ <b>{esc(what)}</b>" + (f"\n<i>{esc(note)}</i>" if note else "")


def fail(what: str, error: str = "") -> str:
    return f"❌ <b>{esc(what)}</b>" + (f"\n<code>{esc(error[:300])}</code>" if error else "")
