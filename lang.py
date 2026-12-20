"""발행 전 가나/한자 잔여 검사

프롬프트로 막아도 하루 351건 중 9건꼴로 샘 (예: "아바ランチ", "무期限").
GLOSSARY 치환 -> 남은 조각만 모델 번역 -> 그래도 남으면 로그 남기고 발행.
JSON 통째 재작성은 사실관계 바뀔 수 있어서 안 함 (RULES: 사실 변조 방지)
괄호 안 원어 병기는 허용 (RULES: 언어 잔존 차단)
"""
import os
import re

LOCALE = os.getenv("LOCALE", "ko").lower()

# 기본 0. 뉴스 놓치는 게 더 나쁨 (RULES: Hybrid Deduplication 원칙)
STRICT = os.getenv("LANG_STRICT", "0") == "1"

_KANA = "぀-ヿㇰ-ㇿ"
_HAN = "㐀-䶿一-鿿豈-﫿"
_HANGUL = "가-힣㄰-㆏"
FOREIGN = re.compile(f"[{_KANA}{_HAN}]" if LOCALE == "ko"
                     else f"[{_KANA}{_HAN}{_HANGUL}]")

# origin_text 는 원문 인용 자리라 제외 (RULES: 포맷 & 출처)
FIELDS = ("headline", "lede", "comment", "context", "update_note", "summary")
LIST_FIELDS = ("bullets", "hashtags")

# 발행 이력에서 자주 걸린 것들. API 호출 아끼려고
GLOSSARY: dict[str, str] = {
    # ja
    "アバランチ": "아발란체", "ビットコイン": "비트코인", "イーサリアム": "이더리움",
    "ステーブルコイン": "스테이블코인", "ブロックチェーン": "블록체인",
    "ストラテジーズ": "스트래티지스", "アセット": "애셋", "マネジメント": "매니지먼트",
    "仮想通貨": "가상자산", "暗号資産": "가상자산", "金融庁": "금융청",
    "取引所": "거래소", "無期限": "무기한", "決済": "결제", "証券": "증권",
    "経済": "경제", "追い風": "순풍", "券面": "권면",
    # zh
    "美联储": "연준", "稳定币": "스테이블코인", "加息": "금리 인상", "降息": "금리 인하",
    "鹰派": "매파", "鸽派": "비둘기파", "被盗": "도난", "储备": "준비금",
    "托管": "수탁", "流动性": "유동성", "资本": "자본", "新币": "신규 코인",
    "计价": "표시", "計価": "표시", "波段": "스윙", "无期限": "무기한",
    "期限": "기한", "法案": "법안", "贷款": "대출", "旅行规则": "트래블룰",
}

_PARENS = re.compile(r"[\(（][^)）]{0,60}[\)）]")
_TAG = re.compile(r"<[^>]+>")
_TRIM = re.compile(r"^[\s\"'“”‘’·,.…()\[\]<>]+|[\s\"'“”‘’·,.…()\[\]<>]+$")


def _values(data: dict) -> list[str]:
    out = [str(data.get(f) or "") for f in FIELDS]
    for f in LIST_FIELDS:
        out += [str(v) for v in (data.get(f) or []) if isinstance(v, str)]
    return out


def leftovers(data: dict) -> list[str]:
    found: list[str] = []
    for value in _values(data):
        text = _PARENS.sub(" ", _TAG.sub(" ", value))
        for token in text.split():
            token = _TRIM.sub("", token)
            if token and FOREIGN.search(token) and token not in found:
                found.append(token)
    return found


def _replace_all(data: dict, mapping: dict[str, str]) -> None:
    # 긴 단어부터. 짧은 거 먼저 치환하면 "無期限" 이 "無기한" 됨
    pairs = sorted(mapping.items(), key=lambda kv: -len(kv[0]))

    def fix(s: str) -> str:
        for src, dst in pairs:
            if src and dst and src in s:
                s = s.replace(src, dst)
        return s

    for f in FIELDS:
        if isinstance(data.get(f), str):
            data[f] = fix(data[f])
    for f in LIST_FIELDS:
        if isinstance(data.get(f), list):
            data[f] = [fix(v) if isinstance(v, str) else v for v in data[f]]


def apply_glossary(data: dict) -> None:
    _replace_all(data, GLOSSARY)


async def ensure(data: dict, translate=None) -> bool:
    """False 면 발행 보류

    translate 가 None 반환(한도 소진)이면 그냥 발행
    """
    if not data:
        return True
    apply_glossary(data)
    stuck = leftovers(data)
    if not stuck:
        return True

    if translate is None:
        from summarizer import translate_terms as translate
    mapping = await translate(stuck)
    if mapping:
        _replace_all(data, mapping)
        stuck = leftovers(data)
        if not stuck:
            return True

    print(f"[언어] 한국어로 안 옮겨진 조각: {' '.join(stuck[:6])}"
          + (" — 발행 보류" if STRICT and mapping is not None else ""))
    return not (STRICT and mapping is not None)
