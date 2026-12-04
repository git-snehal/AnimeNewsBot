"""Deciding whether two articles are the same story, whichever outlet wrote them.

We compare the *important words* of the show name (or of the title when no show name could be found),
ignoring accents, punctuation, articles and generic news words. Same news type is required too.
"""
import re
import unicodedata

MEDIA = {"trailer", "teaser", "pv"}

_STOP = {
    "a", "an", "the", "of", "to", "and", "in", "on", "for", "with", "at", "by", "from", "as", "is", "are", "its",
    "it", "be", "or", "my", "me", "your", "his", "her", "their", "this", "that", "into", "than", "who", "what",
}
# words that describe the *news*, not the show (only dropped when we have to use the whole title)
_GENERIC = {
    "anime", "manga", "tv", "film", "movie", "movies", "game", "games", "season", "seasons", "sequel", "new", "main",
    "promo", "video", "videos", "trailer", "teaser", "pv", "visual", "visuals", "key", "cast", "staff", "debut",
    "premiere", "premieres", "date", "release", "releases", "reveals", "revealed", "reveal", "unveils", "unveiled",
    "announces", "announced", "gets", "get", "streams", "live", "action", "short", "episode", "episodes", "part",
    "theme", "song", "songs", "artist", "artists", "opening", "ending", "member", "members", "additional", "latest",
    "first", "second", "third", "final", "full", "title", "starring", "joins", "join", "casts", "more", "also",
    "highlights", "introduces", "previews", "features", "drops", "shares", "confirms", "adds", "arc", "series",
    "original", "novel", "novels", "light", "web", "webtoon", "official", "character", "characters",
}


def _romaji(w: str) -> str:
    """One spelling for long vowels and plurals: 'sotsugyou' = 'sotsugyo' = 'sotsugyō', 'albums' = 'album'."""
    w = w.replace("ou", "o").replace("uu", "u").replace("oo", "o")
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    return w


