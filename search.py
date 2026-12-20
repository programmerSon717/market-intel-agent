"""발행 이력 검색 ('자료검색' 탭)

BM25 x 최신성. 벡터DB 안 씀: 코퍼스 2MB 이내라 BM25 로 충분, 임베딩은 무료 한도 먹음.
구어 질문은 SYNONYMS 로 메우고 최종 선택은 answer.py 에서 모델이.
2026-10-01 이전 발행분엔 같은 사건 중복이 있어서 eventdup 으로 묶어서 보여줌.
"""

import math
import os
import re
import time

import eventdup
import glossary

# BM25 기본값. 짧은 문서라 튜닝해도 별 차이 없음
K1 = 1.5
B = 0.75

HALFLIFE_DAYS = float(os.getenv("SEARCH_HALFLIFE_DAYS", "14"))
# 질문에 '요번/최근' 등 있을 때
RECENT_HALFLIFE_DAYS = float(os.getenv("SEARCH_RECENT_HALFLIFE_DAYS", "4"))

RECENCY_WORDS = ("요번", "이번", "최근", "방금", "지금", "오늘", "어제", "며칠",
                 "새로", "신규", "최신", "근데 뭐", "나왔")

# 발행글에 실제 쓰인 표현만 넣을 것
SYNONYMS: dict[str, tuple[str, ...]] = {
    "업뎃": ("업그레이드", "업데이트", "출시", "도입", "버전"),
    "업데이트": ("업그레이드", "출시", "도입", "버전"),
    "업그레이드": ("업데이트", "출시", "하드포크", "포크"),
    "규제": ("법안", "당국", "정책", "감독"),
    "상장": ("거래지원", "마켓"),
    "해킹": ("탈취", "익스플로잇", "유출", "피해"),
    "제휴": ("협력", "파트너십", "협약", "맞손"),
    "투자": ("유치", "펀딩", "라운드"),
    "출금": ("입출금", "인출"),
    "소송": ("제소", "기소", "고발"),
    "승인": ("허가", "인가"),
    "금리": ("기준금리", "인하", "인상"),
    "가격": ("시세", "급등", "급락"),
    "스테이블": ("스테이블코인",),
    "인수": ("지분", "합병"),
    "출시": ("공개", "가동", "개시", "론칭"),
}
# '코인' -> '가상자산' 같은 넓은 확장 금지 (엉뚱한 엔화 코인 기사가 2위로 뜸)

# 1.0 이면 '업데이트'만 맞은 지캐시 기사가 CCIP 2.0 보다 위로 감
EXPAND_WEIGHT = 0.4

# 질문 전용. eventdup 토크나이저에 넣지 말 것 (중복 판정 문턱이 그 기준, RULES: 사건 단위 코드 중복)
_VERB_TAIL = re.compile(
    r"(한다는|한다고|한다|했다는|했다고|했다|하는|하기로|하려|했던|할|해서|해라"
    r"|된다는|된다고|된다|됐다는|됐다고|됐다|되는|되기로|당했|당한"
    r"|이라는|이라고|라는|라고|려고|려는|인가|인지|이냐|냐고)$"
)

QUESTION_WORDS = frozenset("""
뭐임 뭐야 뭔데 뭐지 뭔가 무엇 어떻게 어떤 어디 언제 누가 왜 얼마 알려줘 알려 궁금
궁금해 궁금한데 찾아줘 찾아 보여줘 보여 정리 정리해줘 설명 설명해줘 해줘 해줭
있나 있어 있음 됐다는데 했다는데 한다는데 라는데 다는데 그거 그게 이거 이게 저거
관련 내용 기사 자료 소식 얘기 이야기 말이야 말인데 좀 요번 이번 저번 그때 아까
""".split())


def expand(question: str) -> tuple[list[str], list[str]]:
    # (핵심어, 확장어). 확장어는 EXPAND_WEIGHT 로 깎아야 해서 따로 반환
    text = glossary.canonicalize(question or "")
    core: list[str] = []
    for tok in eventdup.tokens(text):
        if tok in QUESTION_WORDS:
            continue
        core.append(tok)
        stem = _VERB_TAIL.sub("", tok)
        if len(stem) >= 2 and stem != tok and stem not in QUESTION_WORDS:
            core.append(stem)

    extra: list[str] = []
    for tok in core:
        extra.extend(SYNONYMS.get(tok, ()))
    # '업뎃됐다는데' 처럼 어간이 안 잘리는 경우 보완
    for key, syns in SYNONYMS.items():
        if key in text:
            if key not in core:
                core.append(key)
            extra.extend(syns)

    core = list(dict.fromkeys(core))
    extra = [t for t in dict.fromkeys(extra) if t not in core]
    return core, extra


def wants_recent(question: str) -> bool:
    return any(w in (question or "") for w in RECENCY_WORDS)


