"""수집 -> 중복제거 -> 요약/분류 -> 탭별 발행.

첫 실행은 --warm 먼저 (안 하면 기존 뉴스 전부 새 글로 나감).

    python main.py --warm
    python main.py                        # 상시
    python main.py --once [--dry-run]     # Actions 용
    python main.py --since 2026-08-16     # 백필 (KST 00시 기준)
    python main.py --tg-since 2026-08-10  # TG 채널만 백필
    python main.py --digest | --resort | --reroute | --purge
"""
import asyncio
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import httpx

from collectors import (binance, bithumb, upbit, rss, telegram_channels, tg_web,
                        blockmedia_archive, blockmedia_research, coin68,
                        regulation)
import country
from config import settings
import eventdup
import glossary
from models import NewsItem
import prefilter
import publisher
from publisher import publish
from store import Store, normalize_url
import summarizer
import lang
from summarizer import summarize, summarize_briefing, summarize_insight

store = Store(settings.db_path)

KST = timezone(timedelta(hours=9))


def _arg_value(flag: str) -> str | None:
    if flag in sys.argv:
        i = sys.argv.index(flag)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return None


def filter_since(items: list[NewsItem], date_str: str) -> list[NewsItem]:
    """날짜 없는 건 버림. 통과시키면 오래된 공지까지 다 들어옴."""
    start = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=KST).timestamp()
    kept, undated = [], 0
    for it in items:
        if it.published_at is None:
            undated += 1
            continue
        if it.published_at >= start:
            kept.append(it)
    if undated:
        print(f"[since] 날짜 불명 {undated}건 제외")
    return kept


def normalize_category(cat: str | None) -> str:
    """모델이 'US policy', '미국정책' 식으로 줘서 라우팅 조용히 실패한 적 있음."""
    import topics as _topics

    if not cat:
        return "이슈"
    if cat in _topics.CATEGORIES:
        return cat
    lowered = cat.strip().lower()
    for known in _topics.CATEGORIES:
        if known.lower() == lowered:
            return known
    aliases = {
        "미국정책": "US Policy", "일본정책": "Japan Policy",
        "홍콩정책": "Hong Kong Policy", "싱가포르정책": "Singapore Policy",
        "싱가폴정책": "Singapore Policy", "uae정책": "UAE Policy",
        "베트남정책": "Vietnam Policy", "국내": "국내정책", "해외": "해외정책",
        "한국금리": "Korea Rates", "미국금리": "US Rates",
        "한국증시": "Korea Equities", "미국증시": "US Equities",
        "korea rate": "Korea Rates", "us rate": "US Rates",
        "korea equity": "Korea Equities", "us equity": "US Equities",
        "global macro": "Global Macro", "글로벌거시": "Global Macro",
        "중국": "China", "china": "China", "china policy": "China",
        "거래소 이슈": "거래소이슈", "거래소": "거래소이슈",
        "exchange": "거래소이슈", "exchange issue": "거래소이슈",
    }
    if lowered in aliases:
        return aliases[lowered]
    print(f"[분류] 알 수 없는 카테고리 '{cat}' → 이슈로 처리")
    return "이슈"


FRESH_SEC = 3 * 3600

MARKET_TABS = country.MARKET_TABS


def is_repost(item: NewsItem) -> bool:
    return item.source.startswith("TG:")


def topics_thread_id(category: str) -> int | None:
    import topics as _topics
    return _topics.thread_id_for(category)


def annotate_origin(data: dict, item: NewsItem):
    if is_repost(item):
        data["_repost"] = True
    if item.origin_url:
        data["origin_url"] = item.origin_url

    data["_source_name"] = item.source

    # 실시간 글도 시각 표기
    if item.published_at is None:
        return
    dt = datetime.fromtimestamp(item.published_at, KST)
    data["_posted_label"] = dt.strftime("%Y-%m-%d %H:%M KST")


def age_limit_hours(item: NewsItem) -> int:
    """규제 기사는 구글뉴스 색인이 늦어서 따로. 12시간 걸면 195건 중 1건 남음."""
    if (item.region_hint or "").endswith("/규제"):
        return settings.regulation_max_age_hours
    return settings.max_age_hours


