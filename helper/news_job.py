import asyncio
import io
import logging
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

import httpx
from PIL import Image
from pyrogram.enums import ParseMode
from pyrogram.errors import MessageIdInvalid, Unauthorized
from pyrogram.types import InputMediaVideo

from config import (
    CHANNEL_ID,
    EXTRA_MIN_POPULARITY,
    EXTRA_PER_DAY,
    IMAGE_RELAY,
    MAX_POSTS_PER_CYCLE,
    PREVIEW_ALLOW,
    PREVIEW_MIN_POPULARITY,
    SHOW_NAME_STYLE,
    DOWNLOAD_TRAILERS,
    MAX_RETRIES,
    PAGE_VIDEO_FALLBACK,
    PIN_TRAILERS,
    PORTRAIT_IMAGES,
    POLL_INTERVAL,
    MERCH_MIN_POPULARITY,
    MERCH_PER_DAY,
    MERCH_POSTS,
    PREVIEW_COLLAGE,
    PREVIEW_POSTS,
    TZ,
    POST_DELAY,
    RSS_FEEDS,
    SEED_ON_FIRST_RUN,
    SHOW_SOURCE_BUTTON,
    SIGNATURE,
    SILENT_REGULAR_NEWS,
    YT_SEARCH_FALLBACK,
)
from helper import anilist, jpnews
from helper.cards import news_card
from helper.downloader import cleanup, download_trailer_verbose, explain, search_trailer
from helper import fetcher
from helper.fetcher import fetch_new_articles, get_page
from helper.formatter import build_post
from helper.pagevideo import fetch_page_info
from helper.parser import KIND_LABEL, KIND_NAME, MEDIA_KINDS, clean_text, enrich, not_anime, youtube_id
from helper.publish import _is_image, fetch_bytes, flood_safe, keyboard
from helper.samevideo import same_trailer
from helper.state import state
from database.db import story_view
from helper.story import related, tokens as story_tokens
from helper.translator import translate_if_needed

log = logging.getLogger(__name__)
_failures = defaultdict(int)


# ------------------------------------------------------------------ preparing
async def _prepare(article: dict, client=None, fetch_body: bool = True) -> dict:
    a = await _prepare_inner(article, client, fetch_body)
    return _finish(a)


def _finish(a: dict) -> dict:
    """What later posts from other outlets are compared with (helper/story.related), and the short / AMV flag."""
    names = list(a.get("show_names") or [])
    for n in (a.get("show"), a.get("jp_native")):
        if n and n not in names:
            names.insert(0, n)
    a["show_names"] = names
    raw = a.get("title") if a.get("title") != a.get("title_en") else ""
    a["match_text"] = (f"{a.get('title_en') or ''} {raw or ''} {a.get('show') or ''} "
                       f"{clean_text(a.get('body_html') or '')[:1500]}")
    a["flag"] = _flag(a)
    a.setdefault("popularity", 0)
    return a


_AMV = re.compile(r"(?<![A-Za-z])(?:MAD|AMV)(?![A-Za-z])|MAD\s*/\s*AMV|ＭＡＤ")
_SHORT = re.compile(r"\bshort\s+anim(?:e|ation)s?\b|\bmini\s+anime\b|\bchibi\s+anime\b|#shorts\b|ショートアニメ|ミニアニメ", re.I)


def _flag(a: dict):
    """'amv' for MAD / AMV edits, 'short' for YouTube Shorts and short / mini anime: posted only for popular shows,
    a few a day (EXTRA_MIN_POPULARITY, EXTRA_PER_DAY)."""
    text = f"{a.get('title') or ''} {a.get('title_en') or ''}"
    if _AMV.search(text):
        return "amv"
    if "/shorts/" in (a.get("link") or "") or "/shorts/" in (a.get("youtube_url") or "") or _SHORT.search(text):
        return "short"
    return None


