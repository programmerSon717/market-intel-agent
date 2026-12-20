"""블록미디어 리서치 -> 이슈 탭. 키워드 걸린 글만

RSS 는 카테고리 필터가 안 먹어서 WP REST API 사용
"""
import html
import re
from datetime import datetime, timezone

import httpx

from models import NewsItem

API = "https://www.blockmedia.co.kr/wp-json/wp/v2/posts"
CATEGORY_ID = 56530          # research
SOURCE = "블록미디어"          # 일반 피드랑 같아야 함 (중복제거 키)
TARGET_TAB = "이슈"

# 토큰화는 토큰에 포함되지만 로그 확인용으로 둠
KEYWORDS = ["토큰화", "토큰", "DeFi", "디파이", "가상자산", "Digital asset"]

UA = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/128.0 Safari/537.36"),
    "Accept": "application/json",
}


def _text(raw: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", raw or "")).strip()


def _epoch(date_gmt: str) -> float | None:
    # tz 표기 없지만 UTC
    try:
        return datetime.fromisoformat(date_gmt).replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def _matched(title: str, body: str) -> list[str]:
    hay = f"{title} {body}".lower()
    return [k for k in KEYWORDS if k.lower() in hay]


def _rss_style_id(link: str) -> str:
    # 일반 피드(/feed)에도 같은 글 실림. 키 안 맞추면 두 번 나감
    return f"{link}?utm_source=general&utm_medium=rss"


async def fetch(client: httpx.AsyncClient, limit: int = 20,
                since: float | None = None) -> list[NewsItem]:
    try:
        r = await client.get(
            API, timeout=20, follow_redirects=True, headers=UA,
            params={"categories": CATEGORY_ID, "per_page": limit,
                    "_fields": "id,date_gmt,link,title,content"},
        )
        r.raise_for_status()
        posts = r.json()
    except Exception as e:
        print(f"[blockmedia:research] fetch 실패: {e}")
        return []

    items, skipped = [], 0
    for p in posts:
        link = p.get("link") or ""
        if not link:
            continue
        published = _epoch(p.get("date_gmt", ""))
        if since is not None and (published is None or published < since):
            continue
        title = _text(p.get("title", {}).get("rendered", ""))
        body = _text(p.get("content", {}).get("rendered", ""))
        hits = _matched(title, body)
        if not hits:
            skipped += 1
            continue
        items.append(
            NewsItem(
                source=SOURCE,
                unique_id=_rss_style_id(link),
                title=title,
                url=link,
                body=body[:2000],
                region_hint="국내/리서치",
                published_at=published,
                force_category=TARGET_TAB,
            )
        )
    if items or skipped:
        print(f"[blockmedia:research] 키워드 매치 {len(items)}건 / 제외 {skipped}건")
    return items
