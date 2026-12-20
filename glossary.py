"""고유명사 한글 표기 통일

Glamsterdam 이 9/18~30 사이 8가지 표기로 나가서 중복 판정/검색 깨짐
apply: 발행문용 (한글 변형만), canonicalize: 판정용 (영문까지 한글로)
사전은 수동 추가만 (find_variants 후보에 Stripe/Strive 같은 오탐 섞임)
"""

import re

import lang

# (표준, [원어], [한글 변형], 비고)
# 표준은 발행 이력 최다 표기. 바꾸면 과거 글과 갈림 (명백한 오음차만 예외)
TERMS: list[tuple[str, list[str], list[str], str]] = [
    ("글램스터담", ["Glamsterdam"],
     ["글램스테르담", "그램스테르담", "그램스타덤", "그램 스타덤", "글램스터댐",
      "글래머스테담", "글래스담스테르담", "글램스테담", "글램스테르댐"],
     "이더리움 업그레이드. 2026-10-06 세폴리아 적용"),
    ("헤고타", ["Hegota", "Hegotá"], ["르고타", "헤고따"],
     "글램스터담 다음 이더리움 업그레이드"),
    ("세폴리아", ["Sepolia"], [], "이더리움 테스트넷"),
    ("하이퍼리퀴드", ["Hyperliquid"],
     ["하퍼리퀴드", "하이브리퀴드", "하이브리디퀴드", "하이퍼리퀴트",
      "하이퍼리키드", "하이퍼리쿼드"], ""),
    ("시큐리타이즈", ["Securitize"], ["세큐리타이즈", "시큐리타이스"], "토큰화 플랫폼"),
    ("마이크로스트래티지", ["MicroStrategy"],
     ["마이크로스트레티지", "마이크로스트라테지"], ""),
    ("페이워드", ["Payward"], ["파이워드"], "크라켄 모회사"),
    ("비트트레이드", ["bitTrade"], ["비트레이드"], "일본 거래소"),
    ("프래그먼트", ["Fragment"], ["플래그먼트"], "스테이블코인 프로토콜"),
    ("유니크레디트", ["UniCredit"], ["유니크레딧"], ""),
    ("온도 파이낸스", ["Ondo Finance", "Ondo"], ["온도파이낸스"], "띄어쓰기 통일"),
    ("디나리", ["Dinari"], [], ""),
    ("파이어블록스", ["Fireblocks"], [], ""),
    ("체인링크", ["Chainlink"], [], ""),
    ("블랙록", ["BlackRock"], [], ""),
    ("카카오페이", ["KakaoPay", "Kakao Pay"], [], ""),
    ("카카오뱅크", ["KakaoBank", "Kakao Bank"], [], ""),
    ("잭엑스비티", ["ZachXBT"], ["잭스엑스비티", "잭스엑스티", "재크엑스비티"],
     "온체인 분석가"),
    ("유럽증권시장감독청", ["ESMA"], ["유럽증권시장청", "유럽증권시장감독국"], ""),
    ("밸리데이터", ["validator"], ["발리데이터", "벨리데이터"], ""),
    ("테스트넷", ["testnet"], ["테스트망"], ""),
    ("에어드랍", ["airdrop"], ["에어드롭"], ""),
    ("시큐리티즈", ["Securities"], ["시큐리티스", "서큐리티스"], "사명 일부일 때"),
    ("인더스트리스", ["Industries"], ["인더스트리즈"], "사명 일부일 때"),
    ("컨퍼런스", ["conference"], ["콘퍼런스"], ""),
]

VARIANTS: dict[str, str] = {
    v: canon for canon, _en, variants, _note in TERMS for v in variants
}

# 사전 모순은 import 때 바로 터뜨림
_dups = [v for canon, _e, vs, _n in TERMS for v in vs if VARIANTS[v] != canon]
if _dups:                                            # pragma: no cover
    raise ValueError(f"glossary: 변형이 두 표준에 걸려 있다 — {_dups}")

_FOLD: dict[str, str] = dict(VARIANTS)
for _canon, _ens, _vs, _n in TERMS:
    for _en in _ens:
        _FOLD[_en.lower()] = _canon

# 긴 것부터. 안 그러면 'Ondo Finance' 가 'Ondo' 로 먼저 잘림
_FOLD_ORDER = sorted(_FOLD, key=len, reverse=True)
_FOLD_RE = re.compile("|".join(re.escape(k) for k in _FOLD_ORDER), re.IGNORECASE)


def apply(data: dict) -> None:
    lang._replace_all(data, VARIANTS)


def canonicalize(text: str) -> str:
    # 판정 전용. 발행문에 쓰면 원어 표기 뭉개짐
    if not text:
        return text
    return _FOLD_RE.sub(lambda m: _FOLD[m.group(0).lower()], text)


_LOOKUP: list[tuple[re.Pattern, int]] = []
for _i, (_canon, _ens, _vars, _note) in enumerate(TERMS):
    _alts = [re.escape(_canon)] + [re.escape(v) for v in _vars] \
        + [re.escape(e) for e in _ens]
    _LOOKUP.append((re.compile("|".join(_alts), re.IGNORECASE), _i))


def prompt_block(*texts: str) -> str:
    # 원문에 걸린 항목만 (보통 0~3개). 전부 보내면 토큰 낭비
    haystack = " ".join(t for t in texts if t)
    if not haystack:
        return ""
    hits = [TERMS[i] for pat, i in _LOOKUP if pat.search(haystack)]
    if not hits:
        return ""
    lines = []
    for canon, ens, _vars, note in hits:
        tail = f" — {note}" if note else ""
        lines.append(f"- {ens[0]}: **{canon}**{tail}" if ens
                     else f"- **{canon}**{tail}")
    return ("\n\n## 고유명사 표기 (이 표기를 글자 그대로 쓸 것)\n"
            + "\n".join(lines)
            + "\n다르게 음차하지 말 것. 같은 사건이 매번 다른 이름으로 나가면"
              " 중복 판정과 검색이 깨진다.")
