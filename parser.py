"""Rule-based extraction: clean text, news type, premiere date, platform, studio, YouTube link.

Everything here is best-effort. A field that can't be found is simply left out of the post.
"""
import calendar
import html
import re
from datetime import datetime, timedelta, timezone

from helper import story

# --------------------------------------------------------------------------- text
_DROP_BLOCKS = re.compile(r"(?is)<(script|style|iframe|figure|noscript)\b.*?</\1>")
_BLOCK_END = re.compile(r"(?i)</(?:p|div|li|h[1-6]|blockquote)>|<br\s*/?>")
_TAG = re.compile(r"<[^>]+>")


def clean_text(raw: str) -> str:
    """HTML -> plain text, minus feed boilerplate ("The post ... appeared first on", "Read more")."""
    if not raw:
        return ""
    s = _DROP_BLOCKS.sub(" ", raw)
    s = _BLOCK_END.sub(" ", s)
    s = _TAG.sub("", s)
    s = html.unescape(s)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s*The post .{0,200}? appeared first on .{0,120}$", "", s)
    s = re.sub(r"\s*(?:\[?(?:…|\.\.\.)\]?\s*)?(?:Read more|Continue reading)\b.*$", "", s, flags=re.I)
    s = re.sub(r"\s*\[(?:…|\.\.\.)\]\s*$", "", s)
    return s.strip()


_ABBR = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|vs|St|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec|Inc|Ltd|Co|No|Vol|Ep)\.$")
_NEXT = r'\s+(?=["“‘(]?[A-Z0-9])'
_SENT_SPLIT = re.compile(rf'(?<=[.!?…]){_NEXT}|(?<=[.!?…]["”’)]){_NEXT}')


def split_sentences(text: str) -> list:
    parts = [p.strip() for p in _SENT_SPLIT.split(text) if p and p.strip()]
    merged = []
    for p in parts:
        if merged and _ABBR.search(merged[-1]):
            merged[-1] += " " + p
        else:
            merged.append(p)
    # a trailing cut-off sentence ("...") looks broken, drop it when there is something else
    if len(merged) > 1 and merged[-1].endswith(("…", "...")):
        merged.pop()
    return merged


# --------------------------------------------------------------------------- YouTube
_YT_RE = re.compile(
    r"(?:(?:https?:)?//(?:www\.|m\.)?"
    r"(?:youtube\.com/(?:watch\?(?:[^\s\"'<>]*?&)?v=|embed/|shorts/)|youtube-nocookie\.com/embed/|youtu\.be/)"
    # Anime Corner wraps its embeds in its own player page: /acwp-direct/youtube-iframe-handler.html?yt_embed=ID
    r"|youtube-iframe-handler\.html\?(?:[^\s\"'<>]*?&)?yt_embed=)"
    r"([\w-]{11})"
)


def extract_youtube_url(raw: str):
    if not raw:
        return None
    m = _YT_RE.search(html.unescape(raw))
    return f"https://www.youtube.com/watch?v={m.group(1)}" if m else None


def youtube_id(url: str):
    """The 11-character video id of a YouTube link, or None. Two posts with different ids are different videos."""
    if not url:
        return None
    m = _YT_RE.search(html.unescape(url))
    return m.group(1) if m else None


