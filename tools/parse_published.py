"""발행된 HTML 역파싱 (publisher.render 포맷 기준)

영문판 재료용. 옛 URL 은 죽었거나 유료화된 게 많고, 요약 두 번 하면 무료 한도 낭비라서.
render 포맷 바꾸면 여기도 같이 고칠 것.
"""
import html as _html
import re

_TAG = re.compile(r"<[^>]+>")


def _plain(s: str) -> str:
    return _html.unescape(_TAG.sub("", s)).strip()


def parse(text: str) -> dict | None:
    if not text:
        return None
    out: dict = {"bullets": [], "hashtags": []}

    m = re.search(r"^(\S+)\s*<b>(.*?)</b>", text, re.M)
    if m:
        out["header_emoji"], out["headline"] = m.group(1), _plain(m.group(2))

    m = re.search(r"^☑️\s*(.+?)$", text, re.M)
    if m:
        out["lede"] = _plain(m.group(1))

    m = re.search(r"^📁\s*<b>(.*?)</b>\s*\n<blockquote>(.*?)</blockquote>", text, re.M | re.S)
    if m:
        out["section_title"] = _plain(m.group(1))
        out["bullets"] = [_plain(b) for b in m.group(2).split("\n") if _plain(b).strip("• ")]
        out["bullets"] = [b.removeprefix("•").strip() for b in out["bullets"]]

    for emoji, key in (("📌", "context"), ("📈", "impact"), ("🔍", "watch")):
        m = re.search(rf"^{emoji}\s*<b>.*?</b>\s*\n(.+?)$", text, re.M)
        if m:
            out[key] = _plain(m.group(1))

    m = re.search(r"^🐧\s*(.+?)$", text, re.M)
    if m:
        out["comment"] = _plain(m.group(1))

    m = re.search(r"^🔁\s*<b>.*?</b>\s*\n(.+?)$", text, re.M)
    if m:
        out["update_note"] = _plain(m.group(1))

    # 트위터 캡처 경로
    for i, m in enumerate(re.finditer(r"<blockquote expandable>(.*?)</blockquote>", text, re.S)):
        out["origin_text" if i == 0 else "origin_text_ko"] = _plain(m.group(1))

    m = re.search(r"^🕒\s*(.+?)\s*게시\s*$", text, re.M)
    if m:
        out["_posted_label"] = m.group(1).strip()

    m = re.search(r"^(#\S.*)$", text, re.M)
    if m:
        out["hashtags"] = [t.lstrip("#") for t in _plain(m.group(1)).split()]

    return out


def missing(d: dict) -> list[str]:
    need = ("headline", "lede", "comment")
    out = [k for k in need if not d.get(k)]
    if not d.get("bullets"):
        out.append("bullets")
    return out