async def _prepare_inner(article: dict, client=None, fetch_body: bool = True) -> dict:
    rules0 = RSS_FEEDS.get(article["source"])
    if fetch_body and client and isinstance(rules0, dict) and rules0.get("html_list") and not article.get("body_html"):
        # list-page sources have no text: the article page's summary and pictures (kept for the post, no 2nd fetch)
        info = await fetch_page_info(client, article["link"])
        text = re.sub(r"^\s*[【\[][^】\]]{1,20}[】\]]\s*", "", info.get("text") or "")   # "【アニメイトタイムズ】..."
        article = {**article, "page": info, "body_html": text,
                   "image_url": article.get("image_url") or info.get("image")}
    title = await asyncio.to_thread(translate_if_needed, clean_text(article["title"]))
    body = await asyncio.to_thread(translate_if_needed, clean_text(article["body_html"]))
    a = enrich(article, title, body)
    rules = RSS_FEEDS.get(article["source"])
    a["plain_header"] = bool(isinstance(rules, dict) and rules.get("plain_headers"))
    if isinstance(rules, dict) and rules.get("japanese"):
        return await _prepare_japanese(a, article["title"], client)
    if a.get("youtube_feed"):
        # Japanese uploads: 『Show』 ... use the show's official English name (AniList), else translate the name alone
        m = re.search(r"[『「]([^』」]{2,80})[』」]", article["title"])
        if m:
            native = re.sub(r"^(?:劇場版|TVアニメ|映画)\s*", "", m.group(1)).strip()
            media = await anilist.find_by_native(client, native) if client else None
            if media:
                _set_show(a, anilist.preferred_name(media, SHOW_NAME_STYLE), media)
            else:
                name = await asyncio.to_thread(translate_if_needed, native)
                if name and name != native:
                    _set_show(a, name.strip(" '\"“”"))
            return a
    if a.get("show") and client:
        # one show, one name: "Kusuriya no Hitorigoto" and "The Apothecary Diaries" are recognised as the same show,
        # so the same story from two sites is posted once. No exact AniList match -> keep the headline's name.
        media = await anilist.find_exact_show(client, a["show"])
        if media:
            t = media.get("title") or {}
            if SHOW_NAME_STYLE == "romaji" or t.get("english"):
                name = anilist.preferred_name(media, SHOW_NAME_STYLE)
            else:
                name = a["show"]   # AniList has no English title yet: keep the site's name for display
            if name and anilist.norm(name) != anilist.norm(a["show"]):
                log.info("Show name %r -> %r (AniList)", a["show"], name)
            _set_show(a, name or a["show"], media)
        elif a["kind"] == "preview" or _flag(a):
            media = await anilist.find_show(client, a["show"])   # only for the popularity check
            if media:
                a["popularity"] = media.get("popularity") or 0
    return a


async def _find_native(client, native: str):
    """The AniList entry for a Japanese show name, also when the site writes it a little differently:
    'とある暗部の少女共棲(アイテム)' (AniList: without the reading in brackets) or
    'スティール・ボール・ラン ジョジョの奇妙な冒険' (AniList: the two parts the other way round)."""
    media = await anilist.find_by_native(client, native)
    if media:
        return media
    bare = re.sub(r"[（(][^）)]*[）)]", "", native).strip()
    if bare and bare != native:
        media = await anilist.find_by_native(client, bare)
        if media:
            return media
    parts = [p for p in re.split(r"[\s　]+", bare or native) if len(p) >= 2]
    if len(parts) < 2:
        return None
    try:
        hits = await anilist.search(client, bare or native)
    except Exception:
        return None
    for h in hits:
        have = re.sub(r"[\s　]+", "", (h.get("title") or {}).get("native") or "")
        if have and all(p in have for p in parts):
            return h
    return None


_JP_LABEL = {"trailer": "Trailer Released", "teaser": "Teaser Released", "pv": "PV Released"}


async def _prepare_japanese(a: dict, jp_title: str, client) -> dict:
    """A Japanese article: the news type, episode and show come from the JAPANESE headline (helper/jpnews.py), the
    show's English name from AniList, the rest of the text is translated."""
    kind, _ = jpnews.classify(jp_title)
    ep, season = jpnews.episode(jp_title), jpnews.season(jp_title)
    a["jp_title"] = jp_title
    a["kind"], a["is_media"], a["video_hint"] = kind, kind in MEDIA_KINDS, None
    a["subtitle"], a["franchise"] = None, None
    a["episode"] = ep if kind == "preview" else None
    a["story_extra"] = [f"ep{ep}"] if kind == "preview" and ep else []
    if kind == "preview":
        a["label"] = (f"Season {season} · " if season else "") + f"Episode {ep} Preview"
    elif kind in MEDIA_KINDS:
        a["label"] = ("Official " if "公式" in jp_title else "") + _JP_LABEL[kind]
    elif kind == "date" and not a.get("date"):
        a["label"] = "Release Announced"   # 2027年秋に公開決定: a release without an exact date
    else:
        a["label"] = KIND_LABEL.get(kind)
    if kind is None:
        a["date"] = a["platform"] = None   # same rule as English plain news
        a["info"] = [x for x in (a.get("studio"),) if x]

    native = jpnews.native_show(jp_title)
    a["jp_native"] = native
    media = await _find_native(client, native) if (native and client) else None
    if media:
        _set_show(a, anilist.preferred_name(media, SHOW_NAME_STYLE), media)
    elif native:
        name = await asyncio.to_thread(translate_if_needed, native)
        _set_show(a, (name or native).strip(" '\"“”「」『』"))
    a["popularity"] = (media or {}).get("popularity") or 0
    a["search_name"] = a.get("show")
    return a