# --------------------------------------------------------------------------- news type
MEDIA_KINDS = {"trailer", "teaser", "pv"}
KIND_NAME = {"trailer": "Trailer", "teaser": "Teaser", "pv": "PV"}
KIND_LABEL = {
    "visual": "Key Visual Revealed",
    "season": "New Season Announced",
    "date": "Premiere Date Revealed",
    "cast": "Cast Revealed",
    "announce": "Anime Announced",
    "game": "Game News",
    "merch": "Merch & Collab",
}
_KIND_DEFS = [
    ("trailer", re.compile(r"\btrailers?\b", re.I)),
    ("teaser", re.compile(r"\bteasers?\b", re.I)),
    ("pv", re.compile(
        r"\bPVs?\b|\bpromo(?:tional)?\s+(?:video|clip)s?\b"
        r"|\b(?:new|first|second|third|main|teaser|character|special|final|\d+(?:st|nd|rd|th))\s+promos?\b"
        r"|\b(?:new|first|1st|2nd|3rd|second|third|main|short|latest)\s+videos?\b(?!\s+games?)"
        r"|\bin\s+(?:a\s+|the\s+)?(?:new\s+|main\s+)?videos?\b(?!\s+games?)", re.I)),
    # "Umineko When They Cry Gets New Anime Project", "Killer Shark in Another World Anime Adaptation Announced":
    # same type as the Japanese sites' アニメ化決定, so the two are recognised as one story
    ("announce", re.compile(
        r"\b(?:gets?|receives?|getting|lands?)\s+(?:an?\s+)?(?:new\s+)?(?:tv\s+)?(?:'?light'?\s+)?anime"
        r"(?:\s+(?:adaptation|series|project))?\s*(?:$|,|;|:|\b(?:adaptation|project|series|starting|in|for|this|next))"
        r"|\banime\s+(?:adaptation|project)\s+(?:is\s+)?(?:announced|confirmed|revealed|green-?lit)\b"
        r"|\b(?:receives?|gets?)\s+(?:a\s+)?(?:tv\s+)?anime\s+adaptation\b", re.I)),
    ("visual", re.compile(r"\b(?:key|new|main|teaser|character|story)\s+visuals?\b|\bvisuals?\s+(?:for|of)\b|\bposter\b", re.I)),
    (
        "season",
        re.compile(
            r"\b(?:sequel|new season|second season|third season|fourth season|final season"
            r"|season\s+\d+|\d+(?:st|nd|rd|th)\s+season)\b",
            re.I,
        ),
    ),
    ("date", re.compile(
        r"\b(?:release|premiere|air)\s+dates?\b|\bpremieres?\b|\bdebuts?\b"
        r"|\btheatrical\s+(?:release|run|debut)\b|\bhits?\s+(?:japanese\s+)?theaters\b|\bin\s+(?:japanese\s+)?theaters\b"
        r"|\b(?:sets?|announces?|confirms?|reveals?|schedules?|dates?)\b[^.|]{0,60}\breleases?\b"
        r"|\breleases?\s+(?:window|on|in|for)\b|\bopens?\s+in\b", re.I)),
    ("cast", re.compile(
        r"\bcasts\b|\bcast\s+(?:members?|additions?)\b|\b(?:more|new|additional|main|voice|returning|full|guest)\s+cast\b"
        r"|\bjoins?\s+(?:the\s+)?cast\b", re.I)),
]
# Headlines that mention a season/cast/date but aren't that kind of announcement ("Season 2 Preview", "Episode 8 Recap")
_NOT_NEWS_TYPE = re.compile(
    r"\b(?:episodes?\s+\w+|recaps?|previews?|reviews?|spoilers?|explained|rankings?|ranked|theor(?:y|ies)"
    r"|everything we know|breaks silence)\b", re.I)
_SEASON_NEWS = re.compile(
    r"\b(?:gets?|announces?|announced|confirms?|confirmed|reveals?|unveils?|returns?|premieres?|debuts?|sequel"
    r"|renewed|green-?lit|streams?|launches?)\b", re.I)


# Episode previews: "Black Clover Season 2 Episode 9 Story & Preview Stills Released", "... Reveals Episode 9 Synopsis
# and Preview Images", "First Look at Black Clover Season 2 Episode 10". Checked before the trailer kinds because
# "Synopsis and Teaser Cuts" is a set of stills, not a teaser video.
_EP_NUM = r"(?:episode|ep\.?)\s*#?(\d{1,4})\b"
_PREVIEW_WORDS = (r"previews?|preview\s+(?:images?|stills|cuts|photos)|stills|synopsis|teaser\s+(?:cuts|images|stills)"
                  r"|scene\s+(?:cuts|stills)|(?:first|new)\s+look|sneak\s+peek|先行カット|場面カット")
_PREVIEW = re.compile(
    rf"\b{_EP_NUM}[^|]{{0,80}}?(?:\b(?:{_PREVIEW_WORDS}))"
    rf"|(?:\b(?:{_PREVIEW_WORDS}))\b[^|]{{0,60}}?\b{_EP_NUM}", re.I)
_PREVIEW_NOT = re.compile(r"\b(?:release\s+date|where\s+to\s+watch|recap|review(?:ed)?|explained|spoilers?|reactions?)\b",
                          re.I)


def preview_episode(title: str):
    """(episode, season) when the headline announces an episode's preview stills / synopsis, else None."""
    if _PREVIEW_NOT.search(title or ""):
        return None
    m = _PREVIEW.search(title or "")
    if not m:
        return None
    ep = int(m.group(1) or m.group(2))
    s = re.search(r"\bseason\s+(\d{1,2})\b|\b(\d{1,2})(?:st|nd|rd|th)\s+season\b", title, re.I)
    return ep, (int(s.group(1) or s.group(2)) if s else None)