class Index:
    """인메모리 BM25. 8,600건에 20MB 이내"""

    def __init__(self) -> None:
        self.docs: list[dict] = []
        self.df: dict[str, int] = {}
        self.postings: dict[str, list[int]] = {}
        self.avgdl = 1.0

    def build(self, rows) -> int:
        # rows 컬럼 순서는 Store.searchable() 와 맞출 것
        self.docs.clear()
        self.df.clear()
        self.postings.clear()
        total_len = 0
        for key, cat, headline, lede, msg_id, thread_id, url, ts in rows:
            # 본문은 HTML/해시태그 잡음이 커서 뺌
            toks = eventdup.tokens(f"{headline} {lede or ''}")
            if not toks:
                continue
            i = len(self.docs)
            self.docs.append({
                "key": key, "category": cat or "", "headline": headline,
                "lede": lede or "", "message_id": msg_id, "thread_id": thread_id,
                "url": url or "", "published_at": ts or 0.0, "len": len(toks),
            })
            total_len += len(toks)
            for t in toks:
                self.df[t] = self.df.get(t, 0) + 1
                self.postings.setdefault(t, []).append(i)
        self.avgdl = (total_len / len(self.docs)) if self.docs else 1.0
        return len(self.docs)

    def _idf(self, term: str) -> float:
        n = len(self.docs)
        df = self.df.get(term, 0)
        if not df:
            return 0.0
        return max(0.0, math.log((n - df + 0.5) / (df + 0.5) + 1.0))

    def search(self, question: str, limit: int = 8,
               now: float | None = None) -> list[dict]:
        core, extra = expand(question)
        if not core or not self.docs:
            return []
        now = now or time.time()
        halflife = (RECENT_HALFLIFE_DAYS if wants_recent(question)
                    else HALFLIFE_DAYS) * 86400

        scores: dict[int, float] = {}
        hits: dict[int, list[str]] = {}
        core_hit: set[int] = set()
        for term, mult in [(t, 1.0) for t in core] + \
                          [(t, EXPAND_WEIGHT) for t in extra]:
            idf = self._idf(term)
            if idf <= 0:
                continue
            for i in self.postings.get(term, ()):
                d = self.docs[i]
                # 토큰이 집합이라 tf=1 고정
                norm = K1 * (1 - B + B * d["len"] / self.avgdl)
                scores[i] = scores.get(i, 0.0) + mult * idf * (K1 + 1) / (1 + norm)
                hits.setdefault(i, []).append(term)
                if mult == 1.0:
                    core_hit.add(i)

        # 확장어만 맞은 기사 제외 ('업데이트'만 맞은 지캐시/Taiko 기사)
        scores = {i: s for i, s in scores.items() if i in core_hit}
        if not scores:
            return []

        ranked = []
        for i, base in scores.items():
            age = max(0.0, now - self.docs[i]["published_at"])
            recency = 0.5 ** (age / halflife) if halflife > 0 else 1.0
            # 바닥 0.15 없으면 1년 전 기사는 사실상 0점
            ranked.append((base * (0.15 + 0.85 * recency), base, i))
        ranked.sort(reverse=True)

        out: list[dict] = []
        for score, base, i in ranked:
            d = self.docs[i]
            for prev in out:
                if eventdup.same_event(d["headline"], prev["headline"])[0]:
                    prev["dupes"] += 1
                    prev["first_at"] = min(prev["first_at"], d["published_at"])
                    break
            else:
                out.append({**d, "score": score, "bm25": base,
                            "matched": sorted(set(hits.get(i, []))),
                            "dupes": 0, "first_at": d["published_at"]})
                if len(out) >= limit:
                    break
        return out


_index: Index | None = None


def index(store, rebuild: bool = False) -> Index:
    global _index
    if _index is not None and not rebuild:
        return _index
    eventdup.set_corpus(store.all_headlines())
    idx = Index()
    n = idx.build(store.searchable())
    _index = idx
    print(f"[검색] 발행글 {n:,}건 색인 완료")
    return idx


_TAG = re.compile(r"<[^>]+>")


def channel_link(chat_id: str, message_id: int, thread_id: int | None) -> str:
    # 비공개 그룹은 t.me/c/<id에서 -100 뗀 것>/<토픽>/<글>
    chat_id = (chat_id or "").strip()
    if not message_id:
        return ""
    if chat_id.startswith("@"):
        return f"https://t.me/{chat_id[1:]}/{message_id}"
    digits = chat_id.lstrip("-")
    if digits.startswith("100"):
        digits = digits[3:]
    if not digits.isdigit():
        return ""
    if thread_id:
        return f"https://t.me/c/{digits}/{thread_id}/{message_id}"
    return f"https://t.me/c/{digits}/{message_id}"
