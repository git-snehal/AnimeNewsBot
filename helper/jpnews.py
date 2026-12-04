"""Japanese news sites (PASH! PLUS, ABEMA TIMES): the fastest source for official anime news.

They publish far more than we want (fan reactions, VTubers, gravure, sports, merch...), so every Japanese article is
classified from its JAPANESE headline, before anything is translated. Only these types are posted:

  preview  第10話 + あらすじ / 先行カット / 場面カット    (one post per episode)
  trailer / teaser / pv   予告, 本予告, ティザー, PV
  visual   キービジュアル, ビジュアル解禁
  cast     キャスト, 声優, スタッフ
  date     放送開始, 公開日, 配信開始, 〇月放送
  announce アニメ化, 制作決定 (new anime)   /   season  第2期, 2nd Season 決定
  game     ゲーム化, ゲームのリリース / 事前登録 of an anime or manga game
  merch    コラボ, グッズ, 一番くじ, フィギュア, カフェ   (MERCH_POSTS: off / cap / on)

Everything else, and anything on the skip list (reactions, where-to-watch guides, VTubers, gravure...), is skipped.
"""
import re

# ------------------------------------------------------------------ what is never posted
_SKIP = re.compile(
    r"反響|話題に|話題沸騰|話題の|ファン(?:から|の声|が|も|歓喜|悶絶|騒然|総)|ツッコミ|悶絶|絶賛の声|SNSで|ネット(?:で|の声)|の声が"
    r"|」の声|」と話題|」と反響|」と絶賛|」と注目|コーデ|私服|ポーズを披露"
    r"|どこで(?:見|観)れる|配信はどこ|見る方法|無料で見|視聴方法|サブスク"
    r"|VTuber|Vチューバー|ホロライブ|hololive|にじさんじ|ぶいすぽ|すとぷり|STPR|歌い手"
    r"|グラビア|写真集|水着|ランジェリー|インスタ|オフショット"
    r"|ディズニー|Disney|ピクサー|サンリオ|ハローキティ|キティ|ミッフィー|ムーミン|スター・ウォーズ|マーベル|マリオ"
    r"|Jリーグ|サッカー|野球(?!アニメ)|麻雀|競馬(?!.*ウマ娘)|政治|選挙|内閣"
    r"|ランキング|まとめ|ネタバレ|感想|考察|レビュー", re.I)
# a headline that opens with a quote 「えー…好きぃ」 is a reaction piece; 『』 is a title, 「作品名」 is also used for titles,
# so only quotes that look like speech (… ！ ？ w 笑 ♡) count
_REACTION_QUOTE = re.compile(r"^「[^」]*[…!！?？w笑♡♪][^」]*」")

# ------------------------------------------------------------------ types
_EP = re.compile(r"第\s*(\d{1,4})\s*話|#\s*(\d{1,4})\b|(?<![\d.])(\d{1,4})話|\bep\.?\s*(\d{1,4})\b", re.I)
_SEASON = re.compile(r"(\d{1,2})\s*(?:st|nd|rd|th)\s*(?:Season|シーズン)|第\s*(\d{1,2})\s*期|Season\s*(\d{1,2})|シーズン\s*(\d{1,2})",
                     re.I)
_PREVIEW = re.compile(r"あらすじ|先行カット|場面カット|先行場面|先行映像カット|予告カット")
_TEASER = re.compile(r"ティザー|特報")
_PV = re.compile(r"(?<![A-Za-z])PV(?![A-Za-z])|ＰＶ|プロモーション映像|CM(?![A-Za-z])")
_TRAILER = re.compile(r"本予告|予告編|予告映像|予告|トレーラー|映像(?:解禁|公開|第\d弾)")
_VISUAL = re.compile(r"キービジュアル|メインビジュアル|ティザービジュアル|ビジュアル(?:第\d弾)?(?:が)?(?:解禁|公開|到着)|ポスタービジュアル")
_CAST = re.compile(r"キャスト|声優(?:が|に|陣)|役に|役は|出演決定|スタッフ(?:発表|公開|解禁)|主題歌")
_DATE = re.compile(r"放送(?:開始|決定|日)|公開日|公開決定|配信(?:開始|決定)|(?:\d{1,2}月|\d{4}年)(?:\d{1,2}日)?(?:より|から)?(?:放送|公開|配信)"
                   r"|上映(?:開始|決定)|発売日")
