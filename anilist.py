"""AniList (free GraphQL API, no key): every name a show goes by, posters, and what is airing right now.

Used by the trailer search (match English / romaji names), the Netflix chart (is this title an anime?) and the
IMDb rating posts (which shows to follow, and their posters). Rate limit is 90 requests/minute; we stay well below.
"""
import asyncio
import logging
import re
import time
import unicodedata

import httpx

log = logging.getLogger(__name__)

API = "https://graphql.anilist.co"
HEADERS = {"User-Agent": "AnimeNewsBot/3.0", "Content-Type": "application/json", "Accept": "application/json"}
FIELDS = ("id format status countryOfOrigin seasonYear startDate{year} title{romaji english native} synonyms "
          "coverImage{extraLarge large color} bannerImage siteUrl popularity isAdult genres tags{name rank}")
_lock = asyncio.Lock()
_last = 0.0
_cache = {}  # (query, vars) -> result, for this process


def norm(s: str) -> str:
    t = unicodedata.normalize("NFKD", s or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower().replace("’", "'")
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


_SEASON_SUFFIX = re.compile(
    r"[\s:\-–]*(?:\(?(?:season|part|cour|stage)\s*\d+\)?|\d+(?:st|nd|rd|th)\s+(?:season|part|cour)"
    r"|\d+(?:st|nd|rd|th)?(?:\s*[-–&]\s*\d+(?:st|nd|rd|th)?)?\s+stage"      # "1st STAGE", "2nd - 3rd STAGE"
    r"|\((?:19|20)\d\d\)"                                                    # "Ranma1/2 (2024)"
    r"|(?:second|third|fourth|fifth|final)\s+season|season\s+(?:two|three|four)|\bII+\b)\s*$", re.I)


def key(s: str) -> str:
    """Comparison key that ignores spaces and symbols: 'Ranma1/2' and 'Ranma ½' are the same."""
    return norm((s or "").replace("½", "12").replace("⁄", "")).replace(" ", "")


def strip_season(name: str) -> str:
    prev = None
    while name and prev != name:
        prev, name = name, _SEASON_SUFFIX.sub("", name).strip(" :-–")
    return name


def names(media: dict, strip: bool = True) -> list:
    """English, romaji and Latin-script synonyms, each also without a 'Season 2' style suffix (strip=True)."""
    out = []
    t = media.get("title") or {}
    for n in [t.get("english"), t.get("romaji"), *(media.get("synonyms") or [])]:
        if not n or not re.search(r"[A-Za-z]", n):
            continue
        for v in ((n, strip_season(n)) if strip else (n,)):
            if v and v not in out:
                out.append(v)
    return out


def preferred_name(media: dict, style: str = "english") -> str:
    """The one name a show is posted under: English (romaji if none yet) or romaji, without 'Season 2' suffixes."""
    t = media.get("title") or {}
    first, second = (t.get("romaji"), t.get("english")) if style == "romaji" else (t.get("english"), t.get("romaji"))
    name = first or second or ""
    return strip_season(name) or name


def display_name(media: dict) -> str:
    t = media.get("title") or {}
    return strip_season(t.get("english") or t.get("romaji") or "") or (t.get("english") or t.get("romaji") or "")


async def query(client: httpx.AsyncClient, q: str, variables: dict, cache: bool = True):
    global _last
    key = (q, repr(sorted(variables.items())))
    if cache and key in _cache:
        return _cache[key]
    async with _lock:
        for attempt in range(4):
            wait = 0.8 - (time.monotonic() - _last)
            if wait > 0:
                await asyncio.sleep(wait)
            _last = time.monotonic()
            try:
                r = await client.post(API, json={"query": q, "variables": variables}, headers=HEADERS, timeout=30)
            except httpx.TransportError as e:
                log.info("AniList request failed (%s), retrying", type(e).__name__)
                await asyncio.sleep(3 * (attempt + 1))
                continue
            if r.status_code == 429:
                await asyncio.sleep(int(r.headers.get("Retry-After", "30")) + 1)
                continue
            if r.status_code >= 500:
                await asyncio.sleep(3 * (attempt + 1))
                continue
            r.raise_for_status()
            data = r.json().get("data")
            if cache:
                _cache[key] = data
                if len(_cache) > 2000:
                    _cache.clear()
            return data
    raise RuntimeError("AniList did not answer")


async def search(client, name: str, per_page: int = 5) -> list:
    q = f"query($s:String,$n:Int){{Page(perPage:$n){{media(search:$s,type:ANIME,sort:SEARCH_MATCH){{{FIELDS}}}}}}}"
    data = await query(client, q, {"s": name[:100], "n": per_page})
    return (data or {}).get("Page", {}).get("media") or []


_exact_cache = {}


async def find_exact_show(client, name: str):
    """The anime whose English / romaji / synonym name is EXACTLY this one (ignoring case, punctuation and a
    'Season 2' suffix). Strict on purpose: a renamed show must never be merged with a different one. None if unsure
    or AniList doesn't answer."""
    want = norm(strip_season(name or ""))
    if len(want) < 3:
        return None
    if want in _exact_cache:
        return _exact_cache[want]
    try:
        hits = await search(client, strip_season(name))
    except Exception as e:
        log.info("AniList lookup failed for %r: %s", name, e)
        return None   # not cached: try again next time
    found = None
    for h in hits:
        if want in {norm(strip_season(n)) for n in names(h, strip=False)}:
            found = h
            break
    _exact_cache[want] = found
    if len(_exact_cache) > 3000:
        _exact_cache.clear()
    return found


async def find_show(client, name: str):
    """The anime a headline's show name refers to: a search hit that has this exact name (any language/synonym),
    else the top hit if its main title shares most words with the name. None when unsure."""
    if not name:
        return None
    try:
        hits = await search(client, name)
    except Exception as e:
        log.info("AniList lookup failed for %r: %s", name, e)
        return None
    want = norm(strip_season(name))
    for h in hits:
        if want in {norm(n) for n in names(h)}:
            return h
    if hits:
        a, b = set(want.split()), set(norm(display_name(hits[0])).split())
        if a and b and len(a & b) / min(len(a), len(b)) >= 0.8:
            return hits[0]
    return None


_FILM_FORMATS = {"MOVIE", "SPECIAL", "ONA", "OVA"}
_TV_FORMATS = {"TV", "TV_SHORT", "ONA"}


def _squash(s: str) -> str:
    return re.sub(r"[\s・:：\-–—!！?？、。「」『』()（）\[\]]+", "", s or "").lower()


async def find_by_native(client, native: str):
    """Japanese / Chinese / Korean title from an official upload -> the AniList entry with that native title."""
    want = _squash(native)
    if len(want) < 2:
        return None
    try:
        hits = await search(client, native)
    except Exception as e:
        log.info("AniList lookup failed for %r: %s", native, e)
        return None
    exact, close = [], []
    for h in hits:
        have = _squash((h.get("title") or {}).get("native"))
        if have and have == want:
            exact.append(h)
        elif have and len(want) >= 4 and (want in have or have in want):
            close.append(h)
    # several entries can carry the same name (the 2016 Jump Festa special is also natively 'ブラッククローバー'):
    # take the main, most popular one
    pick = exact or close
    return max(pick, key=lambda h: h.get("popularity") or 0) if pick else None


async def exact_title(client, title: str, is_film: bool = None, min_popularity: int = 2000):
    """Netflix titles: an anime (JP / CN / KR) whose English, romaji or synonym title is exactly this one, of the
    right kind (film / series; never a music video) and known to enough AniList users. Full names only: 'Lupin'
    must not match 'Lupin III'."""
    try:
        hits = await search(client, title)
    except Exception as e:
        log.info("AniList lookup failed for %r: %s", title, e)
        raise
    want = norm(title)
    for h in hits:
        if h.get("countryOfOrigin") not in ("JP", "CN", "KR") or (h.get("popularity") or 0) < min_popularity:
            continue
        fmt = h.get("format")
        if is_film is True and fmt not in _FILM_FORMATS or is_film is False and fmt not in _TV_FORMATS \
                or fmt not in _FILM_FORMATS | _TV_FORMATS:
            continue
        t = h.get("title") or {}
        main = {norm(t.get("english")), norm(t.get("romaji"))} - {""}
        one_word = len(want.split()) < 2
        if want in main:
            # a one-word title ("Girl", "Twilight") is only an anime if it's a well-known one
            if not one_word or (h.get("popularity") or 0) >= 30000:
                return h
        elif not one_word and want in {norm(n) for n in names(h, strip=False)}:
            return h   # alternative names only count when they are at least two words
    return None


async def airing(client, count: int = 60) -> list:
    """The most popular anime airing right now (TV / ONA), with their prequels so seasons can be traced back."""
    q = (f"query($p:Int){{Page(page:$p,perPage:50){{media(type:ANIME,status:RELEASING,format_in:[TV,ONA,TV_SHORT],"
         f"sort:POPULARITY_DESC){{{FIELDS} relations{{edges{{relationType node{{id type format title{{romaji english}} "
         f"synonyms startDate{{year}}}}}}}}}}}}}}")
    out, page = [], 1
    while len(out) < count and page <= 3:
        data = await query(client, q, {"p": page}, cache=False)
        media = (data or {}).get("Page", {}).get("media") or []
        if not media:
            break
        out += [m for m in media if m.get("countryOfOrigin") in ("JP", "CN", "KR") and not is_adult(m)]
        page += 1
    return out[:count]


def is_adult(media: dict, level: str = None) -> bool:
    """18+ content? 'adult': AniList's 18+ flag or the Hentai genre. 'strict' (default) also: Ecchi with a strong
    Nudity tag (60%+). Shin Chan is filed under Ecchi too but has no Nudity tag, so it stays."""
    from config import ADULT_ALLOW, ADULT_FILTER
    if level is None:
        level = ADULT_FILTER
    if level == "off":
        return False
    allowed = {key(strip_season(n)) for n in ADULT_ALLOW}
    if allowed & {key(strip_season(n)) for n in names(media, strip=False)}:
        return False   # on the ADULT_ALLOW list in config.env
    genres = set(media.get("genres") or [])
    if media.get("isAdult") or "Hentai" in genres:
        return True
    if level == "strict" and "Ecchi" in genres:
        nudity = next((t.get("rank") or 0 for t in media.get("tags") or [] if t.get("name") == "Nudity"), 0)
        return nudity >= 60
    return False


async def prequel_chain(client, media: dict, max_hops: int = 6) -> list:
    """[media, its prequel, that one's prequel, ...] for TV seasons: IMDb lists all seasons under the first one."""
    chain, cur = [media], media
    q = (f"query($id:Int){{Media(id:$id){{{FIELDS} relations{{edges{{relationType node{{id type format title{{romaji english}} "
         f"synonyms startDate{{year}}}}}}}}}}}}")
    for _ in range(max_hops):
        edges = ((cur.get("relations") or {}).get("edges")) or []
        prev = next((e["node"] for e in edges if e.get("relationType") == "PREQUEL"
                     and e["node"].get("type") == "ANIME" and e["node"].get("format") in ("TV", "ONA", "TV_SHORT")), None)
        if not prev or any(c["id"] == prev["id"] for c in chain):
            break
        try:
            data = await query(client, q, {"id": prev["id"]})
        except Exception:
            break
        cur = (data or {}).get("Media")
        if not cur:
            break
        chain.append(cur)
    return chain
