"""Look at an article page when the RSS item is missing something.

Video (only needed for trailers) is checked in order of trustworthiness:
  1. og:video / twitter:player meta tags
  2. JSON-LD VideoObject
  3. embeds/links inside the article body only (sidebar, related posts, header, footer, comments are ignored)
If nothing clear is found we return None and the post goes out without a video - never a guess.

Image: og:image / twitter:image.
"""
import json
import logging
import re
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from helper.parser import extract_youtube_url

log = logging.getLogger(__name__)

MAX_HTML = 3_000_000

_VIDEO_META = {"og:video", "og:video:url", "og:video:secure_url", "twitter:player", "twitter:player:stream"}
_IMAGE_META = ("og:image", "og:image:secure_url", "og:image:url", "twitter:image", "twitter:image:src")
_NOISE_SELECTORS = (
    "aside, nav, footer, header, form, script, style, "
    "[class*=sidebar], [id*=sidebar], [class*=related], [id*=related], "
    "[class*=comment], [id*=comment], [class*=widget], [class*=trending], [class*=popular], [class*=newsletter]"
)
_BODY_SELECTORS = (
    "article", "main", "[role=main]", ".entry-content", ".post-content", ".article-content", ".article-body",
)
# Where to look for the trailer embed: the same containers, plus sites that use their own names for the article
# body (Animate Times: div.news-content, MyAnimeList: div.news-container). Kept apart from _BODY_SELECTORS so the
# picture choice for those sites stays as it was.
_VIDEO_BODY_SELECTORS = _BODY_SELECTORS + (".news-content", ".news-container")


_BAD_IMG = ("icon", "pixel", "avatar", "emoji", "spacer", "logo", "1x1", "gravatar", "doubleclick", "adsystem",
            "/ads/", "banner-ad", "sprite", "placeholder", "loading", "badge", "button")


def _best_src(img) -> str:
    """The biggest version of an <img>: srcset / data-srcset largest width, then lazy-load attributes, then src."""
    for attr in ("srcset", "data-srcset", "data-lazy-srcset"):
        val = img.get(attr)
        if val:
            best, best_w = None, -1
            for part in val.split(","):
                bits = part.strip().split()
                if not bits:
                    continue
                w = int(bits[1][:-1]) if len(bits) > 1 and bits[1].endswith("w") and bits[1][:-1].isdigit() else 0
                if w > best_w:
                    best, best_w = bits[0], w
            if best:
                return best
    for attr in ("data-lazy-src", "data-src", "data-original", "src"):
        if img.get(attr) and not img[attr].startswith("data:"):
            return img[attr]
    return ""


_STILL_ALT = re.compile(r"先行カット|場面カット|カット|ビジュアル|キービジュ|ポスター|\bstills?\b|\bvisual\b|\bscene\b", re.I)


def _body_images(soup, base_url, limit=6) -> list:
    """Pictures inside the article body (key visuals, posters), largest version, in page order."""
    scope = None
    for sel in _BODY_SELECTORS:
        scope = soup.select_one(sel)
        if scope:
            break
    labelled_only = scope is None
    if scope is None:
        # no article container (PASH! PLUS, Animage Plus): only pictures that clearly belong to this article count:
        # labelled as stills ("先行カット①"), WordPress in-post images, or with the article's number in their address
        scope = soup
    ids = [x for x in re.findall(r"\d{4,}", base_url.split("//", 1)[-1].partition("/")[2])]
    out = []
    for img in scope.find_all("img"):
        if labelled_only and not (_STILL_ALT.search(img.get("alt") or "")
                                  or "wp-image-" in " ".join(img.get("class") or [])
                                  or any(f"/{i}/" in _best_src(img) for i in ids)):
            continue
        src = _best_src(img)
        if not src:
            continue
        url = urljoin(base_url, src)
        low = url.lower()
        path = low.split("//", 1)[-1].partition("/")[2]   # not the host: "oricon" contains "icon"
        if not low.startswith("http") or low.split("?")[0].endswith((".svg", ".gif")) or any(b in path for b in _BAD_IMG):
            continue
        try:
            w, h = int(img.get("width") or 0), int(img.get("height") or 0)
        except ValueError:
            w = h = 0
        # the width/height attributes are the DISPLAY size; a srcset that offers a big version overrides them
        big = max([int(x) for x in re.findall(r"\s(\d{3,5})w\b", img.get("srcset") or img.get("data-srcset") or "")]
                  or [0])
        if big < 600 and ((w and w < 300) or (h and h < 300)):
            continue
        if url not in out:
            out.append(url)
        if len(out) >= limit:
            break
    return out


def _find_video(soup):
    for tag in soup.find_all("meta"):
        key = (tag.get("property") or tag.get("name") or "").lower()
        if key in _VIDEO_META:
            url = extract_youtube_url(tag.get("content", ""))
            if url:
                return url, f"meta:{key}"

    for script in soup.find_all("script", type="application/ld+json"):
        text = script.string or script.get_text() or ""
        if "VideoObject" not in text:
            continue
        try:
            json.loads(text)
        except ValueError:
            continue
        url = extract_youtube_url(text)
        if url:
            return url, "json-ld"

    scope = None
    for sel in _VIDEO_BODY_SELECTORS:
        scope = soup.select_one(sel)
        if scope:
            break
    if scope is None:
        return None, None  # no identifiable article body: don't scan the whole page
    for noisy in scope.select(_NOISE_SELECTORS):
        noisy.decompose()
    url = extract_youtube_url(str(scope))
    return (url, "article-body") if url else (None, None)