def _set_show(a: dict, name: str, media: dict = None):
    """`name` is what the post shows. Matching (same story from another site) uses AniList's romaji title when the
    show is known, so every way of writing the name gives the same story key."""
    a["show"] = name
    canonical = anilist.preferred_name(media, "romaji") if media else name
    a["story_tokens"] = " ".join(sorted(list(story_tokens(canonical or name)) + list(a.get("story_extra") or [])))
    a["search_name"] = name
    names = [name]
    if media:
        for n in anilist.names(media):
            # 'Seraph of the End: Vampire Reign' is written 'Seraph of the End' by most sites
            for v in (n, re.split(r"\s*[:：]\s*|\s+[-–—]\s+", n)[0]):
                if v not in names and len(v.split()) >= (1 if v == n else 2):
                    names.append(v)
        native = (media.get("title") or {}).get("native")
        if native:
            names.append(native)
        a["popularity"] = max(a.get("popularity") or 0, media.get("popularity") or 0)
        a["anilist_id"] = media.get("id")
        a["cover"] = media.get("bannerImage") or ((media.get("coverImage") or {}).get("extraLarge"))
    a["show_names"] = names


def _vid(a: dict):
    return youtube_id(a.get("youtube_url"))


def _hours(a: dict, b: dict) -> float:
    pa, pb = a.get("published"), b.get("published")
    return abs((pa - pb).total_seconds()) / 3600 if pa and pb else 0.0


def _same(a: dict, b: dict) -> bool:
    return related(story_view(a, _vid(a)), story_view(b, _vid(b)), _hours(a, b))


def group_stories(prepared: list) -> list:
    """Articles in this batch about the same story (any outlet) end up in one group, oldest first."""
    groups = []
    for a in prepared:
        for g in groups:
            if any(_same(m, a) for m in g):
                g.append(a)
                break
        else:
            groups.append([a])
    return groups


async def _page(candidate: dict, client) -> dict:
    """Article page info (video link, images), fetched at most once per article. YouTube items have no page."""
    if "page" not in candidate:
        if candidate.get("youtube_feed"):
            candidate["page"] = {"video": None, "image": None, "images": [], "status": "youtube item"}
        else:
            candidate["page"] = await fetch_page_info(client, candidate["link"])
    return candidate["page"]


async def _resolve(candidate: dict, client, want_video: bool, notes: list):
    """Fill in a missing video link and/or image from the article page."""
    need_video = want_video and PAGE_VIDEO_FALLBACK and not candidate["youtube_url"]
    need_image = not candidate.get("image_url")
    if not (need_video or need_image or (PORTRAIT_IMAGES and not candidate.get("youtube_feed"))):
        return
    info = await _page(candidate, client)
    if need_video:
        notes.append(f"page {info.get('status') or '?'}")
        if info["video"]:
            candidate["youtube_url"] = info["video"]
            candidate["video_from"] = f"article page ({info.get('where')})"
    if need_image and info["image"]:
        candidate["image_url"] = info["image"]


async def _portrait(candidate: dict, client):
    """A portrait picture (key visual / poster) from inside the article, if there is one. Wide preview images are
    what feeds and link previews give us; the real key visual is usually in the article body."""
    page = candidate.get("page") or {}
    for url in (page.get("images") or [])[:5]:
        data = await fetch_bytes(client, url, max_mb=10)
        if not data:
            continue
        try:
            w, h = Image.open(io.BytesIO(data)).size
        except Exception:
            continue
        if w >= 450 and 1.15 * w <= h <= 2.2 * w:
            log.info("Portrait image picked (%dx%d): %s", w, h, url[:100])
            return url, data
    return None


async def _alt_names(client, a: dict) -> list:
    """All names AniList knows for the show (English, romaji, synonyms) to make the YouTube search match."""
    name = a.get("show") or a.get("search_name")
    media = await anilist.find_show(client, name) if name else None
    names = anilist.names(media) if media else []
    if a.get("franchise") and a["franchise"] not in names:
        names.append(a["franchise"])   # live-action: "Golden Kamuy" when the full arc name isn't in the video title
    return names


# ------------------------------------------------------------------ sending
def _keyboard(a: dict):
    return keyboard([("🔗 Source", a["link"])] if SHOW_SOURCE_BUTTON else [])


_IMAGE_RELAY_URL = "https://external-content.duckduckgo.com/iu/?u="


