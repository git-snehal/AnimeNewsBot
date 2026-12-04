"""Is this YouTube video the same trailer as one we already posted, uploaded again by another channel?

The Japanese channel and Aniplex USA / Crunchyroll / a fan channel often upload the same PV (with English subtitles,
an English title card...). Different video ids, same trailer: it must be posted once.

YouTube makes three small frames of every video, at about 25%, 50% and 75% of its length (i.ytimg.com/vi/ID/1.jpg,
2.jpg, 3.jpg), separate from the custom thumbnail. The same trailer gives (almost) the same frames; a different
trailer of the same show doesn't. Measured on real uploads: re-uploads differ by 0-5 (of 64) on at least two frames,
different trailers by 24 or more on every frame.

  same  = at least 2 of the 3 frames are near-identical (difference <= 10)
       or one frame is close (<= 14) and both videos have the same length (to the second)
When the frames can't be read the answer is "not the same": a new video is never skipped on a guess.
"""
import io
import logging

from PIL import Image

from helper.downloader import video_duration

log = logging.getLogger(__name__)

NEAR, CLOSE = 10, 14
_frames_cache = {}
_duration_cache = {}


def _dhash(img, n=8) -> int:
    g = img.convert("L").resize((n + 1, n), Image.LANCZOS)
    px = g.load()
    bits = 0
    for r in range(n):
        for c in range(n):
            bits = (bits << 1) | (px[c, r] > px[c + 1, r])
    return bits


async def _frames(client, vid: str):
    if vid in _frames_cache:
        return _frames_cache[vid]
    out = []
    for f in ("1", "2", "3"):
        try:
            r = await client.get(f"https://i.ytimg.com/vi/{vid}/{f}.jpg", timeout=15)
            if r.status_code != 200:
                return None
            img = Image.open(io.BytesIO(r.content))
            w, h = img.size
            out.append(_dhash(img.crop((0, int(h * 0.125), w, int(h * 0.875)))))  # drop the 4:3 letterbox
        except Exception:
            return None
    if len(_frames_cache) > 500:
        _frames_cache.clear()
    _frames_cache[vid] = out
    return out


async def _duration(vid: str):
    if vid not in _duration_cache:
        _duration_cache[vid] = await video_duration(f"https://www.youtube.com/watch?v={vid}")
    return _duration_cache[vid]


async def same_trailer(client, vid_a: str, vid_b: str):
    """(True/False, short reason for the log)."""
    if not vid_a or not vid_b:
        return False, "no video id"
    if vid_a == vid_b:
        return True, "same video"
    fa, fb = await _frames(client, vid_a), await _frames(client, vid_b)
    if not fa or not fb:
        return False, "frames unavailable"
    d = [bin(x ^ y).count("1") for x, y in zip(fa, fb)]
    if sum(x <= NEAR for x in d) >= 2:
        return True, f"frames match {d}"
    if min(d) <= CLOSE:
        la, lb = await _duration(vid_a), await _duration(vid_b)
        if la and lb and abs(la - lb) <= 1:
            return True, f"frames close {d}, both {la}s"
        return False, f"frames close {d} but lengths {la}s / {lb}s"
    return False, f"frames differ {d}"