_ANNOUNCE = re.compile(r"アニメ化(?:決定)?|(?:TV|ＴＶ)?アニメ(?:化)?制作決定|新作アニメ|アニメ(?:プロジェクト|企画)(?:始動|決定)|劇場(?:版|アニメ)(?:化|制作)?決定")
_NEW_SEASON = re.compile(r"(?:第\s*\d+\s*期|\d+\s*(?:st|nd|rd|th)\s*(?:Season|シーズン)|続編|新シリーズ)(?:の)?(?:制作|放送)?決定", re.I)
_GAME = re.compile(r"ゲーム化|ゲーム(?:の)?(?:リリース|配信|発売)|(?:事前登録|リリース日|配信日)|スマホゲーム|アプリゲーム|ソシャゲ|新作ゲーム")
_MERCH = re.compile(r"コラボ|グッズ|一番くじ|くじ|フィギュア|カフェ|ポップアップ|POP\s*UP|ストア|ショップ|発売|受注|予約開始|プライズ"
                    r"|ぬいぐるみ|アクスタ|アクリル|缶バッジ|Tシャツ|キャンペーン|限定", re.I)
_MERCH_STRONG = re.compile(r"コラボ(?!.*(?:映像|PV|予告))|グッズ|一番くじ|フィギュア|カフェ|ポップアップ|POP\s*UP|ぬいぐるみ|アクスタ"
                           r"|缶バッジ|プライズ", re.I)


# 【...】 at the start of an Animage Plus headline is usually the show, but some are column / shop names
_NOT_SHOW_TAG = re.compile(r"^(?:BIRTHDAY BAR|TTFC|KIDDY LAND|アニメ大先生|マンガが読める|インタビュー|特集|PR|速報|独占"
                           r"|ディズニーストア|.*ストア|.*ショップ|.*SHOP|.*カフェ)$", re.I)


def native_show(title: str):
    """The show's Japanese name: 『ブラッククローバー』 anywhere, else ＜ブラッククローバー＞ / 【アオアシ Season2】 at the
    start (The Television, Animage Plus), else 「…」 (which is also used for episode titles, so it comes last)."""
    t = title or ""
    m = re.search(r"『([^』]{1,80})』", t)
    if not m:
        lead = re.match(r"^\s*(?:【([^】]{1,60})】|[＜<]([^＞>]{1,60})[＞>])", t)
        if lead and not _NOT_SHOW_TAG.match((lead.group(1) or lead.group(2)).strip()):
            m = lead
    if not m:
        m = re.search(r"「([^」]{1,60})」", t)
    if not m:
        return None
    name = next(g for g in m.groups() if g)
    name = re.sub(r"^(?:TV\s*アニメ|ＴＶアニメ|テレビアニメ|劇場版|映画|アニメ)\s*", "", name)
    name = re.sub(r"\s*(?:\d+\s*(?:st|nd|rd|th)\s*Season|第\s*\d+\s*期|Season\s*\d+|シーズン\s*\d+).*$", "", name, flags=re.I)
    return name.strip(" 　") or None


def episode(title: str):
    m = _EP.search(title or "")
    return int(next(g for g in m.groups() if g)) if m else None


def season(title: str):
    m = _SEASON.search(title or "")
    return int(next(g for g in m.groups() if g)) if m else None


def classify(title: str):
    """(kind, None) for a Japanese headline worth posting, or (None, why it's skipped)."""
    t = title or ""
    if _SKIP.search(t):
        return None, "not news (reaction / guide / VTuber / non-anime)"
    if _REACTION_QUOTE.search(t):
        return None, "fan reaction"
    if not native_show(t):
        return None, "no show name in 『』"
    ep = episode(t)
    if ep and _PREVIEW.search(t):
        return "preview", None
    if ep and not (_TEASER.search(t) or _PV.search(t) or _TRAILER.search(t)):
        return None, "episode article (not a preview)"
    # strong merch words beat a trailer mention ("コラボ映像"); "発売" alone (ticket / Blu-ray sales) doesn't
    merch = bool(_MERCH_STRONG.search(t))
    if _TEASER.search(t) and not merch:
        return "teaser", None
    if _PV.search(t) and not merch:
        return "pv", None
    if _TRAILER.search(t) and not merch:
        return "trailer", None
    if merch:
        return "merch", None   # shop / pop-up / goods news that also says 続編 or アニメ化 is still a shop item
    if _ANNOUNCE.search(t):
        return "announce", None
    if _NEW_SEASON.search(t):
        return "season", None
    if _VISUAL.search(t) and not merch:
        return "visual", None
    if _GAME.search(t):
        return "game", None
    if merch or _MERCH.search(t):
        return "merch", None
    if _DATE.search(t):
        return "date", None
    if _CAST.search(t):
        return "cast", None
    return None, "no news type"


def is_japanese(text: str) -> bool:
    return bool(re.search(r"[぀-ヿ]", text or ""))
