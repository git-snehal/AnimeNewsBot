"""News sites without an RSS feed (Animate Times, Animage Plus, The Television): read their "latest articles" page.

Each site is described in config.py by a small set of rules ("html_list"):
  item      CSS selector of one article in the list (an <a> or an element containing one)
  link      regex the article URL must match
  title     CSS selector of the headline inside the item (default: the item's text)
  category  CSS selector of the item's category label (used with the feed's "allow_categories")
  skip      regex: items whose headline matches are ignored
  max_age_hours  older items are ignored (ranking / "popular" widgets), default 72

The result looks like feedparser entries (title, link, summary, published_parsed, tags), so everything after this
(filters, translation, dedupe, posting) is the same as for an RSS feed. When a site changes its layout and nothing
matches any more, the feed shows as failed in /feeds and the log says so; the other sources keep working.
"""
import calendar
import re
import time
from urllib.parse import urljoin

from bs4 import BeautifulSoup

_DATE = re.compile(r"(20\d\d)[./\-年](\d{1,2})[./\-月](\d{1,2})日?(?:\s*(\d{1,2}):(\d{2}))?")
JST = 9 * 3600


def _published(text: str):
    """'2026-11-30 20:15' / '2026.11.30' / '2026/11/30 21:00' (Japan time) -> UTC struct_time, like feedparser."""
    m = _DATE.search(text or "")
    if not m:
        return None
    y, mo, d, hh, mm = (int(x) if x else 0 for x in m.groups())
    try:
        ts = calendar.timegm((y, mo, d, hh, mm, 0, 0, 0, 0)) - JST   # Japan time -> UTC epoch
    except (OverflowError, ValueError):
        return None
    return time.gmtime(ts)


def _clean_title(text: str) -> str:
    text = " ".join((text or "").split())
    # only the list's own timestamp at the END: "... 2026-11-30 20:15" -> "...". A date inside the headline
    # ("2027年1月6日より放送開始") is part of the news and stays.
    text = re.sub(r"\s*\b20\d\d[./\-]\d{1,2}[./\-]\d{1,2}(?:\s+\d{1,2}:\d{2})?\s*(?:\S{1,10})?$", "", text)
    return text.strip(" |・")


def parse_list(page: str, base_url: str, rules: dict) -> list:
    soup = BeautifulSoup(page, "html.parser")
    link_re = re.compile(rules["link"])
    skip = re.compile(rules["skip"]) if rules.get("skip") else None
    max_age = rules.get("max_age_hours", 72) * 3600
    entries, seen = [], set()
    for item in soup.select(rules["item"]):
        a = item if item.name == "a" and item.get("href") else item.find("a", href=True)
        if a is None:
            continue
        link = urljoin(base_url, a["href"].strip())
        if not link_re.search(link) or link in seen:
            continue
        full = " ".join(item.get_text(" ", strip=True).split())
        t = item.select_one(rules["title"]) if rules.get("title") else None
        title = _clean_title(t.get_text(" ", strip=True) if t else full)
        if len(title) < 6 or (skip and skip.search(title)):
            continue
        published = _published(full)
        if published and time.time() - calendar.timegm(published) > max_age:
            continue   # ranking / "popular" widgets list articles from months ago
        cat = item.select_one(rules["category"]) if rules.get("category") else None
        seen.add(link)
        entries.append({
            "title": title,
            "link": link,
            "summary": "",
            "published_parsed": published,
            "tags": [{"term": cat.get_text(" ", strip=True)}] if cat else [],
        })
    return entries