# 중요도 문턱 낮게 받는 탭
POLICY_TABS = {"국내정책", "US Policy", "Japan Policy", "Hong Kong Policy",
               "Singapore Policy", "UAE Policy", "Vietnam Policy",
               "해외정책", "China"}


def importance_floor(category: str) -> int:
    """규제 기사는 3점이 많음. 전체를 3으로 내리면 이슈 탭에 홍보성 글 샘."""
    if category in POLICY_TABS:
        return settings.policy_min_importance
    return settings.min_importance


def is_stale(item: NewsItem) -> bool:
    """날짜 없으면(공지 등) 최신 취급."""
    limit = age_limit_hours(item)
    if not limit or item.published_at is None:
        return False
    return datetime.now(tz=KST).timestamp() - item.published_at > limit * 3600


def summarize_priority(item: NewsItem) -> tuple:
    """0 규제/정책, 1 일반, 2 리서치. 같은 tier 안에선 최신 먼저.
    오래된 순으로 하면 회당 상한(7건) 때문에 속보가 밀려서 12시간 제한에 걸림.
    """
    hint = item.region_hint or ""
    if "리서치" in hint:
        tier = 2
    elif "/규제" in hint or "정책" in hint:
        tier = 0
    else:
        tier = 1
    return (tier, -(item.published_at or 0))


def dedupe_items(items: list[NewsItem]) -> list[NewsItem]:
    """먼저 온 것만 남김. 수집 순서 의존 (collect_all 참고)."""
    seen_keys, seen_urls, out = set(), set(), []
    for it in items:
        key = Store.make_key(it.source, it.unique_id)
        if key in seen_keys:
            continue
        # 같은 매체 여러 피드. 여기서 안 거르면 요약 한도 두 배로 씀
        url_key = normalize_url(it.url)
        if url_key and url_key in seen_urls:
            continue
        seen_keys.add(key)
        if url_key:
            seen_urls.add(url_key)
        out.append(it)
    dropped = len(items) - len(out)
    if dropped:
        print(f"[중복] 수집 단계에서 같은 글 {dropped}건 정리")
    return out


def publish_order(items: list[NewsItem]) -> list[NewsItem]:
    """과거 먼저. 텔레그램은 탭 열면 맨 아래로 감."""
    return sorted(items, key=lambda i: i.published_at or float("inf"))


# 스로틀이 모델별이라 올려도 됨 (전역일 땐 2 넘기면 429)
SUMMARY_CONCURRENCY = int(os.getenv("SUMMARY_CONCURRENCY", "6"))

# 나머지는 발행 몫
SUMMARIZE_BUDGET_RATIO = 0.6

# 10이면 직전 회차도 못 덮음 (2026-09-28 CCIP 2.0 6번 나감)
DEDUP_RECENT = int(os.getenv("DEDUP_RECENT", "120"))

# 모델 쪽(12h)보다 넓게. 하루 넘어 다시 나오는 사건 있음
DEDUP_CODE_HOURS = int(os.getenv("DEDUP_CODE_HOURS", "36"))
DEDUP_CODE_LIMIT = int(os.getenv("DEDUP_CODE_LIMIT", "500"))

_corpus_loaded = False


def _ensure_corpus() -> None:
    """eventdup IDF. 발행 헤드라인 기준이라 새 고유명사 자동 반영."""
    global _corpus_loaded
    if _corpus_loaded:
        return
    n = eventdup.set_corpus(store.all_headlines())
    _corpus_loaded = True
    print(f"[중복] 발행 이력 {n:,}건으로 낱말 희귀도 학습")

# None(요약 실패)이랑 섞지 말 것. 이건 seen 안 찍고 다음 실행으로 넘김
SKIPPED = object()


async def _summarize_one(item: NewsItem, recent: list | None = None) -> dict | None:
    if item.deep:
        data = await summarize_briefing(item)
    elif is_repost(item):
        posted = (
            datetime.fromtimestamp(item.published_at, KST).strftime("%Y-%m-%d %H:%M")
            if item.published_at else "불명"
        )
        data = await summarize_insight(item, posted)
    else:
        data = await summarize(item, recent)
    # 아바ランチ, 무期限 같은 반번역. 프롬프트로 안 막힘
    if data and not await lang.ensure(data):
        print(f"[skip] 한국어 표기 보정 실패: {item.title[:50]}")
        return None
    # 음차 흔들리면 중복 판정, 검색 같이 깨짐
    if data:
        glossary.apply(data)
    return data


