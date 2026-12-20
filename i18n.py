"""발행문 고정 문구.

ko 값 건드리면 발행문 바뀜. tests/ko_snapshot.py 로 대조
영문판은 별도 리포(programmerSon717/crypto-news-bot-en)
"""
import os

LOCALE = os.getenv("LOCALE", "ko").lower()

# 영문판 분리 후 빈 값. 실제 탭 이름은 topics.py
TAB_NAMES: dict[str, dict[str, str]] = {}

STRINGS = {
    "ko": {
        "section_default": "주요내용",
        "update": "업데이트",
        "source_link": "기사 원문",
        "posted": "게시",
        "insight_context": "배경",
        "insight_impact": "영향",
        "insight_watch": "지켜볼 포인트",
        "author_original": "원문",
        "digest_title": "정리",
        "digest_count": "이 시간대 발행 {n}건",
        "overview_title": "브리핑",
        "overview_by_cat": "카테고리별",
        "overview_count": "이 시간대 총 {n}건",
    },
    "en": {
        "section_default": "Key points",
        "update": "Update",
        "source_link": "Read the original",
        "posted": "published",
        "insight_context": "Context",
        "insight_impact": "Impact",
        "insight_watch": "What to watch",
        "author_original": "original post",
        "digest_title": "recap",
        "digest_count": "{n} published this hour",
        "overview_title": "briefing",
        "overview_by_cat": "By tab",
        "overview_count": "{n} in total this hour",
    },
}


def T(key: str) -> str:
    return STRINGS.get(LOCALE, STRINGS["ko"]).get(key) or STRINGS["ko"][key]


def tab_names() -> dict | None:
    """ko 면 None -> topics.py 값 사용"""
    return TAB_NAMES.get(LOCALE)
