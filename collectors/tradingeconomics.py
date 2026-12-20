"""TE 뉴스 스트림. category/country 필드로 지표 판정

investing.com 제목 매칭은 누락 많아서 바꿈. RSS(/rss/news.aspx)는 403
"""
import datetime
import os

import httpx

from models import NewsItem

API = "https://tradingeconomics.com/ws/stream.ashx"
SITE = "https://tradingeconomics.com"
SOURCE = "Trading Economics"

UA = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/128.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
}

# 나라마다 category 표기가 달라서 부분일치
WANTED = {
    "CPI":  ("inflation rate", "core inflation", "cpi", "consumer price"),
    "PCE":  ("pce", "personal spending", "personal income"),
    "PPI":  ("producer price", "producer prices"),
    "고용":  ("non farm payrolls", "nonfarm", "unemployment rate",
            "employment change", "jobless claims"),
    "PMI":  ("pmi", "ism "),
    "GDP":  ("gdp growth", "gdp annual", "monthly gdp", "gdp"),
    "금리":  ("interest rate",),
}


def _label(category: str | None) -> str | None:
    c = (category or "").lower()
    if not c:
        return None
    for label, keys in WANTED.items():
        if any(k in c for k in keys):
            return label
    return None


def _epoch(raw: str) -> float | None:
    # tz 표기 없지만 UTC
    try:
        return (datetime.datetime.fromisoformat(raw)
                .replace(tzinfo=datetime.timezone.utc).timestamp())
    except (TypeError, ValueError):
        return None


# 1 이면 하루 50건 정도. 시끄러우면 repo Variables 에서 2 로 (10건 안팎)
MIN_IMPORTANCE = int(os.getenv("TE_MIN_IMPORTANCE", "1"))


async def fetch(client: httpx.AsyncClient, size: int = 60) -> list[NewsItem]:
    try:
        r = await client.get(API, params={"start": 0, "size": size},
                             headers=UA, timeout=20, follow_redirects=True)
        r.raise_for_status()
        rows = r.json()
    except Exception as e:
        print(f"[tradingeconomics] fetch 실패 ({type(e).__name__}): {e or '(메시지 없음)'}")
        return []

    items: list[NewsItem] = []
    for row in rows:
        label = _label(row.get("category"))
        if not label:
            continue
        try:
            if int(row.get("importance") or 1) < MIN_IMPORTANCE:
                continue
        except (TypeError, ValueError):
            pass
        rid, title = row.get("ID"), (row.get("title") or "").strip()
        if not rid or not title:
            continue
        country = (row.get("country") or "").strip()
        page = f"{SITE}{row.get('url') or ''}"
        # 지표 페이지 URL 이 매달 같음. id 안 붙이면 중복제거에 걸려 다음 달 발표 막힘
        url = f"{page}?i={rid}"
        items.append(
            NewsItem(
                source=SOURCE,
                unique_id=str(rid),
                title=f"[{country}] {title}" if country else title,
                url=url,
                body=(row.get("description") or "")[:2000],
                region_hint=f"지표:{label}/{country}",
                published_at=_epoch(row.get("date")),
            )
        )
    if rows:
        print(f"[tradingeconomics] {len(rows)}건 중 지표 {len(items)}건")
    return items