async def _summarize_ahead(items: list[NewsItem],
                           deadline: float | None = None,
                           recent: list | None = None) -> list:
    """결과 순서 유지. 발행은 레이트리밋 때문에 순차로 둠."""
    sem = asyncio.Semaphore(SUMMARY_CONCURRENCY)
    skipped = 0

    async def one(it: NewsItem):
        nonlocal skipped
        async with sem:
            # 빼면 job 타임아웃에 잘려서 발행 0 (9일 헛돈 적 있음)
            if (deadline and time.monotonic() > deadline) or summarizer.all_exhausted():
                skipped += 1
                return SKIPPED
            try:
                return await _summarize_one(it, recent)
            except Exception as e:
                print(f"[요약] 실패({it.title[:40]}): {e}")
                return None

    out = await asyncio.gather(*[one(i) for i in items])
    if skipped:
        print(f"[요약] {skipped}건은 시간/한도 부족 — 손대지 않고 다음 실행으로 넘김")
    return out


async def process_items(client: httpx.AsyncClient, items: list[NewsItem], warm: bool,
                        dry_run: bool = False):
    stats: dict[str, int] = {}
    budget = settings.run_budget_sec
    started = time.monotonic()
    deferred = 0
    dup = 0
    dropped = 0
    covered = 0
    same_event = 0
    irrelevant = 0        # 무관 or 요약 실패
    low_importance = 0

    ordered = publish_order(dedupe_items(items))
    stale = 0

    # 모델은 같은 회차 형제 기사끼리 못 잡아서 코드로 한 번 더. 발행 때마다 append
    _ensure_corpus()
    dedup_heads = [h for cat, h in
                   store.recent_headlines(hours=DEDUP_CODE_HOURS,
                                          limit=DEDUP_CODE_LIMIT)
                   if not eventdup.skip(cat)]

    # 여기서 걸러야 요약 한도 안 버림
    pending = [i for i in ordered
               if not store.is_seen(Store.make_key(i.source, i.unique_id))
               and not store.is_url_seen(i.url)
               and not is_stale(i)
               and not prefilter.is_offtopic(i)
               and not prefilter.is_price_story(i)]
    # 회당 몇 건만 요약되니 이 순서가 곧 발행 내용. 발행 순서(RULES: 발행 순서)랑 별개
    pending.sort(key=summarize_priority)
    if pending:
        head = pending[0]
        print(f"[우선순위] {len(pending)}건 대기 — 선두: {head.title[:40]}")
    if budget:
        # CI 용. 처리량 = 동시 실행 수 x (RPM / 60)
        per_item = 60.0 / (summarizer.RATE_LIMIT_RPM * SUMMARY_CONCURRENCY)
        cap = max(1, int(budget * SUMMARIZE_BUDGET_RATIO / per_item))
        if len(pending) > cap:
            print(f"[요약] 시간 상한 고려해 {len(pending)}건 중 {cap}건만 처리")
            pending = pending[:cap]

    summaries: dict[str, dict | None] = {}
    # 요약 끝나고 다시 세팅됨
    publish_until = (started + budget) if budget else None
    if pending and not warm:
        print(f"[요약] {len(pending)}건 병렬 처리 시작 (동시 {SUMMARY_CONCURRENCY})")
        deadline = (started + budget * SUMMARIZE_BUDGET_RATIO) if budget else None
        recent = store.recent_for_dedup(hours=12, limit=DEDUP_RECENT)
        t0 = time.monotonic()
        results = await _summarize_ahead(pending, deadline, recent)
        took = time.monotonic() - t0
        summaries = {Store.make_key(i.source, i.unique_id): d
                     for i, d in zip(pending, results) if d is not SKIPPED}
        print(f"[요약] 완료 — 유효 {sum(1 for d in results if d and d is not SKIPPED)}건"
              f" ({took:.0f}초)")
        # 발행 시간 따로 안 주면 요약만 하고 발행 0건 (유효 18건 버린 적 있음)
        if budget:
            publish_until = time.monotonic() + budget * (1 - SUMMARIZE_BUDGET_RATIO)
            if took > budget:
                print(f"[요약] 예산({budget}초) 초과 — 발행에 "
                      f"{budget * (1 - SUMMARIZE_BUDGET_RATIO):.0f}초 따로 배정")

    for item in ordered:
        # seen 찍기 전에 끊어야 유실 안 됨
        if publish_until and time.monotonic() > publish_until:
            deferred += 1
            continue

        key = Store.make_key(item.source, item.unique_id)
        if store.is_seen(key):
            continue

        if store.is_url_seen(item.url):
            if not dry_run:
                store.mark_seen(key, item.source, item.title)
            dup += 1
            continue

        # 요약 못 한 건 seen 찍지 말 것. 찍으면 영영 사라짐
        outdated = is_stale(item)
        # 가격 기사 요약하다 한도 소진 (2026-09-03 발행 78건에 호출 500건)
        offtopic = prefilter.is_offtopic(item) or prefilter.is_price_story(item)
        if budget and not warm and not outdated and not offtopic and key not in summaries:
            deferred += 1
            continue

        if not dry_run:
            store.mark_seen(key, item.source, item.title)
            store.mark_url_seen(item.url, item.source, item.title)
        if warm:
            continue

        if outdated:
            stale += 1
            continue
        if offtopic:
            dropped += 1
            continue

        data = summaries[key] if key in summaries else await _summarize_one(item)
        if data is None:
            irrelevant += 1
            print(f"[skip] 무관/실패: {item.title[:60]}")
            continue
        if data.get("duplicate"):
            covered += 1
            print(f"[skip] 이미 발행된 내용: {item.title[:56]}")
            continue
        # 거래소이슈는 2~3점이 대부분이라 문턱 걸면 탭 빔
        cat_raw = normalize_category(data.get("category"))
        exempt = item.force_category or cat_raw == "거래소이슈"
        floor = importance_floor(cat_raw)
        if not exempt and data.get("importance", 0) < floor:
            low_importance += 1
            print(f"[skip] 중요도 {data.get('importance')}(문턱 {floor}): {item.title[:52]}")
            continue

        cat = cat_raw
        # 프롬프트만으론 국가 자주 틀림
        cat, why = country.enforce(cat, data)
        if why:
            print(f"[분류보정] {why}: {data.get('headline','')[:45]}")
        if item.force_category and cat != item.force_category:
            print(f"[탭지정] {cat} → {item.force_category}: {item.title[:45]}")
            cat = item.force_category
        headline = (data.get("headline") or "").strip()
        if headline and not eventdup.skip(cat):
            hit = eventdup.find_covered(headline, dedup_heads)
            if hit:
                same_event += 1
                print(f"[skip] 같은 사건({hit[1]:.2f}): {headline[:44]}")
                print(f"       이미 발행 → {hit[0][:44]}")
                continue

        if cat in MARKET_TABS and is_repost(item):
            # 커뮤니티 시황 코멘트는 근거 확인 불가
            print(f"[skip] 커뮤니티 출처는 {cat} 탭에 넣지 않음: {item.title[:50]}")
            continue
        data["category"] = cat
        stats[cat] = stats.get(cat, 0) + 1
        annotate_origin(data, item)

        if dry_run:
            print(f"[dry-run][{cat}] 중요도{data.get('importance')} {data['headline'][:55]}")
            continue

        msg_id = await publish(client, data, item.url,
                               image_url=item.image_url, image=item.image)
        if msg_id:
            if headline and not eventdup.skip(cat):
                dedup_heads.append(headline)
            _, origin = publisher.origin_of(data)
            ids = [i for i in data.get("_message_ids", []) if i != msg_id]

            mirror_ids = []
            if item.mirror_to and item.mirror_to != cat:
                mtid = topics_thread_id(item.mirror_to)
                body = data.get("_rendered", "")
                if mtid and body:
                    mid2 = await publisher.send_raw(client, body, mtid)
                    if mid2:
                        mirror_ids.append(mid2)
                        print(f"[미러] {cat} → {item.mirror_to} 탭에도 발행 "
                              f"({data['headline'][:34]})")

            store.record_published(key, msg_id, topics_thread_id(cat),
                                   origin or item.url, data["headline"],
                                   category=cat, lede=data.get("lede", ""),
                                   text=data.get("_rendered", ""), extra_ids=ids,
                                   photo_file_id=data.get("_photo_file_id", ""),
                                   origin_at=item.published_at,
                                   mirror_ids=mirror_ids)
        await asyncio.sleep(5)  # 사진+본문 2건이라

    total = sum(stats.values())
    if total:
        dist = "  ".join(f"{k}:{v}" for k, v in stats.items())
        print(f"\n[집계] 발행대상 {total}건 — {dist}")
    if deferred:
        print(f"[집계] 시간 상한({budget}초) 도달 — {deferred}건은 다음 실행으로 미룸")
    if stale:
        print(f"[집계] 과거 기사 {stale}건 제외 "
              f"(일반 {settings.max_age_hours}시간 / 규제 {settings.regulation_max_age_hours}시간)")
    if dup:
        print(f"[집계] 다른 피드로 이미 처리한 같은 기사 {dup}건 제외")
    if dropped:
        print(f"[집계] 요약 전에 걸러낸 기사(무관·가격) {dropped}건 제외 (요약 안 함)")
    if covered:
        print(f"[집계] 이미 발행한 글에 내용이 다 들어 있어 제외 {covered}건 (모델 판정)")
    if same_event:
        print(f"[집계] 같은 사건이 이미 나가 제외 {same_event}건 (코드 판정)")
    # 한도 리셋이 KST 16시라 하루 경계도 16시
    waste = {"무관": irrelevant, "중요도": low_importance,
             "중복(모델)": covered, "중복(코드)": same_event}
    waste = {k: v for k, v in waste.items() if v}

    calls = summarizer.drain_calls()
    if calls or waste:
        day = datetime.now(tz=KST).replace(minute=0, second=0, microsecond=0)
        day = (day - timedelta(hours=16)).strftime("%Y-%m-%d")
        tot = store.add_call_counts(day, calls)
        if waste:
            store.add_call_counts(f"{day}|버림", waste)
        by_kind: dict[str, int] = {}
        for k, v in tot.items():
            by_kind[k.split("|")[-1]] = by_kind.get(k.split("|")[-1], 0) + v
        print(f"[한도] 오늘(16시 기준 {day}) 누적 호출 {sum(tot.values()):,}회 — "
              + "  ".join(f"{k}:{v}" for k, v in sorted(by_kind.items(),
                                                        key=lambda kv: -kv[1])))
        if waste:
            print("[한도] 이번 회차 요약 후 버림 — "
                  + "  ".join(f"{k}:{v}" for k, v in waste.items()))

    audited = prefilter.flush_audit()
    if audited:
        print(f"[집계] 프리필터 감사 {audited}건 기록 "
              f"({prefilter.AUDIT_FILE}) — 아직 막지 않음")