def tokens(text: str, drop_generic: bool = False) -> list:
    t = unicodedata.normalize("NFKD", text or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    out, seen = [], set()
    for w in re.findall(r"[a-z0-9]+", t):
        if len(w) < 2 or w in _STOP or w.isdigit() or re.fullmatch(r"\d+(?:st|nd|rd|th)", w):
            continue
        if drop_generic and w in _GENERIC:
            continue
        w = _romaji(w)
        if w not in seen:
            seen.add(w)
            out.append(w)
    return out


def kinds_compatible(a, b) -> bool:
    """Same news type, or both video-type (a 'trailer' and a 'new video' of the same show are the same news)."""
    if not a or not b or a == "news" or b == "news":
        return False
    return a == b or (a in MEDIA and b in MEDIA)


def same_story(tok_a, tok_b) -> bool:
    A, B = set(tok_a), set(tok_b)
    if not A or not B:
        return False
    inter = A & B
    small = min(len(A), len(B))
    if small == 1:  # one-word show names ("Shozen") are only trusted when the word is distinctive
        return len(inter) == 1 and len(next(iter(inter))) >= 6
    return len(inter) >= 2 and len(inter) / small >= 0.8


def same_news(tok_a, tok_b) -> bool:
    """Plain news (no video / season / cast type): the headlines must share at least 3 distinctive words and
    the shorter headline must be almost entirely contained in the other."""
    A, B = set(tok_a), set(tok_b)
    if len(A) < 3 or len(B) < 3:
        return False
    inter = A & B
    return len(inter) >= 3 and len(inter) / min(len(A), len(B)) >= 0.8


# ------------------------------------------------------------------ one story, many ways of writing it
# Outlets label the same news differently: one site calls "X gets an anime in 2027, teaser visual out" an
# announcement, another a teaser, a third plain news. related() decides on the SHOW plus some evidence that it's the
# same event, not on the label. Episode previews and merch stay strict (one show has many of those).
_STRICT_KINDS = {"preview", "merch"}
_YEAR = re.compile(r"\b(20\d\d)\b")


# words a (translated) headline uses for any news: no sign that two headlines are about the same event
_NOT_EVIDENCE = {
    "will", "be", "made", "make", "into", "released", "broadcast", "broadcasting", "starting", "start", "starts",
    "has", "have", "been", "decided", "now", "all", "one", "two", "after", "before", "about", "up", "out", "over",
    "fan", "special", "production", "version", "ver", "project", "available", "sale", "announcement", "information",
    "info", "update", "japan", "japanese", "english", "netflix", "crunchyroll", "here", "how", "why", "when", "where",
    "which", "can", "just", "only", "still", "even", "year", "day", "week", "today", "time", "world", "stage",
    "adaptation", "adapt", "set", "watch", "look", "high", "big", "major", "hit", "popular", "return", "returns",
    "broadcasted", "distributed", "distribution", "comment", "comments", "voice", "actor", "actors", "role",
}


def evidence(title: str, show_tokens) -> set:
    """What a headline says beyond the show's name: '2027', 'july', 'koji', 'yusa'... Two headlines about the same
    show that share one of these are about the same event."""
    show = set(show_tokens or ())
    words = {w for w in tokens(title, drop_generic=True)
             if w not in show and w not in _NOT_EVIDENCE and not re.fullmatch(r"ep\d+", w)}
    words = {_SAME_MEANING.get(w, w) for w in words}
    return words | set(_YEAR.findall(title or ""))


# different words for the same event ('Ends' / 'Concludes Serialization' / 'Finale')
_SAME_MEANING = {w: "END" for w in ("end", "ending", "conclude", "concluded", "conclusion", "finale", "finish",
                                     "finishe", "finished", "wrap", "wraps")}
_LIVE_ACTION = re.compile(r"\blive[- ]action\b", re.I)


def squash(text: str) -> str:
    """Letters and digits only, one spelling for long vowels: 'Sotsugyō Album no Kanojo-tachi' =
    'Sotsugyou Album no Kanojotachi' = 'sotsugyoalbumnokanojotachi'."""
    t = unicodedata.normalize("NFKD", text or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return "".join(_romaji(w) for w in re.findall(r"[a-z0-9]+", t) if w not in _STOP)


def _native(text: str) -> str:
    return re.sub(r"[\W_]+", "", text or "")


def mentions(names, headline: str, text: str = "") -> bool:
    """Is the show (one of its names) written in the other article? In its HEADLINE any real name counts; in the
    first lines of its text only long names (3+ words: 'Koudo ni Hattatsu shita Igaku...'), because short famous names
    ('One Piece', 'Shonen Jump') turn up in articles about other shows."""
    head, body = squash(headline), squash((text or "")[:800])
    head_n, body_n = _native(headline), _native((text or "")[:800])
    head_words = {_romaji(w) for w in re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKD", headline or "").lower())}
    for n in names or ():
        words = [w for w in re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKD", n or "").lower()) if w not in _STOP]
        sq = squash(n)
        if not words:   # Japanese name
            jn = _native(n)
            if len(jn) >= 4 and (jn in head_n or (len(jn) >= 6 and jn in body_n)):
                return True
            continue
        if (len(words) >= 2 or len(sq) >= 8) and sq in head:
            return True
        # a one-word name ("Voltron", "Frieren") written as a whole word of the headline: only distinctive ones
        if len(words) == 1 and len(sq) >= 6 and sq in head_words:
            return True
        if (len(words) >= 3 or len(sq) >= 14) and sq in body:
            return True
    return False


def related(a: dict, b: dict, hours_apart: float) -> bool:
    """Same story? a / b: {kind, story_tokens, title_tokens, title, names, text, video_id, has_show}."""
    ka, kb = a.get("kind") or None, b.get("kind") or None
    ka = None if ka == "news" else ka
    kb = None if kb == "news" else kb
    sa, sb = (a.get("story_tokens") or "").split(), (b.get("story_tokens") or "").split()
    if ka in _STRICT_KINDS or kb in _STRICT_KINDS:
        return ka == kb and same_story(sa, sb)
    if bool(_LIVE_ACTION.search(a.get("title") or "")) != bool(_LIVE_ACTION.search(b.get("title") or "")):
        return False   # the live-action film and the anime of one franchise are two stories
    ia, ib = a.get("anilist_id"), b.get("anilist_id")
    if ia and ib and ia != ib and not same_story(sa, sb):
        return False   # AniList says these are two different shows
    va, vb = a.get("video_id"), b.get("video_id")
    if va and vb and va != vb:
        return False   # two different videos are two stories
    if ka and kb and kinds_compatible(ka, kb) and same_story(sa, sb):
        return True
    if not ka and not kb and same_news((a.get("title_tokens") or "").split(), (b.get("title_tokens") or "").split()):
        return True

    strong = ((a.get("has_show") and b.get("has_show") and same_story(sa, sb))
              or (a.get("has_show") and mentions(a.get("names"), b.get("title") or ""))
              or (b.get("has_show") and mentions(b.get("names"), a.get("title") or "")))
    weak = not strong and (
        (a.get("has_show") and mentions(a.get("names"), "", b.get("text") or ""))
        or (b.get("has_show") and mentions(b.get("names"), "", a.get("text") or "")))
    if strong or weak:
        if ka and kb and kinds_compatible(ka, kb):
            return True
        if (evidence(a.get("title"), sa if a.get("has_show") else ())
                & evidence(b.get("title"), sb if b.get("has_show") else ())):
            return True
        # the same show twice within a few hours, both about something new (not plain news + an unrelated video)
        if strong and hours_apart <= 12 and ka and kb:
            return True
    # plain headlines written differently: 3+ shared words, 60% of the shorter one
    A, B = set((a.get("title_tokens") or "").split()), set((b.get("title_tokens") or "").split())
    if len(A) >= 3 and len(B) >= 3 and hours_apart <= 36:
        inter = A & B
        return len(inter) >= 3 and len(inter) / min(len(A), len(B)) >= 0.6
    return False