def detect_kind(title: str, body: str = "", has_video: bool = False):
    """News type, decided by the HEADLINE only. An article whose headline is about a release date stays a
    release-date post even when its text mentions a trailer (that video is still attached, see video_hint)."""
    if preview_episode(title):
        return "preview"
    for key, rx in _KIND_DEFS:
        if rx.search(title):
            if key not in MEDIA_KINDS and _NOT_NEWS_TYPE.search(title):
                continue
            if key == "season" and not _SEASON_NEWS.search(title):
                continue
            return key
    if _MERCH_EN.search(title):
        return "merch"   # limited like the Japanese sites' merch (MERCH_POSTS / MERCH_PER_DAY / MERCH_MIN_POPULARITY)
    return None


_MERCH_EN = re.compile(
    r"\bpop-?up\s+(?:shops?|stores?|caf[eé]s?|events?)\b|\bcollab(?:oration)?\s+caf[eé]s?\b|\bmerch(?:andise)?\b"
    r"|\b(?:scale\s+)?figures?\s+(?:pre-?orders?|revealed|unveiled|announced)\b|\bnendoroids?\b|\bfigma\b"
    r"|\bichiban\s+kuji\b|\bplush(?:ies)?\b|\bonline\s+lottery\b|\bnow\s+on\s+sale\b|\bmail\s+order\b", re.I)


def video_hint(body: str, has_video: bool):
    """The headline isn't about a video, but the article has / mentions one: look for it and attach it,
    without labelling the post a trailer."""
    head = body[:400]
    for key, rx in _KIND_DEFS[:3]:
        if rx.search(head) or (has_video and rx.search(body)):
            return key
    return "trailer" if has_video else None


# --------------------------------------------------------------------------- official YouTube channels
_YT_TRAILER = re.compile(
    r"\b(?:trailers?|teasers?|pvs?|promo(?:tional)?\s+video|announcement\s+(?:trailer|video)|main\s+(?:trailer|video))\b"
    r"|本予告|予告編|特報|ティザー|ＰＶ|(?<![A-Za-z])PV(?![A-Za-z])", re.I)
_YT_SKIP = re.compile(
    r"\b(?:clips?|episodes?\s*\d+|ep\.?\s*\d+|sub|dub|reaction|recap|creditless|nc(?:op|ed)|music\s+video|mv"
    r"|shorts?|live\s*stream|behind\s+the\s+scenes|interview|preview|reveal\s+stream)\b"
    r"|第\s*\d+\s*話|切り抜き|#\S|TVスポット|ＴＶスポット|\bCM\b", re.I)


def is_trailer_video(title: str) -> bool:
    """An official channel's upload that is a trailer / teaser / PV (not a clip, episode, preview or short)."""
    return bool(_YT_TRAILER.search(title or "")) and not _YT_SKIP.search(title or "")


def yt_kind(title: str) -> str:
    t = title or ""
    if re.search(r"\bteasers?\b|特報|ティザー", t, re.I):
        return "teaser"
    if re.search(r"\bpvs?\b|ＰＶ|(?<![A-Za-z])PV(?![A-Za-z])|promo(?:tional)?\s+video", t, re.I):
        return "pv"
    return "trailer"


_YT_SEG_SKIP = re.compile(
    r"^(?:(?:official|main|new|final|announcement|character|teaser|english|eng)\s+)*(?:trailers?|teasers?|pvs?|videos?|sub|dub)\b"
    r"|^(?:netflix(?:\s+anime)?|crunchyroll|aniplex(?:\s+usa)?|muse\s+asia|toho\s+animation|kadokawa(?:\s+anime)?)$"
    r"|\b(?:now\s+(?:streaming|available)|coming\s+(?:soon|to)|streaming\s+on|in\s+theaters|premieres?|releases?|airs?)\b"
    r"|^\d{4}\b|^\(?\d{1,2}/\d{1,2}", re.I)


def youtube_show(title: str):
    """Show name from a YouTube title like 'SAKAMOTO DAYS Season 2 | Official Trailer | Netflix Anime'."""
    t = title or ""
    m = re.search(r"[『「“\"]([^』」”\"]{2,100})[』」”\"]", t)
    if m:
        cand = m.group(1)
    else:
        cand = next((seg.strip() for seg in re.split(r"\s*[|｜]\s*|\s+[-–—]\s+", t)
                     if seg.strip() and not _YT_SEG_SKIP.search(seg.strip())), None)
    if not cand:
        return None
    cand = re.sub(r"^(?:TV\s*anime|the\s+movie|movie|劇場版|TVアニメ)\s*", "", cand, flags=re.I).strip()
    tokens = cand.split()
    while len(tokens) > 1 and _is_modifier(tokens[-1], tokens[-2]):
        tokens.pop()
    show = " ".join(tokens).strip(" :-–—,;")
    return show if 2 <= len(show) <= 100 else None