async def recent_tg_web(client: httpx.AsyncClient, hours: int = 6) -> list[NewsItem]:
    if not settings.tg_web_channels:
        return []
    since = datetime.now(tz=KST).timestamp() - hours * 3600
    items: list[NewsItem] = []
    for ch in settings.tg_web_channels:
        items += await tg_web.fetch_since(client, ch, since, max_pages=2)
    return items


async def collect_all(client: httpx.AsyncClient) -> list[NewsItem]:
    items: list[NewsItem] = []
    items += await binance.fetch(client)
    items += await upbit.fetch(client)
    items += await bithumb.fetch(client)   # 업비트가 클라우드 IP 막음. 국내는 빗썸으로
    # 리서치가 RSS 보다 먼저. 순서 바꾸면 이슈 탭 강제 풀림
    items += await blockmedia_research.fetch(client)
    items += await rss.fetch_all(client, settings.rss_sources)
    items += await coin68.fetch(client)      # RSS 없음
    items += await regulation.fetch_all(client, settings.regulation_sources)
    items += await recent_tg_web(client)
    items += await telegram_channels.fetch()
    return items


async def exchange_loop(client: httpx.AsyncClient):
    while True:
        items = []
        items += await binance.fetch(client)
        items += await upbit.fetch(client)
        await process_items(client, items, warm=False)
        await asyncio.sleep(settings.poll_exchange_sec)


