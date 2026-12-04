"""Daily / on-demand reports."""
import asyncio
import html
import logging
from datetime import date, datetime, timedelta

from pyrogram.enums import ParseMode

from config import ADMIN_IDS, DAILY_STATS, STATS_CHAT_ID, STATS_TIME, TZ

log = logging.getLogger(__name__)


def day_bounds(d: date):
    """Unix timestamps for [00:00, next 00:00) of a calendar day in the configured timezone."""
    start = datetime(d.year, d.month, d.day, tzinfo=TZ)
    nxt = d + timedelta(days=1)
    end = datetime(nxt.year, nxt.month, nxt.day, tzinfo=TZ)
    return int(start.timestamp()), int(end.timestamp())


def _esc(s: str) -> str:
    return html.escape(str(s), quote=False)


def _tree(rows: list) -> str:
    rows = [r for r in rows if r]
    return "\n".join(("└ " if i == len(rows) - 1 else "├ ") + r for i, r in enumerate(rows))


def day_report(db, d: date, title: str = None, all_time: bool = True) -> str:
    s = db.stats(*day_bounds(d))
    head = f"❖ <b>Anime News Bot</b>  ·  <i>{_esc(title or 'Report')}</i>"
    date_line = f"🗓 <b>{_esc(d.strftime('%A, %d %b %Y'))}</b>"
    if not s["posted"]:
        body = "<blockquote>No posts yet.</blockquote>"
    else:
        news = s["posted"] - s["media"] - s.get("ratings", 0) - s.get("netflix", 0)
        body = "<blockquote>" + f"<b>{s['posted']:,}</b> posts\n" + _tree([
            f"🎬 Trailers · <b>{s['media']}</b> ({s['with_video']} with video)" if s["media"] else "",
            f"⭐ IMDb ratings · <b>{s['ratings']}</b>" if s.get("ratings") else "",
            f"📺 Netflix chart · <b>{s['netflix']}</b>" if s.get("netflix") else "",
            f"🗞 News · <b>{news}</b>" if news else "",
        ]) + "</blockquote>"
    parts = [head, date_line, body]
    if s["posted"]:
        src = "\n".join(f"{_esc(name)} · <b>{n}</b>" for name, n in s["by_source"])
        parts.append("<b>📡 By source</b>\n" + f"<blockquote{' expandable' if len(s['by_source']) > 5 else ''}>{src}"
                                               "</blockquote>")
    extra = []
    if s["duplicates"]:
        extra.append(f"♻️ {s['duplicates']} duplicate{'s' if s['duplicates'] != 1 else ''} merged")
    if s["skipped"]:
        extra.append(f"⚠️ {s['skipped']} skipped after errors")
    if extra:
        parts.append("  ·  ".join(extra))
    if all_time:
        parts.append(f"<i>All-time: {db.total_posted():,} posts</i>")
    return "\n\n".join(parts)


def week_report(db, today: date) -> str:
    days, total, media = [], 0, 0
    for i in range(6, -1, -1):
        d = today - timedelta(days=i)
        s = db.stats(*day_bounds(d))
        days.append((d, s["posted"], s["media"]))
        total += s["posted"]
        media += s["media"]
    top = max((n for _, n, _ in days), default=0) or 1
    rows = []
    for d, n, m in days:
        filled = round(8 * n / top)
        bar = "▰" * filled + "▱" * (8 - filled)
        rows.append(f"<code>{d.strftime('%a %d')}</code> {bar} <b>{n}</b>" + (f"  🎬{m}" if m else ""))
    return "\n\n".join([
        "❖ <b>Anime News Bot</b>  ·  <i>Last 7 days</i>",
        "<blockquote>" + "\n".join(rows) + "</blockquote>",
        f"<b>{total:,}</b> posts this week  ·  🎬 {media} trailers  ·  ⌀ {total / 7:.1f}/day",
        f"<i>All-time: {db.total_posted():,} posts</i>",
    ])


def seconds_until(hhmm: str, now: datetime) -> float:
    h, m = (int(x) for x in hhmm.split(":"))
    target = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


async def daily_stats_loop(app, db):
    if not DAILY_STATS:
        return
    recipients = [STATS_CHAT_ID] if STATS_CHAT_ID else ADMIN_IDS
    while True:
        await asyncio.sleep(seconds_until(STATS_TIME, datetime.now(TZ)))
        try:
            today = datetime.now(TZ).date()
            text = day_report(db, today, title="Daily report")
            for chat in recipients:
                try:
                    await app.send_message(chat, text, parse_mode=ParseMode.HTML)
                except Exception as e:  # e.g. an admin who never pressed Start
                    log.warning("Could not send daily report to %s: %s", chat, e)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Daily report failed")
        await asyncio.sleep(61)  # make sure we don't fire twice in the same minute
