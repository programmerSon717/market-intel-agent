"""RSS 공용 수집"""
import asyncio
import calendar

import feedparser
import httpx

from models import NewsItem

# 짧은 UA 면 403 나는 곳 있음 (Arabian Business, Tech in Asia)
UA = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/128.0 Safari/537.36"),
    "Accept": "application/rss+xml, application/xml, text/xml, */*",
}


def _entry_epoch(entry) -> float | None:
    for attr in ("published_parsed", "updated_parsed"):
        t = getattr(entry, attr, None)
        if t:
            try:
                return calendar.timegm(t)  # feedparser 는 UTC. mktime 쓰면 안 됨
            except (TypeError, ValueError):
                continue
    return None


# Cloudflare 뒤 매체는 연결 그냥 끊기도 함. 재시도 없으면 죽은 피드로 오진
RETRIES = 3
RETRY_WAIT = (1, 3)
RETRYABLE_STATUS = {403, 408, 429, 500, 502, 503, 504}


def _retryable(e: Exception) -> bool:
    if isinstance(e, httpx.HTTPStatusError):
        return e.response.status_code in RETRYABLE_STATUS
    return isinstance(e, (httpx.TransportError, asyncio.TimeoutError))


async def fetch_feed(client: httpx.AsyncClient, name: str, url: str, region_hint: str) -> list[NewsItem]:
    for attempt in range(RETRIES):
        try:
            return await _fetch_once(client, name, url, region_hint)
        except Exception as e:
            if attempt < RETRIES - 1 and _retryable(e):
                await asyncio.sleep(RETRY_WAIT[attempt])
                continue
            # httpx 연결 오류는 메시지 비는 경우 많음
            detail = str(e) or "(메시지 없음)"
            print(f"[rss:{name}] fetch 실패 ({type(e).__name__}): {detail}")
            return []


async def _fetch_once(client: httpx.AsyncClient, name: str, url: str, region_hint: str) -> list[NewsItem]:
    r = await client.get(url, timeout=20, follow_redirects=True, headers=UA)
    r.raise_for_status()
    parsed = await asyncio.to_thread(feedparser.parse, r.content)
    items = []
    for e in parsed.entries[:15]:
        link = getattr(e, "link", "")
        if not link:
            continue
        summary = getattr(e, "summary", "") or ""
        items.append(
            NewsItem(
                source=name,
                unique_id=link,
                title=getattr(e, "title", ""),
                url=link,
                body=summary[:2000],
                region_hint=region_hint,
                published_at=_entry_epoch(e),
            )
        )
    return items


async def fetch_all(client: httpx.AsyncClient, sources: list) -> list[NewsItem]:
    results = await asyncio.gather(
        *[fetch_feed(client, name, url, hint) for name, url, hint in sources]
    )
    return [item for sub in results for item in sub]