async def _via_image_relay(client: httpx.AsyncClient, url: str):
    """The picture through DuckDuckGo's image proxy, for sites that refuse this server and Telegram (ORICON)."""
    if IMAGE_RELAY != "duckduckgo":
        return None
    try:
        r = await client.get(_IMAGE_RELAY_URL + quote(url, safe=""), timeout=30, follow_redirects=True,
                             headers={"User-Agent": "Mozilla/5.0"})
    except Exception as e:
        log.info("Image relay failed for %s: %s", url[:90], type(e).__name__)
        return None
    if r.status_code != 200 or not _is_image(r.content[:16]):
        return None
    log.info("Image fetched through the image relay: %s", url[:100])
    return r


async def _image_file(client: httpx.AsyncClient, url: str):
    """Download the image ourselves, for when Telegram can't fetch the URL (hotlink protection, redirects...)."""
    host = urlsplit(url).netloc
    # a site we already know refuses us: don't knock again (a refusal would also pause its page lookups for an hour)
    known_blocked = (fetcher._page_pref.get(host) == "relay"
                     or time.time() < fetcher._blocked_hosts.get(host, 0))
    r = None if not known_blocked else await _via_image_relay(client, url)
    if r is None:
        try:
            r = await get_page(client, url, timeout=20)
        except Exception:
            r = await _via_image_relay(client, url)
            if r is None:
                raise
    ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
    if not ctype.startswith("image/") and _is_image(r.content[:16]):
        ctype = "image/jpeg"   # mislabelled ("binary/octet-stream") but a real picture
    if not ctype.startswith("image/") or len(r.content) > 10 * 1024 * 1024:
        raise ValueError(f"not a usable image ({ctype}, {len(r.content)} bytes)")
    f = io.BytesIO(r.content)
    f.name = "image." + {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}.get(ctype, "jpg")
    return f


async def _send(app, client, a: dict, text: str, kb, video):
    """Returns (message, how_it_was_sent). Falls back video -> photo -> photo we upload ourselves -> a headline card
    we draw -> text. The card keeps posts visual when the site gives no usable picture (ANN / ORICON via Feedly)."""
    silent = SILENT_REGULAR_NEWS and not a["is_media"]
    common = dict(chat_id=CHANNEL_ID, parse_mode=ParseMode.HTML, reply_markup=kb, disable_notification=silent)

    attempts = []
    if video:
        attempts.append("video")
    if a.get("collage"):
        attempts.append("photo_upload")     # the preview-stills grid we drew: only exists as bytes
    if a.get("image_url"):
        attempts += ["photo", "photo_upload"]
    attempts += ["card", "text"]

    last_error = None
    for mode in attempts:
        try:
            if mode == "video":
                msg = await flood_safe(lambda: app.send_video(
                    video=video["path"], caption=text, supports_streaming=True,
                    duration=video["duration"], width=video["width"], height=video["height"], **common))
            elif mode == "photo":
                msg = await flood_safe(lambda: app.send_photo(photo=a["image_url"], caption=text, **common))
            elif mode == "photo_upload":
                if a.get("collage"):
                    f = io.BytesIO(a.pop("collage"))   # once: if Telegram refuses it, fall back to the normal image
                    f.name = "preview.jpg"
                elif a.get("image_bytes"):
                    f = io.BytesIO(a["image_bytes"])
                    f.name = "image.jpg"
                else:
                    f = await _image_file(client, a["image_url"])

                async def _up():
                    f.seek(0)
                    return await app.send_photo(photo=f, caption=text, **common)

                msg = await flood_safe(_up)
            elif mode == "card":
                data = await asyncio.to_thread(news_card, a.get("title_en") or a["title"], a.get("source") or "",
                                               a.get("label") or "", SIGNATURE)

                async def _card():
                    f = io.BytesIO(data)
                    f.name = "news.jpg"
                    return await app.send_photo(photo=f, caption=text, **common)

                msg = await flood_safe(_card)
            else:
                msg = await flood_safe(lambda: app.send_message(text=text, disable_web_page_preview=True, **common))
            return msg, mode
        except Unauthorized:
            raise   # the bot's login is gone: no other way of sending will work either
        except Exception as e:
            last_error = e
            log.warning("Sending as %s failed (%s), trying next option", mode, e)
    raise last_error


# ------------------------------------------------------------------ one story
def _mark_duplicates(db, group, skip=None):
    for a in group:
        if a is not skip:
            db.add_posted(a["link"], a["title"], source=a["source"], kind=a["kind"], status="duplicate",
                          story_tokens=a["story_tokens"], title_tokens=a["title_tokens"], video_id=_vid(a), article=a)