async def rss_loop(client: httpx.AsyncClient):
    while True:
        items = await blockmedia_research.fetch(client)
        items += await rss.fetch_all(client, settings.rss_sources)
        items += await telegram_channels.fetch()
        await process_items(client, items, warm=False)
        await asyncio.sleep(settings.poll_rss_sec)


async def main():
    warm_only = "--warm" in sys.argv
    once = "--once" in sys.argv
    since = _arg_value("--since")
    dry_run = "--dry-run" in sys.argv

    tg_since = _arg_value("--tg-since")
    do_digest = "--digest" in sys.argv
    digest_hours = int(_arg_value("--hours") or 1)

    async with httpx.AsyncClient() as client:
        if do_digest:
            import digest
            await digest.run(client, store, hours=digest_hours, dry_run=dry_run)
            return

        if "--purge" in sys.argv:
            import purge
            await purge.run(client, store, only=_arg_value("--only"), dry_run=dry_run)
            return

        if "--resort" in sys.argv:
            import resort
            await resort.run(client, store, only=_arg_value("--only"), dry_run=dry_run)
            return

        if "--reroute" in sys.argv:
            import reroute
            only = _arg_value("--only")
            await reroute.run(client, store, dry_run=dry_run,
                              only={c.strip() for c in only.split(",")} if only else None)
            return

        if tg_since:
            start = datetime.strptime(tg_since, "%Y-%m-%d").replace(tzinfo=KST).timestamp()
            print(f"[TG백필] {tg_since} 00:00 KST 이후 채널 글 수집")
            items = []
            for ch in settings.tg_web_channels:
                items += await tg_web.fetch_since(client, ch, start)
            if not items:
                # 비공개 채널은 웹 미리보기 비어 있음
                items = await telegram_channels.fetch_since(start)
            items = publish_order(items)
            withpic = sum(1 for i in items if i.image)
            print(f"[TG백필] 대상 {len(items)}건 (이미지 포함 {withpic}건)"
                  f"{' — dry-run: 발행하지 않음' if dry_run else ''}")
            await process_items(client, items, warm=False, dry_run=dry_run)
            return

        if since:
            print(f"[백필] {since} 00:00 KST 이후 뉴스 수집")
            items = await collect_all(client)
            # RSS 는 최신 몇 건뿐이라 사이트맵으로 보강
            items += await blockmedia_archive.fetch_date(client, since)
            items = filter_since(items, since)
            items = publish_order(items)
            print(f"[백필] 대상 {len(items)}건"
                  f"{' (dry-run: 발행하지 않음)' if dry_run else ''}")
            await process_items(client, items, warm=False, dry_run=dry_run)
            return

        if warm_only:
            items = await collect_all(client)
            await process_items(client, items, warm=True)
            print(f"[warm] {len(items)}건 등록 완료. 이제 python main.py 로 실행하세요.")
            return

        if "--ask" in sys.argv:
            import assistant
            await assistant.ask_once(store, _arg_value("--ask") or "")
            return

        if "--answer" in sys.argv:
            # bot.yml 에서 스윕 사이 대기 시간에 호출
            import assistant
            await assistant.run(client, store,
                                seconds=int(_arg_value("--seconds") or 240),
                                dry_run=dry_run)
            return

        if "--urgent" in sys.argv:
            import urgent
            items = await urgent.collect(client)
            if items:
                for i in items:
                    print(f"  · {i.title[:58]}  [{i.region_hint}]")
            await process_items(client, items, warm=False, dry_run=dry_run)
            return

        if once:
            items = await collect_all(client)
            print(f"[once] {len(items)}건 수집"
                  f"{' — dry-run: 발행하지 않음' if dry_run else ''}")
            # dry_run 빠뜨려서 실제 발행된 적 있음
            await process_items(client, items, warm=False, dry_run=dry_run)
            print("[once] 완료")
            return

        if settings.use_topics:
            import topics

            mapping = topics._load()
            if not mapping:
                print("[경고] USE_TOPICS=true 인데 topics.json 이 없습니다. "
                      "먼저 python setup_topics.py 를 실행하세요.")
            else:
                print(f"[topics] 탭 라우팅 활성: {mapping}")

        await asyncio.gather(
            exchange_loop(client),
            rss_loop(client),
        )


if __name__ == "__main__":
    asyncio.run(main())