_KIND_TAIL = re.compile(
    r"^(.+?)\s+(?:(?:official|main|new|final|announcement|character|teaser|english|eng|sub|dub|\d+(?:st|nd|rd|th))\s+)*"
    r"(?:trailers?|teasers?|pvs?)\b.*$", re.I)
_NOT_SUBTITLE = re.compile(
    r"^(?:season\s+\d+|part\s+\d+|cour\s+\d+|\d+(?:st|nd|rd|th)\s+season|the\s+movie|movie|film|tv\s+anime|anime"
    r"|official|main|new|final|character|teaser|english|eng|sub|dub|\d+)$", re.I)


def youtube_subtitle(title: str, show: str):
    """The part that tells one video of an anthology / franchise from another:
    'GROTESQQQUE | A(E)LIENS OFFICIAL TRAILER' -> 'A(E)LIENS'. None for 'SAKAMOTO DAYS Season 2 | Official Trailer'."""
    if not title or not show:
        return None
    segs = [s.strip() for s in re.split(r"\s*[|｜]\s*", title) if s.strip()]
    if len(segs) < 2 or show.lower() not in segs[0].lower():
        return None
    m = _KIND_TAIL.match(segs[1])
    if not m:
        return None
    sub = m.group(1).strip(" :-–—,;()")
    if not sub or _NOT_SUBTITLE.match(sub) or sub.lower() == show.lower() or len(sub) > 60:
        return None
    return sub


def clean_youtube_description(text: str) -> str:
    """First paragraph of a video description, minus links, hashtags, social plugs and copyright lines."""
    keep = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            if keep:
                break
            continue
        if re.search(r"https?://|www\.|@\w|#\w|subscribe|follow\s+us|official\s+(?:site|x|twitter|website)|►|▶|©|\(c\)",
                     line, re.I):
            continue
        keep.append(line)
    return " ".join(keep)


# --------------------------------------------------------------------------- show title
_VERB_LIST = (
    "Reveals Revealed Reveal Unveils Unveiled Unveil Gets Get Announces Announced Streams Streamed Debuts Debuted "
    "Premieres Premiered Releases Released Launches Launched Confirms Confirmed Teases Teased Shares Shared Posts "
    "Drops Dropped Adds Added Casts Cast Lists Sets Delays Delayed Hits Shows Previews Previewed Welcomes Brings "
    "Returns Return Highlights Highlighted Introduces Introduced Features Joins Joined Ends Expands Opens Earns Wins "
    "Licenses Licensed Stars Inspires Reaches Begins Starts Plans Lands Marks Receives Gains Publishes Reports "
    "Updates Updated Offers Promises Counts Celebrates Collaborates Surpasses Tops Rises Falls Goes Becomes "
    "Resumes Concludes Finishes Hints Pairs Teams Reunites Recruits Gives Takes Makes Streams Spotlights Deploys "
    "Showcases Details Kicks Unleashes Debut Reveal Celebrate"
).split()
_VERB_RE = re.compile(r"\s(?:" + "|".join(sorted(set(_VERB_LIST), key=len, reverse=True)) + r")\b")
# words that describe the news rather than the show; stripped from the end of what comes before the verb
_MOD_WORDS = {
    "anime", "tv", "film", "movie", "manga", "game", "games", "ova", "ona", "season", "sequel", "final", "second",
    "third", "fourth", "new", "main", "promo", "promotional", "video", "trailer", "teaser", "pv", "short",
    "original", "series", "web", "novel", "novels", "light", "webtoon", "live-action", "part", "cour", "visual",
    "key", "special", "theatrical", "full", "latest", "first",
}
# "Golden Kamuy Live-Action Drama Karafuto Pursuit Arc" -> "Golden Kamuy Karafuto Pursuit Arc": the format words in
# the middle of a name make the YouTube search miss. The franchise name before them is kept as an extra search name.
_LIVE_ACTION_MID = re.compile(r"\s+live[- ]action(?:\s+(?:drama|series|film|movie|tv\s+series))?(?=\s|$)", re.I)
_LEAD_STRIP = {"new", "live-action", "exclusive:", "exclusive", "interview:"}
_FORMAT_LEAD = {"manga", "anime", "webtoon", "novel", "tv", "light", "game"}
# companies / platforms that are the *subject of the sentence*, not the show
_NOT_A_SHOW = {
    "crunchyroll", "netflix", "hidive", "hulu", "disney+", "prime video", "amazon", "funimation", "viz", "viz media",
    "yen press", "seven seas", "kodansha", "shueisha", "square enix", "sony", "aniplex", "toho", "kadokawa",
    "oceanveil", "muse asia", "muse india", "bilibili", "tokyo mx", "gkids", "sentai", "discotek", "inklore",
    "j-novel club", "k manga", "nakama press", "denpa", "vertical", "dark horse",
}