async def _find_video(client, group: list, notes: list):
    """(candidate with a YouTube link or None). Order: feed item, article pages, then YouTube search."""
    for cand in group:
        if cand["youtube_url"]:
            cand.setdefault("video_from", "YouTube channel feed" if cand.get("youtube_feed") else "feed item")
            return cand
    for cand in group:
        await _resolve(cand, client, want_video=True, notes=notes)
        if cand["youtube_url"]:
            return cand
    first = group[0]
    if not first["is_media"]:
        return None  # the headline isn't about a video: never guess one by searching
    if not YT_SEARCH_FALLBACK:
        notes.append("search off (YT_SEARCH_FALLBACK=false)")
        return None
    name = first.get("show") or first.get("search_name")
    if not name:
        notes.append("search skipped: no show name in the headline")
        return None
    alts = await _alt_names(client, first)
    kind = first["kind"] if first["kind"] in KIND_NAME else first.get("video_hint") or "trailer"
    found, why = await search_trailer(name, KIND_NAME.get(kind, "Trailer"), first["title_en"], first.get("published"), alts)
    if found:
        first["youtube_url"] = found["url"]
        first["video_from"] = f"YouTube search: {found['title']} ({found.get('channel') or '?'})"
        return first
    notes.append(f"search for {name!r}: {why or 'nothing'}")
    return None


async def _add_video_to_earlier_post(app, db, client, group: list, match: dict) -> bool:
    """An earlier post about this story went out as a photo; another outlet has the video: edit it into the post."""
    video, notes = None, []
    try:
        source = await _find_video(client, group, notes)
        if not source:
            log.warning("TRAILER MISS | %s | (earlier photo post) %s", group[0]["title_en"], " | ".join(notes))
            return False
        video, err = await download_trailer_verbose(source["youtube_url"])
        if not video:
            log.warning("TRAILER MISS | %s | download failed: %s", group[0]["title_en"], (err or "")[:200])
            return False
        media = InputMediaVideo(
            video["path"], caption=match["caption"], parse_mode=ParseMode.HTML, supports_streaming=True,
            duration=video["duration"], width=video["width"] or 0, height=video["height"] or 0)
        await flood_safe(lambda: app.edit_message_media(
            CHANNEL_ID, match["message_id"], media, reply_markup=_keyboard({"link": match["link"]})))
        db.mark_video_added(match["id"], youtube_id(source["youtube_url"]))
        log.info("TRAILER OK | %s | added to the earlier post (message %s) from %s", group[0]["title_en"],
                 match["message_id"], source.get("video_from"))
        return True
    except Unauthorized:
        raise
    except MessageIdInvalid:
        log.info("The earlier post (message %s) was deleted from the channel: video not added", match["message_id"])
        return False
    except Exception:
        log.exception("Could not add the video to the earlier post")
        return False
    finally:
        if video:
            cleanup(video["path"])


async def _which_video(db, group: list, client, match: dict):
    """A trailer article about a show that already had a trailer posted: find out which video this one is (feed
    item or article page, no search). A different video is a new story -> None; the same one -> the match."""
    if not (group[0]["is_media"] and match.get("video_id")) or any(_vid(c) for c in group):
        return match
    notes = []
    for cand in group:
        await _resolve(cand, client, want_video=True, notes=notes)
        if cand["youtube_url"]:
            break
    vid = next((_vid(c) for c in group if _vid(c)), None)
    if not vid or vid == match["video_id"]:
        return match
    first = group[0]
    again = db.find_story(first, vid)
    if not again:
        log.info("New video of a show that already had one, posting it: %s", first["title_en"])
    return again


async def _reupload_of(db, group: list, client):
    """The earlier post whose video is this same trailer uploaded by another channel (Japanese channel vs Aniplex
    USA, a subbed re-upload...), or None. Only posts of the same show and video type in the last 48h are compared."""
    vid = next((_vid(c) for c in group if _vid(c)), None)
    if not vid:
        return None
    first = group[0]
    for row in db.story_videos(first["story_tokens"], first["kind"], vid)[:5]:
        try:
            same, why = await same_trailer(client, vid, row["video_id"])
        except Exception as e:
            log.info("Same-trailer check failed (%s), treating as a new video", e)
            return None
        if same:
            log.info("Same trailer as the earlier post (%s = %s, %s), skipped: %s", vid, row["video_id"], why,
                     first["title_en"])
            return row
        log.info("Different video of the same show (%s vs %s: %s): %s", vid, row["video_id"], why, first["title_en"])
    return None


async def _download_image(client, url):
    data = await fetch_bytes(client, url, max_mb=10)
    if not data:
        return None
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        return img
    except Exception:
        return None


