"""수집 소스 접근 점검. FadeHost 기동 때 한 번 돌려서 이 서버 IP 에서 되는지 봄

  python tools/fh_probe.py            현재 차단 소스 + 대체 후보
  python tools/fh_probe.py --all      config 의 RSS 전부

- 수집 코드와 같은 헤더(collectors.rss.UA)로 GET 한 번씩. 우회 시도 안 함
- 후보는 공식 사이트가 직접 내는 RSS 만. 넣을지는 결과 보고 따로 결정 (자동 반영 안 함)
"""
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import feedparser
import httpx

from collectors.rss import UA

# FadeHost 에서 막힌 것 (2026-12-21 03:32 KST 로그)
BLOCKED = [
    ("Arabian Business", "https://arabianbusiness.com/feed"),
    ("CryptoSlate 규제", "https://cryptoslate.com/regulation/feed/"),
    ("CryptoSlate", "https://cryptoslate.com/feed/"),
    ("Blockworks 정책", "https://blockworks.co/feed/category/policy"),
    ("업비트 공지 API", "https://api-manager.upbit.com/api/v1/announcements?os=web&page=1&per_page=20&category=all"),
]

# 같은 영역 공식 RSS 후보. Mac 에서 200 + 최근 글 있는 것만 남김 (2026-12-21)
# 뺀 것: Bitcoin Magazine 403, Bitcoin.com 규제 404, CryptoBriefing 빈 응답, Blockworks 전체 1년 전 글
# Blockworks 정책 피드도 최신 글이 1년 전이라 막힌 것과 무관하게 이미 죽은 피드
CANDIDATES = [
    ("Gulf Business (UAE)", "https://gulfbusiness.com/feed/"),
    ("The National 비즈니스 (UAE)", "https://www.thenationalnews.com/arc/outboundfeeds/rss/category/business/?outputType=xml"),
    ("Khaleej Times 비즈니스 (UAE)", "https://www.khaleejtimes.com/stories.rss?category=business"),
    ("CryptoNews", "https://cryptonews.com/news/feed/"),
    ("BeInCrypto", "https://beincrypto.com/feed/"),
    ("디지털애셋", "https://www.digitalasset.works/rss/allArticle.xml"),
]


async def probe(client, name, url):
    t0 = time.time()
    try:
        r = await client.get(url, timeout=20, follow_redirects=True, headers=UA)
        code, body = r.status_code, r.content
    except Exception as e:
        return name, url, f"ERR {type(e).__name__}", 0, 0, None
    n, newest = 0, None
    if code == 200 and not url.startswith("https://api-manager.upbit.com"):
        f = feedparser.parse(body)
        n = len(f.entries)
        ts = [time.mktime(e.published_parsed) for e in f.entries if getattr(e, "published_parsed", None)]
        newest = round((time.time() - max(ts)) / 3600, 1) if ts else None
    elif code == 200:
        n = body.count(b'"id"')
    return name, url, code, len(body), n, newest


async def main():
    targets = [("차단", *x) for x in BLOCKED] + [("후보", *x) for x in CANDIDATES]
    if "--all" in sys.argv:
        from config import settings
        targets += [("현행", s[0], s[1]) for s in settings.rss_sources]
    async with httpx.AsyncClient() as client:
        res = await asyncio.gather(*(probe(client, n, u) for _, n, u in targets))
    total = 0
    for (kind, _, _), (name, url, code, size, n, newest) in zip(targets, res):
        total += size
        age = f"최신 {newest}h" if newest is not None else ""
        print(f"[점검] {kind} {name}: {code} {size // 1024}KB 항목 {n} {age}")
    print(f"[점검] 합계 {len(targets)}개 {total // 1024}KB")


if __name__ == "__main__":
    asyncio.run(main())