def _is_modifier(tok: str, prev: str) -> bool:
    base = re.sub(r"['’]s$", "", tok).strip(",.:;!?").lower()
    if base in _MOD_WORDS:
        return True
    if re.fullmatch(r"\d+(?:st|nd|rd|th)", base):
        return True
    if re.fullmatch(r"\d+", base) and prev.lower().strip(",.:;") in {"season", "part", "cour", "vol", "volume"}:
        return True
    return False


_NOT_SUBJECT = {"i", "you", "we", "they", "he", "she", "it", "to", "will", "can", "don't", "never", "who", "that", "not"}
_FOR_SHOW = re.compile(r"\b(?:Revealed|Announced|Unveiled|Released|Confirmed|Dropped|Shared|Set|Out)\s+(?:For|Of)\s+(?:the\s+)?(.+)$", re.I)


def _headline_verb(title: str):
    """The verb that ends the show name: skip ones that belong to the title itself ('Until I Get Bored Reveals...')."""
    for m in _VERB_RE.finditer(title):
        before = title[: m.start()].split()
        if before and before[-1].lower().strip(",.") in _NOT_SUBJECT:
            continue
        return m
    return None


def extract_show(title: str):
    """The show/series the headline is about: everything before the first headline verb, minus descriptive words.
    'New Trailer and Release Date Revealed for X' style headlines name the show after 'for'."""
    m = _headline_verb(title)
    if not m:
        return None
    fm = _FOR_SHOW.search(title)
    if fm and not story.tokens(title[: m.start()], drop_generic=True):
        tokens = re.split(r"\s+(?:Ahead|After|Before|As|With|In|On|At)\s+", fm.group(1))[0].split()
    else:
        tokens = title[: m.start()].split()
    return _clean_show(tokens)


def _clean_show(tokens: list):
    """Leading 'New' / 'Live-Action', trailing 'Anime Season 2', quotes and mid-name 'Live-Action Drama' removed."""
    while len(tokens) > 1 and tokens[0].lower() in _LEAD_STRIP:
        tokens.pop(0)
    # MyAnimeList: "Manga 'Sotsugyou Album no Kanojo-tachi' Gets TV Anime", "Light Novel 'X' Gets Anime"
    quotes = "'\"‘“"
    if len(tokens) > 2 and [t.lower() for t in tokens[:2]] == ["light", "novel"] and tokens[2][:1] in quotes:
        tokens = tokens[2:]
    elif len(tokens) > 1 and tokens[0].lower() in _FORMAT_LEAD and tokens[1][:1] in quotes:
        tokens = tokens[1:]
    show = _LIVE_ACTION_MID.sub("", " ".join(tokens))
    tokens = show.split()
    while len(tokens) > 1 and _is_modifier(tokens[-1], tokens[-2]):
        tokens.pop()
    show = " ".join(tokens).strip(" :-–—,;")
    if show[:1] in "'\"‘“" and show[-1:] in "'\"’”":
        # MyAnimeList style: "'Boukyaku Battery 2nd Season' Reveals ..." -> strip the quotes, then the season words
        tokens = show[1:-1].split()
        while len(tokens) > 1 and _is_modifier(tokens[-1], tokens[-2]):
            tokens.pop()
        show = " ".join(tokens)
    show = show.strip(" :-–—,;")
    if not (2 <= len(show) <= 100) or show.lower() in _NOT_A_SHOW:
        return None
    return show


_LOOK_LEAD = re.compile(r"^(?:(?:the|a)\s+)?(?:first|new|another)\s+look\s+at\s+(?:the\s+)?", re.I)


def preview_show(title: str):
    """Show name of an episode-preview headline: what comes before 'Episode N', minus a trailing headline verb.
    'The Debt Repayment Magic Anime Reveals Episode 9 Synopsis' -> 'The Debt Repayment Magic'."""
    m = re.search(_EP_NUM, title, re.I)
    before = title[: m.start()] if m else ""
    before = re.split(r"[!?]+\s+", before)[-1]   # "Black Bulls Come to Rescue Yami! Black Clover Episode 179 ..."
    before = _LOOK_LEAD.sub("", before).strip(" :-–—,;'\"‘’“”")
    before = re.sub(r"\s+(?:of|for|in|from)$", "", before, flags=re.I)
    tokens = before.split()
    while tokens and _VERB_RE.match(" " + tokens[-1]) and len(tokens) > 1:
        tokens.pop()
    return _clean_show(tokens) if tokens else extract_show(title)