def _grid(images: list) -> bytes:
    """2-4 preview stills as one picture: 2x2 grid, big + two small, or two stacked (runs in a thread)."""
    from PIL import ImageOps
    gap, bg = 6, (18, 18, 18)
    n = len(images)
    if n >= 4:
        W, H = 1280, 720
        cw, ch = (W - gap) // 2, (H - gap) // 2
        boxes = [(0, 0, cw, ch), (cw + gap, 0, cw, ch), (0, ch + gap, cw, ch), (cw + gap, ch + gap, cw, ch)]
    elif n == 3:
        W, H = 1280, 720
        big = (W - gap) * 2 // 3
        small_w, small_h = W - big - gap, (H - gap) // 2
        boxes = [(0, 0, big, H), (big + gap, 0, small_w, small_h), (big + gap, small_h + gap, small_w, small_h)]
    else:
        W, H = 1280, 720 * 2 + gap
        boxes = [(0, 0, W, 720), (0, 720 + gap, W, 720)]
    canvas = Image.new("RGB", (W, H), bg)
    for img, (x, y, w, h) in zip(images, boxes):
        canvas.paste(ImageOps.fit(img.convert("RGB"), (w, h), Image.LANCZOS), (x, y))
    out = io.BytesIO()
    canvas.save(out, "JPEG", quality=90)
    return out.getvalue()


async def _preview_collage(primary: dict, client):
    """Episode previews come with several stills: put up to 4 of them in one picture (like a gallery post)."""
    page = await _page(primary, client)
    images = []
    for url in (page.get("images") or [])[:8]:
        img = await _download_image(client, url)
        if img is not None and img.width >= 400 and img.width >= img.height:   # stills are landscape
            images.append(img)
        if len(images) == 4:
            break
    if len(images) < 2:
        return None
    return await asyncio.to_thread(_grid, images)


