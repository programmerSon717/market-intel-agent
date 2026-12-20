"""연준 연설. speeches.xml + 본문 페이지

press_all.xml 엔 연설 없음 (2026-08-28 잭슨홀 누락)
RSS description 은 176자뿐이라 본문 안 받으면 모델이 지어냄
"""
import asyncio
import calendar
import html
import re

import feedparser
import httpx

from models import NewsItem

FEED = "https://www.federalreserve.gov/feeds/speeches.xml"
SOURCE = "연준 연설"
UA = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/128.0 Safari/537.36"),
}

# .gov 공통 문구. 섞이면 요약 꼬임
_BOILER = re.compile(
    r"\.gov (website|websites)|padlock|Federal Reserve, the central bank|"
    r"Back to Top|Last Update|Constitution Avenue")

# 6000자로 자르면 결론부 잘림 (2026-08 잭슨홀). 줄이지 말 것
BODY_LIMIT = 18000
MAX_AGE_H = 24


def _extract(page: str) -> str:
    m = re.search(r'id="article"(.*)', page, re.S)
    body = m.group(1) if m else page
    paras = [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", p)).split())
             for p in re.findall(r"<p[^>]*>(.*?)</p>", body, re.S)]
    keep = [p for p in paras if len(p) > 60 and not _BOILER.search(p)]
    return "\n\n".join(keep)[:BODY_LIMIT]


async def fetch(client: httpx.AsyncClient) -> list[NewsItem]:
    try:
        r = await client.get(FEED, headers=UA, timeout=20, follow_redirects=True)
        r.raise_for_status()
        parsed = await asyncio.to_thread(feedparser.parse, r.content)
    except Exception as e:
        print(f"[fed-speech] 피드 실패 ({type(e).__name__}): {e or '(메시지 없음)'}")
        return []

    import time as _t
    now = _t.time()
    items: list[NewsItem] = []
    for e in parsed.entries[:8]:
        link = getattr(e, "link", "")
        if not link:
            continue
        ts = None
        if getattr(e, "published_parsed", None):
            ts = calendar.timegm(e.published_parsed)
        if ts and (now - ts) > MAX_AGE_H * 3600:
            continue
        title = getattr(e, "title", "")
        blurb = getattr(e, "summary", "") or ""
        body = blurb
        try:
            page = await client.get(link, headers=UA, timeout=25, follow_redirects=True)
            page.raise_for_status()
            full = _extract(page.text)
            if len(full) > len(blurb):
                body = f"{blurb}\n\n{full}"
        except Exception as ex:
            print(f"[fed-speech] 본문 실패({title[:30]}): {type(ex).__name__}")
        items.append(NewsItem(
            source=SOURCE,
            unique_id=link,
            title=f"[연준 연설] {title}",
            url=link,
            body=body[:BODY_LIMIT],
            region_hint="지표/긴급:연준연설",
            published_at=ts,
        ))
    if items:
        print(f"[fed-speech] 최근 {MAX_AGE_H}시간 연설 {len(items)}건 (본문 포함)")
    return items