def franchise_name(title: str):
    """'Golden Kamuy' from 'Golden Kamuy Live-Action Drama ...': an extra name for the YouTube search."""
    m = re.search(r"^(.{3,60}?)\s+live[- ]action\b", title or "", re.I)
    return m.group(1).strip(" :-–—,;'\"") if m else None


# --------------------------------------------------------------------------- date
_MON = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?"
    r"|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_YEAR = r"(20\d\d)"
_DATE_PATTERNS = [
    ("md", re.compile(rf"\b({_MON})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+{_YEAR})?\b")),
    ("dm", re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MON})\.?(?:,?\s+{_YEAR})?\b")),
    ("my", re.compile(rf"\b({_MON})\.?,?\s+{_YEAR}\b")),
    ("sy", re.compile(rf"\b(Winter|Spring|Summer|Fall|Autumn)\s+{_YEAR}\b")),
]
_DATE_CTX = re.compile(
    r"premier|debut|\bair|release|launch|kick|start|begin|stream|arrive|\bopen|due\b|scheduled|slated|return|coming",
    re.I,
)


def _month_num(mon: str) -> int:
    return list(calendar.month_abbr).index(mon[:3].title())


def _make_date(mon, day, year, ref):
    m = _month_num(mon)
    ref = ref or datetime.now(timezone.utc)
    y = int(year) if year else ref.year
    try:
        d = datetime(y, m, int(day), tzinfo=timezone.utc)
        if not year and d < ref - timedelta(days=45):
            d = d.replace(year=y + 1)
    except ValueError:
        return None
    return f"{calendar.month_name[m]} {d.day}, {d.year}"


def extract_date(text: str, ref=None):
    """First date mentioned next to a premiere/release/airing word. Never falls back to the publish date."""
    found = []
    for kind, rx in _DATE_PATTERNS:
        for m in rx.finditer(text):
            g = m.groups()
            if kind == "md":
                val = _make_date(g[0], g[1], g[2], ref)
            elif kind == "dm":
                val = _make_date(g[1], g[0], g[2], ref)
            elif kind == "my":
                val = f"{calendar.month_name[_month_num(g[0])]} {g[1]}"
            else:
                val = f"{'Fall' if g[0] == 'Autumn' else g[0]} {g[1]}"
            if val:
                found.append((m.start(), m.end(), val))
    for start, end, val in sorted(found):
        if _DATE_CTX.search(text[max(0, start - 80): end + 60]):
            return val
    return None


# --------------------------------------------------------------------------- platform / studio
_PLATFORMS = [
    (r"\bNetflix\b", "Netflix"),
    (r"\bCrunchyroll\b", "Crunchyroll"),
    (r"\bDisney(?:\+| Plus)", "Disney+"),
    (r"\b(?:Amazon )?Prime Video\b", "Prime Video"),
    (r"\bHulu\b", "Hulu"),
    (r"\bHIDIVE\b", "HIDIVE"),
    (r"\bTokyo MX\b", "Tokyo MX"),
    (r"\bAT-X\b", "AT-X"),
    (r"\bABEMA\b", "ABEMA"),
    (r"\bU-NEXT\b", "U-NEXT"),
    (r"\bBilibili\b", "Bilibili"),
    (r"\bFuji TV\b", "Fuji TV"),
    (r"\bNippon TV\b", "Nippon TV"),
    (r"\bTBS\b", "TBS"),
]


def extract_platform(text: str):
    best = None
    for pat, name in _PLATFORMS:
        m = re.search(pat, text)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), name)
    return best[1] if best else None


_NAME = r"[A-Z][\w!&\-·]*(?:\s+[A-Z][\w!&\-·]*){0,2}"
_STUDIO_PATTERNS = [
    re.compile(rf"\b(?:animated|animation|produced|production)\s+(?:is\s+|was\s+|will\s+be\s+)?(?:being\s+)?(?:handled\s+|produced\s+|created\s+)?(?:by|at)\s+(?:the\s+)?({_NAME})"),
    re.compile(r"\b(?:by|at|from|with)\s+(Studio\s+[A-Z][\w!&\-·]*)"),
    # "Studio Tumble has dropped a new trailer..." / "the Studio Tumble and Flint Sugar co-production"
    re.compile(r"(?:^|[.!?]\s+|\bthe\s+)(Studio\s+[A-Z][\w!&\-·]*)"),
]
_STUDIO_SKIP = {"Netflix", "Crunchyroll", "Amazon", "Disney", "Hulu", "The"}