def _find_image(soup, base_url):
    metas = {}
    for tag in soup.find_all("meta"):
        key = (tag.get("property") or tag.get("name") or "").lower()
        content = (tag.get("content") or "").strip()
        if key in _IMAGE_META and content and key not in metas:
            metas[key] = content
    for key in _IMAGE_META:
        if key in metas:
            return urljoin(base_url, metas[key])
    return None


def _find_text(soup) -> str:
    """The article's summary (og:description / description), for sites whose list pages have no text."""
    for key in ("og:description", "description", "twitter:description"):
        tag = soup.find("meta", attrs={"property": key}) or soup.find("meta", attrs={"name": key})
        if tag and (tag.get("content") or "").strip():
            return tag["content"].strip()
    return ""


def parse_page(page: str, base_url: str = ""):
    soup = BeautifulSoup(page, "html.parser")
    image = _find_image(soup, base_url)          # read the meta tags before _find_video trims the article body
    text = _find_text(soup)
    images = _body_images(soup, base_url)
    video, where = _find_video(soup)
    return {"video": video, "where": where, "image": image, "images": images, "text": text}


def parse_video_from_html(page: str):
    """Kept for tests: (youtube_url, where) or (None, None)."""
    r = parse_page(page)
    return r["video"], r["where"]


# ------------------------------------------------------------------ Crunchyroll News
# crunchyroll.com article pages are built by JavaScript (and refuse servers without WARP), so the HTML has no video
# and no pictures. The same service that serves the RSS feed also returns each article as JSON, video embed and
# pictures included, and doesn't block servers.
CR_STORY_API = "https://cr-news-api-service.prd.crunchyrollsvc.com/v1/en-US/stories"
_CR_URL = re.compile(r"^https?://(?:www\.)?crunchyroll\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?news/([^?#]+?)/?(?:[?#].*)?$", re.I)
_CR_SKIP = {"cardpanel", "article_banner_panel", "banner", "adv"}
_IMG_EXT = (".jpg", ".jpeg", ".png", ".webp")
_SIZE = re.compile(r"/(\d{2,5})x(\d{2,5})/")


def crunchyroll_slug(url: str):
    m = _CR_URL.match(url or "")
    return m.group(1) if m else None


def parse_crunchyroll_story(data: dict) -> dict:
    """{"video", "where", "image", "images"} from the article JSON. The video is only taken from embed blocks
    (a 'youtube' field), never from links in the text."""
    content = ((data or {}).get("story") or {}).get("content") or {}
    found = {"video": None, "images": []}

    def walk(node):
        if isinstance(node, dict):
            if node.get("component") in _CR_SKIP:
                return
            for key, val in node.items():
                if isinstance(val, str):
                    k = key.lower()
                    if not found["video"] and ("youtube" in k or "embed" in k or k == "video"):
                        found["video"] = extract_youtube_url(val)
                    elif k == "filename" and val.startswith("http") and val.lower().split("?")[0].endswith(_IMG_EXT):
                        m = _SIZE.search(val)
                        w, h = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
                        if (not m or (min(w, h) >= 300 and w <= 3 * h)) and val not in found["images"]:
                            found["images"].append(val)   # skips banners (2304x154) and small icons
                else:
                    walk(val)
        elif isinstance(node, list):
            for x in node:
                walk(x)

    walk(content.get("body"))
    thumb = (content.get("thumbnail") or {}).get("filename") or None
    return {"video": found["video"], "where": "crunchyroll-api" if found["video"] else None,
            "image": thumb, "images": found["images"][:6]}


async def _crunchyroll_info(client: httpx.AsyncClient, page_url: str):
    """Article info from Crunchyroll's JSON, or None (then the normal page lookup runs, as before)."""
    slug = crunchyroll_slug(page_url)
    if not slug:
        return None
    try:
        r = await client.get(CR_STORY_API, params={"slug": slug}, timeout=20,
                             headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
        if r.status_code != 200:
            log.info("Crunchyroll API answered HTTP %s for %s, using the page", r.status_code, slug[:80])
            return None
        data = r.json()
        if not ((data or {}).get("story") or {}).get("content"):
            return None
        return parse_crunchyroll_story(data)
    except Exception as e:
        log.info("Crunchyroll API failed for %s (%s: %s), using the page", slug[:80], type(e).__name__, e)
        return None


async def fetch_page_info(client: httpx.AsyncClient, page_url: str) -> dict:
    from helper.fetcher import HostBlocked, get_page  # late import: keep this module light

    host = page_url.split("/")[2] if "//" in page_url else page_url
    empty = {"video": None, "where": None, "image": None, "images": [], "status": ""}
    info = await _crunchyroll_info(client, page_url)
    if info:
        info["status"] = f"crunchyroll api ok, video {'found' if info['video'] else 'none'}"
        log.info("Page lookup %s -> video: %s (%s) | image: %s | body images: %d", page_url[:90],
                 info["video"] or "none", info["where"] or "-", "yes" if info["image"] else "no", len(info["images"]))
        return info
    try:
        r = await get_page(client, page_url)
        info = parse_page(r.text[:MAX_HTML], str(r.url))
    except HostBlocked:
        log.debug("Page lookup skipped (site blocks this server): %s", page_url)
        return {**empty, "status": f"{host} blocked (403)"}
    except Exception as e:
        log.warning("Page lookup failed for %s: %s: %s", page_url, type(e).__name__, e)
        return {**empty, "status": f"{host} error {type(e).__name__}"}
    info["status"] = f"{host} ok, video {'found (' + info['where'] + ')' if info['video'] else 'none'}"
    log.info("Page lookup %s -> video: %s (%s) | image: %s | body images: %d", page_url[:90], info["video"] or "none",
             info["where"] or "-", "yes" if info["image"] else "no", len(info["images"]))
    return info
