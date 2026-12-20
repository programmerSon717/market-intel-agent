"""긴급 레인. 지표 발표, FOMC, 잭슨홀용.

20분 폴링으론 늦어서 소스 몇 곳만 짧은 주기로 따로 돌림 (2026-08-28 잭슨홀 누락)
"""
import re

import httpx

from collectors import fed_speech, rss, te_calendar, tradingeconomics
from config import settings
from models import NewsItem

# 미국 건은 미국매크로로 분리. country.enforce() 와 방향 맞출 것
US_TAB = "US Rates"
TARGET_TAB = "Global Macro"

# 미국 거시는 이슈 탭에도
MIRROR_TAB = "이슈"

_US = re.compile(
    r"미국|美|연준|연방준비|\bfed\b|\bfomc\b|united states|\bu\.s\.|\bUS\b|"
    r"워시|잭슨홀|jackson\s?hole")


def is_us(title: str, region_hint: str) -> bool:
    return bool(_US.search(f"{title} {region_hint}"))


def target_tab(title: str, region_hint: str) -> str:
    return US_TAB if is_us(title, region_hint) else TARGET_TAB


def should_mirror(label: str, title: str, region_hint: str) -> bool:
    if label in ("FOMC", "잭슨홀"):
        return True
    return is_us(title, region_hint)

# 제목만 봄. 본문까지 보면 오탐 폭증
# 인플레이션 단독은 논평까지 걸려서 상승/둔화 등이랑 같이 있을 때만
KEYWORDS: dict[str, str] = {
    "CPI":   r"소비자\s?물가|\bcpi\b|인플레이션.{0,25}(상승|하락|둔화|가속|지표|기록|예상|%)|기조적\s?인플레",
    "PCE":   r"\bpce\b|개인\s?소비\s?지출",
    "PPI":   r"생산자\s?물가|\bppi\b",
    "고용":   r"비농업|고용\s?(지표|보고서|동향|시장)|노동\s?시장|실업률|실업수당|nonfarm|non-farm|unemployment|payroll",
    "PMI":   r"\bism\b|\bpmi\b|구매관리자",
    "GDP":   r"\bgdp\b|국내총생산|성장률|\d\s?분기[^,]{0,30}성장",
    "FOMC":  r"\bfomc\b|연방공개시장위원회|금리\s?(결정|인상|인하|동결|경로)|기준금리|점도표|매파|비둘기파|긴축|완화\s?기조|양적\s?긴축|\bqt\b|\bqe\b",
    "유동성": r"신용\s?스프레드|대출\s?(기준|태도)|자금\s?조달|기업\s?자금|금융\s?여건|유동성",
    "잭슨홀": r"잭슨홀|jackson\s?hole",
    # 관세, 이민 기사 도배 방지. 주제어 같이 있을 때만
    "트럼프": r"(트럼프|trump).{0,40}(암호화폐|가상자산|크립토|비트코인|블록체인|스테이블코인|crypto|bitcoin|"
             r"연준|\bfed\b|금리|인플레이션|관세.{0,10}물가|고용|실업|증시|달러)|"
             r"(암호화폐|가상자산|크립토|비트코인|블록체인|연준|금리|인플레이션).{0,40}(트럼프|trump)",
}
_COMPILED = {k: re.compile(v, re.I) for k, v in KEYWORDS.items()}


def urgency_of(title: str) -> str | None:
    t = title or ""
    for label, pat in _COMPILED.items():
        if pat.search(t):
            return label
    return None


async def collect(client: httpx.AsyncClient) -> list[NewsItem]:
    hits: list[NewsItem] = []

    # 캘린더 수치. 기사보다 빠름
    for it in await te_calendar.fetch(client):
        it.force_category = target_tab(it.title, it.region_hint)
        if should_mirror("지표", it.title, it.region_hint):
            it.mirror_to = MIRROR_TAB
        hits.append(it)

    for it in await tradingeconomics.fetch(client):
        label = it.region_hint.split("/")[0].removeprefix("지표:") or "지표"
        it.force_category = target_tab(it.title, it.region_hint)
        if should_mirror(label, it.title, it.region_hint):
            it.mirror_to = MIRROR_TAB
        hits.append(it)

    # 연설 본문. press_all.xml 엔 연설이 없음
    for it in await fed_speech.fetch(client):
        it.force_category = US_TAB
        it.mirror_to = MIRROR_TAB
        it.deep = True
        hits.append(it)

    rss_items = await rss.fetch_all(client, settings.urgent_sources)
    for it in rss_items:
        label = urgency_of(it.title)
        if not label:
            continue
        it.region_hint = f"{it.region_hint}/긴급:{label}".lstrip("/")
        it.force_category = target_tab(it.title, it.region_hint)
        if should_mirror(label, it.title, it.region_hint):
            it.mirror_to = MIRROR_TAB
        # 문장 단위로 보는 건이라 심층 요약
        if label in ("FOMC", "잭슨홀"):
            it.deep = True
        hits.append(it)

    mirrored = sum(1 for i in hits if i.mirror_to)
    if hits or rss_items:
        print(f"[긴급] 지표·정책 이벤트 {len(hits)}건 "
              f"(그중 {mirrored}건은 {MIRROR_TAB} 탭에도 발행)")
    return hits