async def _process_group(app, db, group: list, client):
    first = group[0]
    match = db.find_story(first, _vid(first))
    if match:
        match = await _which_video(db, group, client, match)
    if not match and first["is_media"]:
        match = await _reupload_of(db, group, client)
    if match:
        if (first["is_media"] and DOWNLOAD_TRAILERS and match["status"] == "posted" and not match["has_video"]
                and match["sent_as"] in ("photo", "photo_upload") and match["message_id"] and match["caption"]):
            await _add_video_to_earlier_post(app, db, client, group, match)
        _mark_duplicates(db, group)
        log.info("Same story already posted, skipped: %s", first["title_en"])
        return False
    if (first["kind"] == "merch" and MERCH_POSTS == "cap"
            and db.posted_today("merch", _today_start()) >= MERCH_PER_DAY):
        db.add_posted(first["link"], first["title"], source=first["source"], kind="merch", status="skipped")
        log.info("Skipped (merch: today's limit MERCH_PER_DAY=%d reached): %s", MERCH_PER_DAY, first["title_en"])
        return False
    if first.get("flag") and db.flagged_today(first["flag"], _today_start()) >= EXTRA_PER_DAY:
        db.add_posted(first["link"], first["title"], source=first["source"], kind=first["kind"], status="skipped")
        log.info("Skipped (%s: today's limit EXTRA_PER_DAY=%d reached): %s", first["flag"], EXTRA_PER_DAY,
                 first["title_en"])
        return False

    primary, video, notes = first, None, []
    try:
        want_video = DOWNLOAD_TRAILERS and (first["is_media"] or bool(first.get("video_hint")))
        if want_video:
            found = await _find_video(client, group, notes)
            if found and found.get("youtube_feed"):
                # an outlet's article about the same trailer reads better than the video description: use its text
                article = next((c for c in group if not c.get("youtube_feed")), None)
                if article:
                    article["youtube_url"], article["video_from"] = found["youtube_url"], found.get("video_from")
                    found = article
            if found:
                earlier = db.video_post(_vid(found))
                if earlier:
                    # another outlet's article about the same video (Voltron, Doom Breaker: 3-4 posts of one trailer)
                    _mark_duplicates(db, group)
                    log.info("Same video already posted (%s, \"%s\"), skipped: %s", _vid(found),
                             (earlier["headline"] or "")[:80], first["title_en"])
                    return False
                primary = found
                state.last_youtube_url = primary["youtube_url"]
                video, err = await download_trailer_verbose(primary["youtube_url"])
                if not video:
                    hint = explain(err or "")
                    notes.append(f"download failed: {(err or '?')[:160]}" + (f" -> {hint}" if hint else ""))
            else:
                primary = next((c for c in group if c.get("image_url")), first)
        if not video:
            await _resolve(primary, client, want_video=False, notes=notes)
            page_video = (primary.get("page") or {}).get("video")
            if (page_video and not want_video and DOWNLOAD_TRAILERS and PAGE_VIDEO_FALLBACK
                    and primary["kind"] != "preview" and not primary.get("youtube_feed")):
                # the headline isn't about a video, but the article has one in its text (JJK cast interview): attach it
                earlier = db.video_post(youtube_id(page_video), hours=12)
                if earlier:
                    # the video was posted a few hours ago: this is another outlet's take on that same news
                    _mark_duplicates(db, group)
                    log.info("Same video already posted (%s, \"%s\"), skipped: %s", youtube_id(page_video),
                             (earlier["headline"] or "")[:80], primary["title_en"])
                    return False
                video, err = await download_trailer_verbose(page_video)
                if video:
                    primary["youtube_url"] = page_video
                    log.info("Article video attached (%s): %s", (primary.get("page") or {}).get("where"),
                             primary["title_en"])
                else:
                    log.info("Article video could not be downloaded (%s): %s", (err or "?")[:120], primary["title_en"])
        if not video and primary["kind"] == "preview" and PREVIEW_COLLAGE and not primary.get("youtube_feed"):
            try:
                primary["collage"] = await _preview_collage(primary, client)
            except Exception as e:
                log.info("Preview collage failed (%s), using one image: %s", e, primary["title_en"])
        if not video and not primary.get("collage"):
            if PORTRAIT_IMAGES and not primary.get("youtube_feed"):
                pick = await _portrait(primary, client)
                if pick:
                    primary["image_url"], primary["image_bytes"] = pick
        if not primary.get("image_url"):
            primary["image_url"] = next((c["image_url"] for c in group if c.get("image_url")), None)
        if not primary.get("image_url"):
            # the site blocks us (ANN article pages): the show's AniList banner / poster instead of a text-only post
            primary["image_url"] = next((c["cover"] for c in group if c.get("cover")), None)

        text = build_post(primary)
        msg, mode = await _send(app, client, primary, text, _keyboard(primary), video)
        db.add_posted(
            primary["link"], primary["title"], source=primary["source"], kind=primary["kind"] or "news",
            has_video=(mode == "video"), story_tokens=primary["story_tokens"], title_tokens=primary["title_tokens"],
            message_id=getattr(msg, "id", None), sent_as=mode, caption=text, video_id=_vid(primary), article=primary,
        )
        _mark_duplicates(db, group, skip=primary)
        log.info("Posted [%s, %s]: %s", primary["kind"] or "news", mode, primary["title_en"])
        if want_video:
            if mode == "video":
                log.info("TRAILER OK | %s | from %s", primary["title_en"], primary.get("video_from", "?"))
            elif not primary["is_media"]:
                log.info("Optional video (article mentions a %s) not found for: %s", primary.get("video_hint"),
                         primary["title_en"])
            else:
                log.warning("TRAILER MISS | %s | sent as %s | %s", primary["title_en"], mode,
                            " | ".join(notes) or "video found but sending it failed")

        if PIN_TRAILERS and primary["is_media"]:
            try:
                await msg.pin(disable_notification=True)
            except Exception as e:
                log.warning("Pin failed: %s", e)

        await asyncio.sleep(POST_DELAY)
        return True
    except Unauthorized:
        raise
    except Exception:
        _failures[primary["link"]] += 1
        log.exception("Failed to post %s (attempt %d/%d)", primary["link"], _failures[primary["link"]], MAX_RETRIES)
        if _failures[primary["link"]] >= MAX_RETRIES:
            log.error("Giving up on %s", primary["link"])
            db.add_posted(primary["link"], primary["title"], source=primary["source"], status="skipped")
            _failures.pop(primary["link"], None)
        return False
    finally:
        if video:
            cleanup(video["path"])


# ------------------------------------------------------------------ the loop
def _skip_reason(a: dict):
    """Articles that are never posted: Hollywood animation filed under 'anime' by general entertainment sites
    (feeds with "anime_check": True), and episode previews when PREVIEW_POSTS is off."""
    rules = RSS_FEEDS.get(a["source"])
    if isinstance(rules, dict) and rules.get("anime_check"):
        why = not_anime(a["title_en"], clean_text(a.get("body_html", "")))
        if why:
            return f"not anime: {why}"
    if a["kind"] == "preview":
        if not PREVIEW_POSTS:
            return "episode preview, PREVIEW_POSTS=false"
        if not _popular(a, PREVIEW_MIN_POPULARITY):
            return f"episode preview of a smaller show ({a.get('popularity') or 0:,} AniList users < {PREVIEW_MIN_POPULARITY:,})"
    if a.get("flag") and not _popular(a, EXTRA_MIN_POPULARITY):
        return f"{a['flag']} of a smaller show ({a.get('popularity') or 0:,} AniList users < {EXTRA_MIN_POPULARITY:,})"
    if a["kind"] == "merch":
        if MERCH_POSTS == "off":
            return "merch, MERCH_POSTS=off"
        if MERCH_POSTS != "on" and (a.get("popularity") or 0) < MERCH_MIN_POPULARITY:
            return f"merch of a smaller show ({a.get('popularity') or 0:,} AniList users < {MERCH_MIN_POPULARITY:,})"
    return None


