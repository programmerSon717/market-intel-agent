"""같은 사건 중복 발행 방지. 헤드라인만 보고 판정 (모델 호출 없음)

2026-09-28 CCIP 2.0 한 건이 여섯 번 나감. 프롬프트 쪽 중복 판정은 한 회차 안의
형제 기사끼리는 못 봄 (이력에 아직 없음) -> 여기서 처리.

자카드는 재현 28%라 버림. IDF 가중 코사인 사용, 코퍼스는 set_corpus() (main 기동 때).
애매하면 발행 쪽 (RULES: Hybrid Deduplication 원칙). 문턱 바꾸면 tools/eval_dedup.py 돌릴 것.
"""

import math
import re

import glossary

# 0.42 = 오탐 0 되는 최저값. 0.40 이면 재현은 오르는데 XRP/BTC ETF 유입 기사끼리 묶임
SIM_FLOOR = 0.42
MIN_TOKENS = 3

# 점수 넘어도 공유 낱말(상투어 제외) 이보다 적으면 다른 사건
# 짧은 제목은 드문 낱말 2개로 문턱 넘음 (시세+실시간 0.420 오탐)
MIN_SHARED = 3

# 지표/거래소이슈 탭은 제목 틀이 같아서 오탐 ("<나라> <월> 제조업 PMI <숫자>")
# 빠져도 prompts_ko 모델 중복 판정은 그대로 걸림
SKIP_CATEGORIES = frozenset({
    "Global Macro", "US Rates", "Korea Rates", "US Equities", "Korea Equities",
    "거래소이슈",
})

_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:\.[0-9]+)?")
_HANGUL = re.compile(r"[가-힣]+")
# 긴 것부터 둘 것 ('으로는' 이 '는' 으로 잘림)
_TAIL = re.compile(
    r"(으로서|으로써|에서는|에서도|에게서|에게도|으로는|이라는|이라도|으로|에서|에게"
    r"|과의|와의|이라|라는|라도|까지|부터|에도|이나|만을|들을|들이|들은|이랑|한테"
    r"|처럼|같이|마다|조차|보다|로써|의|를|을|이|가|은|는|도|로|와|과|에|만|나|서|랑)$"
)

# 코퍼스 없을 때 대비용 (있으면 IDF 로 눌림)
STOPWORDS = frozenset("""
출시 도입 추진 검토 발표 공개 협력 체결 확대 지원 적용 예정 완료 시작 가능 관련
위해 통해 기능 사업 계획 전망 분석 보도 확인 강화 개시 대상 기반 신규 최초 공식
밝혔다 전했다 따르면 이번 지난 올해 내년 기준 규모 수준 가운데 대해 대한 위한
중인 중이다 했다 한다 된다 되는 하는 있는 없는 같은 다른 등의
""".split())

# 시황 상투어. 토큰에선 안 빼고 공유 낱말 셀 때만 제외 (회사만 다른 주가 기사 등)
TEMPLATE_WORDS = frozenset("""
주가 장중 상승 하락 급등 급락 반등 조정 강세 약세 시세 종가 시초가 최고치 최저치
순유입 순유출 유입 유출 거래량 시가총액 미결제약정
금리 기준금리 인상 인하 국채 수익률 물가 인플레이션 인플레이션율 지수 지표
제조업 서비스업 종합 속보치 확정치 예상치 전망치 성장률 실업률
억원 만원 달러 원화 엔화 유로 위안 위안화 파운드 루블 포인트 퍼센트
기록 경신 돌파 회복 규모 발행 공급
""".split())

_DF: dict[str, int] = {}
_N = 0


def tokens(headline: str) -> frozenset[str]:
    # 표기 흔들리면 판정 깨짐. canonicalize 먼저
    text = glossary.canonicalize(headline or "")

    out = {m.group(0).upper() for m in _LATIN.finditer(text)
           if len(m.group(0)) >= 2}
    for run in _HANGUL.findall(text):
        stem = _TAIL.sub("", run)
        # '온도'(Ondo) -> '온' 으로 잘려서 버려지던 문제
        if len(stem) < 2:
            stem = run
        if len(stem) >= 2 and stem not in STOPWORDS:
            out.add(stem)
    return frozenset(out)


def set_corpus(headlines) -> int:
    # 기동 때 1회. 8,600건에 1초 이내
    global _N
    _DF.clear()
    n = 0
    for h in headlines:
        n += 1
        for t in tokens(h):
            _DF[t] = _DF.get(t, 0) + 1
    _N = n
    return n


def weight(token: str) -> float:
    if not _N:
        return 1.0
    # +1: 처음 보는 고유명사가 제일 무겁게
    return math.log((_N + 1) / (_DF.get(token, 0) + 1)) + 1.0


def _cosine(a: frozenset[str], b: frozenset[str]) -> float:
    shared = a & b
    if not shared:
        return 0.0
    num = sum(weight(t) ** 2 for t in shared)
    na = math.sqrt(sum(weight(t) ** 2 for t in a))
    nb = math.sqrt(sum(weight(t) ** 2 for t in b))
    return num / (na * nb) if na and nb else 0.0


def same_event(a: str, b: str) -> tuple[bool, float]:
    ta, tb = tokens(a), tokens(b)
    if len(ta) < MIN_TOKENS or len(tb) < MIN_TOKENS:
        return False, 0.0
    # 상투어 빼고 셈. 안 빼면 {주가, 장중, 상승} 만으로 3개 참
    shared = (ta & tb) - TEMPLATE_WORDS
    if len(shared) < MIN_SHARED:
        return False, 0.0
    sim = _cosine(ta, tb)
    return sim >= SIM_FLOOR, sim


def skip(category: str) -> bool:
    return (category or "") in SKIP_CATEGORIES


def find_covered(headline: str, published) -> tuple[str, float] | None:
    # published 에 이번 회차에서 방금 보낸 것도 같이 넘길 것 (아직 이력에 없음)
    best: tuple[str, float] | None = None
    for prev in published:
        hit, sim = same_event(headline, prev)
        if hit and (best is None or sim > best[1]):
            best = (prev, sim)
    return best