def extract_studio(text: str):
    for rx in _STUDIO_PATTERNS:
        m = rx.search(text)
        if m and m.group(1).split()[0] not in _STUDIO_SKIP:
            return m.group(1).strip()
    return None


def _also_announced(title: str, date) -> str:
    """'X Reveals Main Visual and Trailer, Confirms 2027 Release' is a trailer post that also has other news."""
    for key, rx in _KIND_DEFS[3:]:
        if not rx.search(title):
            continue
        if key == "date" and date:
            return "Release Date" if re.search(r"\breleas|\btheat", title, re.I) else "Premiere Date"
        if key == "visual":
            return "Key Visual"
        if key == "season" and _SEASON_NEWS.search(title):
            return "New Season"
        if key == "cast":
            return "Cast"
    if date and re.search(r"\b(?:20\d\d|january|february|march|april|may|june|july|august|september|october|november"
                          r"|december|spring|summer|fall|autumn|winter)\b[^|]{0,30}\b(?:release|premiere|debut|window)",
                          title, re.I):
        return "Release Date"
    return ""


_CR_FOOTER = re.compile(r"\bCrunchyroll\s+(?:also\s+|currently\s+)?(?:streams|is\s+streaming)\b.*$", re.I | re.S)
_DATE_HEADLINE = re.compile(
    r"\b(?:releases?|release\s+date|premieres?|debuts?|launch(?:es)?|airs?|airing|broadcasts?|starts?|begins?|returns?"
    r"|opens?|delay(?:s|ed)?|postpone[sd]?|arrives?|coming|due|set\s+for|dates?|schedule[sd]?|20\d\d"
    r"|january|february|march|april|may|june|july|august|september|october|november|december"
    r"|spring|summer|fall|autumn|winter)\b", re.I)
_PLATFORM_HEADLINE = re.compile(r"\b(?:streams?|streaming|premieres?|debuts?|airs?|licens(?:es|ed)|dubs?|simulcasts?)\b",
                                re.I)


# --------------------------------------------------------------------------- is it anime at all?
# General entertainment sites (ComicBook.com) file Hollywood animation under "anime". Those are skipped when the
# article names a Western studio and no Japanese / Chinese / Korean production side, or doesn't mention anime,
# manga or a related format anywhere.
_WESTERN_STUDIO = re.compile(
    r"\b(?:Warner\s+Bros\.?(?:\s+Pictures)?(?:\s+Animation)?|Pixar|DreamWorks|Illumination|Sony\s+Pictures\s+Animation"
    r"|Walt\s+Disney\s+(?:Animation|Pictures)|Disney\s+Animation|Lucasfilm|Marvel\s+(?:Studios|Animation)|DC\s+Studios"
    r"|New\s+Line(?:\s+Cinema)?|Paramount(?:\s+Pictures|\s+Animation)?|Universal\s+Pictures|Nickelodeon"
    r"|Cartoon\s+Network|Adult\s+Swim|Skydance|Lionsgate|Legendary\s+(?:Pictures|Entertainment)|Amblin"
    r"|20th\s+Century|Columbia\s+Pictures|Netflix\s+Animation\s+Studios|Titmouse|Laika|Aardman)\b", re.I)
_ANIME_WORDS = re.compile(
    r"\b(?:anime|manga|mangaka|light\s+novels?|visual\s+novel|donghua|manhua|manhwa|webtoons?|sh[oō]nen|shojo"
    r"|seinen|isekai|seiyuu|otaku)\b", re.I)
# Who makes / publishes / airs it: a Hollywood article can say "anime" in passing, but it won't name these.
_EAST_PRODUCTION = re.compile(
    r"\b(?:TV\s+Tokyo|Tokyo\s+MX|Fuji\s+TV|Nippon\s+TV|TBS|NHK|MBS|AT-X|Toho|Toei|Sunrise|Bones|MAPPA|ufotable"
    r"|Kyoto\s+Animation|Madhouse|Production\s+I\.?G|Wit\s+Studio|CloverWorks|A-1\s+Pictures|Pierrot|Shaft|Trigger"
    r"|Science\s+SARU|Ghibli|OLM|J\.C\.\s*Staff|Lerche|Doga\s+Kobo|P\.A\.\s*Works|David\s+Production|Polygon\s+Pictures"
    r"|Bandai\s+Namco|TMS\s+Entertainment|Studio\s+Deen|Liden\s+Films|Shueisha|Kodansha|Shogakukan|Kadokawa"
    r"|Square\s+Enix|Aniplex|Shonen\s+Jump|Weekly\s+Sh[oō]nen|Crunchyroll|Bilibili|Tencent|Haoliners|Kakao|Naver"
    r"|Gundam|Pok[eé]mon|Godzilla)\b", re.I)