def _popular(a: dict, minimum: int) -> bool:
    """Enough AniList users, or on PREVIEW_ALLOW (any name the show goes by)."""
    if (a.get("popularity") or 0) >= minimum:
        return True
    allow = {anilist.key(anilist.strip_season(n)) for n in PREVIEW_ALLOW}
    mine = {anilist.key(anilist.strip_season(n)) for n in (a.get("show_names") or []) + [a.get("show") or ""] if n}
    return bool(allow & mine)


def _today_start() -> int:
    now = datetime.now(TZ)
    return int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


async def _sleep_or_wake():
    """Wait for the next poll, or until /fetchnow or /resume wakes the loop."""
    try:
        await asyncio.wait_for(state.wake.wait(), timeout=POLL_INTERVAL)
    except asyncio.TimeoutError:
        pass


async def _seed(db, articles: list, client=None) -> list:
    """A feed seen for the first time (new install, or a feed added later, like the YouTube channels): mark what it
    has right now as seen instead of posting its whole backlog. -> the articles that may be posted."""
    if not SEED_ON_FIRST_RUN:
        return articles
    known = db.sources_seen()
    keep, seeded = [], defaultdict(int)
    for article in articles:
        if article["source"] in known:
            keep.append(article)
            continue
        try:
            a = await _prepare(article, client, fetch_body=False)   # only marking as seen: no page fetch
            kind, tokens, ttokens = a["kind"], a["story_tokens"], a["title_tokens"]
        except Exception:
            kind, tokens, ttokens = None, None, None
        db.add_posted(article["link"], article["title"], source=article["source"], kind=kind,
                      status="seeded", story_tokens=tokens, title_tokens=ttokens)
        seeded[article["source"]] += 1
    for source, n in seeded.items():
        log.info("New feed %s: marked its %d current items as seen, nothing posted from it this time.", source, n)
    return keep


async def broadcast_news_loop(app, db):
    async with httpx.AsyncClient() as client:
        while True:
            state.wake.clear()
            if state.paused:
                log.info("Posting is paused (/resume to continue): skipping this feed check")
                await _sleep_or_wake()
                continue
            try:
                articles = await fetch_new_articles(client, db)
                state.last_cycle_at = datetime.now(timezone.utc)
                state.last_cycle_found = len(articles)
                articles = await _seed(db, articles, client)

                prepared = []
                for article in articles:
                    try:
                        a = await _prepare(article, client)
                    except Exception:
                        log.exception("Could not prepare %s", article["link"])
                        continue
                    why = _skip_reason(a)
                    if why:
                        db.add_posted(a["link"], a["title"], source=a["source"], kind=a["kind"], status="skipped")
                        log.info("Skipped (%s): %s", why, a["title_en"])
                        continue
                    prepared.append(a)

                posted, groups = 0, group_stories(prepared)
                log.info("Feed check: %d new articles, %d stories", len(articles), len(groups))
                for i, group in enumerate(groups):
                    if state.paused:  # /pause pressed mid-cycle: leave the rest for after /resume
                        break
                    if posted >= MAX_POSTS_PER_CYCLE:
                        # the rest stays unposted (not marked) and comes back next cycle: no bursts after a restart
                        log.info("MAX_POSTS_PER_CYCLE=%d reached: %d more stories wait for the next check",
                                 MAX_POSTS_PER_CYCLE, len(groups) - i)
                        break
                    if await _process_group(app, db, group, client):
                        posted += 1
                log.info("Feed check done: %d posted, next check in %ds", posted, POLL_INTERVAL)
                db.checkpoint()
            except Unauthorized as e:
                # SESSION_REVOKED / AUTH_KEY_UNREGISTERED: Telegram no longer accepts this bot's login. Nothing is
                # marked as skipped, so every story is posted once the login works again (new BOT_TOKEN + restart).
                log.critical("Telegram refuses the bot's login (%s). Nothing was posted or skipped. Create a new "
                             "BOT_TOKEN with @BotFather if it was revoked, delete the *.session file and restart.", e)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Error in broadcast loop")
            await _sleep_or_wake()
