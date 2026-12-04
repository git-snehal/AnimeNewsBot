import json
import os
import re
import sqlite3
import time
from collections import Counter

from helper.story import kinds_compatible, related, same_news, same_story

MEDIA_KINDS = ("trailer", "teaser", "pv")


def norm_title(title: str) -> str:
    t = (title or "").lower()
    if re.search(r"[぀-ヿ一-鿿가-힯]", t):
        # Japanese / Chinese / Korean headline: keep its letters, or every "第10話..." title would become just "10"
        return re.sub(r"[\W_]+", " ", t).strip()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def story_view(a: dict, video_id: str = None) -> dict:
    """The fields helper/story.related compares, from a prepared article."""
    return {
        "kind": a.get("kind"), "story_tokens": a.get("story_tokens"), "title_tokens": a.get("title_tokens"),
        "title": a.get("title_en") or a.get("title") or "", "names": a.get("show_names") or [],
        "text": a.get("match_text") or a.get("title_en") or "", "video_id": video_id,
        "has_show": bool(a.get("show_names")), "anilist_id": a.get("anilist_id"),
    }


class Database:
    # Same headline from another outlet within this window counts as a duplicate.
    TITLE_WINDOW = 3 * 24 * 3600

    def __init__(self, db_file="database/bot.db"):
        os.makedirs(os.path.dirname(db_file) or ".", exist_ok=True)
        self.conn = sqlite3.connect(db_file, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self._create()

    def _create(self):
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS articles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                link TEXT UNIQUE NOT NULL,
                title_norm TEXT,
                posted_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_articles_title ON articles(title_norm, posted_at);
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT, ts INTEGER);
            CREATE TABLE IF NOT EXISTS imdb_episodes (
                ep_id TEXT PRIMARY KEY, parent TEXT, season INTEGER, episode INTEGER,
                first_rated INTEGER, rating REAL, votes INTEGER, posted_at INTEGER
            );
            CREATE INDEX IF NOT EXISTS idx_imdb_parent ON imdb_episodes(parent);
            """
        )
        # add the statistics columns to databases created by earlier versions
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(articles)")}
        for name, ddl in (
            ("source", "TEXT"),
            ("kind", "TEXT"),
            ("has_video", "INTEGER DEFAULT 0"),
            ("status", "TEXT DEFAULT 'posted'"),  # posted | seeded | skipped | duplicate | imported
            ("story_key", "TEXT"),                 # (old versions)
            ("story_tokens", "TEXT"),              # important words of the show name: same story from another outlet
            ("title_tokens", "TEXT"),              # important words of the whole headline (plain-news matching)
            ("message_id", "INTEGER"),             # the channel message, so a video can be added to it later
            ("sent_as", "TEXT"),                   # video | photo | photo_upload | text
            ("caption", "TEXT"),                   # exact HTML caption that was sent
            ("video_id", "TEXT"),                  # YouTube id of the post's video: another video is another story
            ("headline", "TEXT"),                  # English headline (what the post was about)
            ("show_names", "TEXT"),                # every name of the show, '|' separated (AniList + the headline's)
            ("match_text", "TEXT"),                # headline + start of the article: other outlets' names show up here
            ("flag", "TEXT"),                      # short | amv: limited per day like merch
            ("anilist_id", "INTEGER"),             # the show on AniList: two different ids are two shows
        ):
            if name not in cols:
                self.conn.execute(f"ALTER TABLE articles ADD COLUMN {name} {ddl}")

        # Import history from the very first version's `posted` table so nothing gets re-posted.
        old = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='posted'"
        ).fetchone()
        if old:
            rows = self.conn.execute("SELECT link, title FROM posted").fetchall()
            self.conn.executemany(
                "INSERT OR IGNORE INTO articles (link, title_norm, posted_at, status) VALUES (?, ?, 0, 'imported')",
                [(link, norm_title(title)) for link, title in rows],
            )
        self.conn.commit()

    # ------------------------------------------------------------------ small key/value stores
    def get_meta(self, key, default=None):
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_meta(self, key, value):
        self.conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, json.dumps(value)))
        self.conn.commit()

    def cache_get(self, key, max_age=None):
        row = self.conn.execute("SELECT value, ts FROM cache WHERE key = ?", (key,)).fetchone()
        if not row or (max_age is not None and time.time() - row[1] > max_age):
            return None
        return json.loads(row[0])

    def cache_set(self, key, value):
        self.conn.execute("INSERT OR REPLACE INTO cache (key, value, ts) VALUES (?, ?, ?)",
                          (key, json.dumps(value), int(time.time())))
        self.conn.commit()

    def sources_seen(self) -> set:
        """Feeds that already have rows in the database (seeded or posted before)."""
        return {r[0] for r in self.conn.execute("SELECT DISTINCT source FROM articles WHERE source IS NOT NULL")}

    def posted_today(self, kind: str, start_ts: int) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM articles WHERE kind = ? AND status = 'posted' AND posted_at >= ?",
                                 (kind, start_ts)).fetchone()[0]

    # ------------------------------------------------------------------ dedup
    def is_empty(self) -> bool:
        return self.conn.execute("SELECT 1 FROM articles LIMIT 1").fetchone() is None

    def is_posted(self, link: str, title: str) -> bool:
        tn = norm_title(title)
        cutoff = int(time.time()) - self.TITLE_WINDOW
        row = self.conn.execute(
            "SELECT 1 FROM articles WHERE link = ? OR (title_norm = ? AND title_norm != '' AND posted_at >= ?)",
            (link, tn, cutoff),
        ).fetchone()
        return row is not None

    def add_posted(self, link: str, title: str, source=None, kind=None, has_video=False, status="posted",
                   story_tokens=None, message_id=None, sent_as=None, caption=None, title_tokens=None, video_id=None,
                   article: dict = None):
        """`article`: the prepared article, so later posts from other outlets can be matched against it."""
        a = article or {}
        names = "|".join(a.get("show_names") or []) or None
        text = (a.get("match_text") or "")[:2000] or None
        self.conn.execute(
            "INSERT OR IGNORE INTO articles (link, title_norm, posted_at, source, kind, has_video, status, "
            "story_tokens, message_id, sent_as, caption, title_tokens, video_id, headline, show_names, match_text, flag, "
            "anilist_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (link, norm_title(title), int(time.time()), source, kind, int(bool(has_video)), status,
             story_tokens, message_id, sent_as, caption, title_tokens, video_id,
             a.get("title_en"), names, text, a.get("flag"), a.get("anilist_id")),
        )
        self.conn.commit()

    def flagged_today(self, flag: str, start_ts: int) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM articles WHERE flag = ? AND status = 'posted' AND posted_at >= ?",
                                 (flag, start_ts)).fetchone()[0]

    STORY_WINDOW = 48 * 3600

    _COLS = ("id", "link", "kind", "story_tokens", "title_tokens", "status", "has_video", "message_id",
             "sent_as", "caption", "video_id", "posted_at", "headline", "show_names", "match_text", "anilist_id")

    def find_story(self, a: dict, video_id: str = None):
        """The post (any outlet, last 48h) that covers the same story as article `a`, or None.

        Outlets label one piece of news differently (announcement / teaser / plain news), so the show and what the
        headline says decide, not the label (helper/story.related). Episode previews and merch only match their own
        kind. Two different YouTube videos are always two stories."""
        now = int(time.time())
        rows = self.conn.execute(
            f"SELECT {', '.join(self._COLS)} FROM articles WHERE status IN ('posted', 'seeded') AND posted_at >= ? "
            "ORDER BY id DESC", (now - self.STORY_WINDOW,),
        ).fetchall()
        mine = story_view(a, video_id)
        for r in rows:
            row = dict(zip(self._COLS, r))
            theirs = {
                "kind": row["kind"], "story_tokens": row["story_tokens"], "title_tokens": row["title_tokens"],
                "title": row["headline"] or "", "names": (row["show_names"] or "").split("|") if row["show_names"] else [],
                "text": row["match_text"] or row["headline"] or "", "video_id": row["video_id"],
                "has_show": bool(row["show_names"]), "anilist_id": row["anilist_id"],
            }
            if related(mine, theirs, (now - row["posted_at"]) / 3600):
                return row
        return None

    def story_videos(self, story_tokens: str, kind, video_id: str) -> list:
        """Posts (last 48h) of the same show and video type that have ANOTHER video: candidates for 'the same
        trailer uploaded again by another channel'."""
        if kind not in MEDIA_KINDS or not video_id:
            return []
        cutoff = int(time.time()) - self.STORY_WINDOW
        cols = ("id", "link", "kind", "story_tokens", "title_tokens", "status", "has_video", "message_id",
                "sent_as", "caption", "video_id")
        rows = self.conn.execute(
            f"SELECT {', '.join(cols)} FROM articles WHERE status = 'posted' AND posted_at >= ? AND video_id IS NOT NULL "
            "AND video_id != ? ORDER BY id DESC", (cutoff, video_id),
        ).fetchall()
        mine = (story_tokens or "").split()
        return [dict(zip(cols, r)) for r in rows
                if r[3] and kinds_compatible(kind, r[2]) and same_story(mine, r[3].split())]

    def checkpoint(self):
        """Write the WAL journal (bot.db-wal) into bot.db, so bot.db alone holds every post. Copying only bot.db
        while the newest rows were still in bot.db-wal is how a post can come back after a move or an update."""
        try:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass

    def video_post(self, video_id: str, hours: float = 48):
        """The post of the last `hours` that already carries this YouTube video, or None."""
        if not video_id:
            return None
        cutoff = int(time.time() - hours * 3600)
        r = self.conn.execute(
            "SELECT id, link, headline, posted_at FROM articles WHERE status = 'posted' AND video_id = ? AND posted_at >= ? "
            "ORDER BY id DESC LIMIT 1", (video_id, cutoff)).fetchone()
        return dict(zip(("id", "link", "headline", "posted_at"), r)) if r else None

    def mark_video_added(self, row_id: int, video_id: str = None):
        self.conn.execute("UPDATE articles SET has_video = 1, sent_as = 'video', video_id = COALESCE(?, video_id) "
                          "WHERE id = ?", (video_id, row_id))
        self.conn.commit()

    # ------------------------------------------------------------------ statistics
    def stats(self, start_ts: int, end_ts: int) -> dict:
        rows = self.conn.execute(
            "SELECT kind, source, has_video FROM articles WHERE status = 'posted' AND posted_at >= ? AND posted_at < ?",
            (start_ts, end_ts),
        ).fetchall()
        media = [r for r in rows if r[0] in MEDIA_KINDS]
        skipped = self.conn.execute(
            "SELECT COUNT(*) FROM articles WHERE status = 'skipped' AND posted_at >= ? AND posted_at < ?",
            (start_ts, end_ts),
        ).fetchone()[0]
        duplicates = self.conn.execute(
            "SELECT COUNT(*) FROM articles WHERE status = 'duplicate' AND posted_at >= ? AND posted_at < ?",
            (start_ts, end_ts),
        ).fetchone()[0]
        return {
            "duplicates": duplicates,
            "posted": len(rows),
            "media": len(media),
            "ratings": sum(1 for r in rows if r[0] == "rating"),
            "netflix": sum(1 for r in rows if r[0] == "netflix"),
            "with_video": sum(1 for r in media if r[2]),
            "by_source": Counter(r[1] or "Unknown" for r in rows).most_common(),
            "skipped": skipped,
        }

    def total_posted(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM articles WHERE status = 'posted'").fetchone()[0]
