"""Translate non-English text (Japanese / Chinese / Korean titles and descriptions) to English.

Three free services are tried in order, because servers are often refused by one of them:
  1. Google's public translate API (translate.googleapis.com, the one browser extensions use)
  2. deep-translator's Google client (the website)
  3. MyMemory
English text is never sent anywhere. All calls are blocking: use asyncio.to_thread().
"""
import json
import logging
import re
import time
import urllib.parse
import urllib.request

from deep_translator import GoogleTranslator, MyMemoryTranslator

log = logging.getLogger(__name__)
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"}
_cache = {}


def _needs_translation(text: str) -> bool:
    """Only translate when a real share of the letters are CJK/Hangul/etc. English passes through untouched."""
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    foreign = sum(1 for c in letters if ord(c) >= 0x2E80)
    return foreign / len(letters) > 0.15


def _lang(text: str) -> str:
    if re.search(r"[぀-ヿ]", text):
        return "ja-JP"
    if re.search(r"[가-힯]", text):
        return "ko-KR"
    return "zh-CN"


def _google_api(text: str, target: str) -> str:
    url = "https://translate.googleapis.com/translate_a/single?" + urllib.parse.urlencode(
        {"client": "gtx", "sl": "auto", "tl": target, "dt": "t", "q": text})
    with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=15) as r:
        data = json.load(r)
    return "".join(seg[0] for seg in (data[0] or []) if seg and seg[0])


def _google_site(text: str, target: str) -> str:
    return GoogleTranslator(source="auto", target=target).translate(text)


def _mymemory(text: str, target: str) -> str:
    return MyMemoryTranslator(source=_lang(text), target="en-GB" if target == "en" else target).translate(text[:450])


_SERVICES = [("google-api", _google_api), ("google", _google_site), ("mymemory", _mymemory)]


def translate_if_needed(text: str, target_lang: str = "en") -> str:
    """Blocking - call it through asyncio.to_thread()."""
    if not text or not _needs_translation(text):
        return text or ""
    text = text[:4500]
    if text in _cache:
        return _cache[text]
    errors = []
    for name, fn in _SERVICES:
        for attempt in range(2):
            try:
                out = (fn(text, target_lang) or "").strip()
                if out and not _needs_translation(out):
                    _cache[text] = out
                    if len(_cache) > 500:
                        _cache.clear()
                    return out
                errors.append(f"{name}: no English in the answer")
                break
            except Exception as e:
                errors.append(f"{name}: {type(e).__name__}")
                time.sleep(1.5 * (attempt + 1))
    log.warning("Translation failed for %r (%s): posting the original text", text[:60], ", ".join(errors))
    return text