def not_anime(title: str, body: str):
    """Why an article from a general entertainment site isn't anime news (None = it is)."""
    text = f"{title}. {body}"
    if not (_ANIME_WORDS.search(text) or _EAST_PRODUCTION.search(text)):
        return "no anime / manga mention"
    western = _WESTERN_STUDIO.search(text)
    if western and not _EAST_PRODUCTION.search(text):
        return f"Western production ({western.group(0)})"
    return None


# --------------------------------------------------------------------------- put it together
def enrich(article: dict, title: str, body: str) -> dict:
    title = clean_text(title)
    from_youtube = bool(article.get("youtube_feed"))
    youtube = extract_youtube_url(article["link"] if from_youtube else article.get("raw_html", ""))
    kind = detect_kind(title, body, bool(youtube))
    if from_youtube and kind not in MEDIA_KINDS:
        kind = yt_kind(article.get("title", "") + " " + title)

    # "Crunchyroll streams the X TV anime, and describes the story as follows: ..." is Crunchyroll's footer under
    # every article (even live-action ones): it must not become the post's platform or date.
    facts = _CR_FOOTER.sub("", f"{title}. {body}")
    date = extract_date(facts, article.get("published"))
    if kind == "season" and date and re.search(r"\b(?:premieres?|debuts?|release date|airs?)\b", title, re.I):
        kind = "date"  # "Season 2 Anime Premieres on January 9": the date is the news
    if kind == "date" and not date:
        kind = None  # a "premiere date" label without a date would be a lie

    episode = preview_episode(title) if kind == "preview" else None
    if kind == "preview":
        ep, season = episode
        label = (f"Season {season} · " if season else "") + f"Episode {ep} Preview"
    elif kind in MEDIA_KINDS:
        official = from_youtube or re.search(r"\bofficial\b", f"{title} {body[:400]}", re.I)
        label = f"{'Official ' if official else ''}{KIND_NAME[kind]} Released"
        also = _also_announced(title, date)
        if also:
            label = f"{KIND_NAME[kind]} & {also} Revealed"
    elif kind == "date" and re.search(r"\breleas|\btheat", title, re.I):
        label = "Release Date Revealed"
    else:
        label = KIND_LABEL.get(kind)
    hint = None if kind in MEDIA_KINDS or kind == "preview" else video_hint(body, bool(youtube))

    platform, studio = extract_platform(facts), extract_studio(facts)
    if kind is None:
        # plain news ("Creator Breaks Silence on Manga Finale"): a date or platform from deep in the article is
        # usually about something else (the anime's next season), so only show them when the headline is about that
        if not _DATE_HEADLINE.search(title):
            date = None
        if not (_PLATFORM_HEADLINE.search(title) or (platform and platform.lower() in title.lower())):
            platform = None
    if from_youtube:
        show = youtube_show(title)
    elif kind == "preview":
        show = preview_show(title)
    else:
        show = extract_show(title)
    subtitle = youtube_subtitle(title, show) if from_youtube else None
    title_words = story.tokens(title, drop_generic=True)
    tok = story.tokens(show) if show else title_words
    # one story per episode: "Black Clover Episode 9 preview" and "Episode 10 preview" are different news
    story_extra = [f"ep{episode[0]}"] if episode else []
    tok = list(tok) + story_extra
    sentences = split_sentences(body)
    if sentences and sentences[0].strip().lower() == title.strip().lower():
        sentences = sentences[1:]

    return {
        **article,
        "title_en": title,
        "kind": kind,
        "is_media": kind in MEDIA_KINDS,
        "video_hint": hint,             # not a trailer post, but attach this kind of video when one is found
        "show": show,
        "subtitle": subtitle,           # 'A(E)LIENS' of 'GROTESQQQUE | A(E)LIENS OFFICIAL TRAILER', shown in the header
        "story_extra": story_extra,     # kept when the show name is replaced by AniList's
        "episode": episode[0] if episode else None,
        "franchise": franchise_name(title),
        "story_tokens": " ".join(sorted(tok)),
        "title_tokens": " ".join(sorted(title_words)),
        "search_name": show or " ".join(title_words[:6]) or None,
        "label": label,
        "date": date,
        "platform": platform,
        "studio": studio,
        "info": [x for x in (date, platform, studio) if x],
        "sentences": sentences,
        "youtube_url": youtube,
    }
