"""포럼 토픽(탭) 관리

Topics 는 슈퍼그룹 전용. type=channel 에선 안 됨.
thread_id 는 topics.json 에 캐시 (지우면 탭 중복 생성됨)
"""
import json
import os

import httpx

import i18n
from config import settings

API = f"https://api.telegram.org/bot{settings.telegram_bot_token}"

# 키는 모델 분류값. 절대 바꾸지 말 것 (prompts.py, country.py, main.normalize_category 다 깨짐)
# 표시 이름은 바꿔도 되지만 이미 만든 탭은 editForumTopic 으로 따로 바꿔야 함
# 색은 텔레그램 허용 6색만 (6FB9F0 FFD67E CB86DB 8EEE98 FF93B2 FB6F5F)
CATEGORIES = {
    "국내정책": ("🇰🇷한국정책", 0x6FB9F0),
    "US Policy": ("🇺🇸미국정책", 0xFB6F5F),
    "Japan Policy": ("🇯🇵일본정책", 0xFF93B2),
    "Hong Kong Policy": ("🇭🇰홍콩정책", 0xFB6F5F),
    "Singapore Policy": ("🇸🇬싱가폴정책", 0x8EEE98),
    "UAE Policy": ("🇦🇪UAE정책", 0x8EEE98),
    "Vietnam Policy": ("🇻🇳베트남정책", 0xFFD67E),
    "해외정책": ("🌎해외정책", 0xFFD67E),
    # '이슈'에 묻혀서 분리
    "Korea Rates": ("🇰🇷한국매크로", 0x6FB9F0),
    "US Rates": ("🇺🇸미국매크로", 0xFB6F5F),
    "Korea Equities": ("🇰🇷한국증시", 0x6FB9F0),
    "US Equities": ("🇺🇸미국증시", 0xFB6F5F),
    # 물량 많아서 분리
    "China": ("🇨🇳중국정책", 0xFB6F5F),
    # 없으면 갈 곳 없는 해외 매크로가 US Rates 로 몰림
    "Global Macro": ("🌐글로벌매크로", 0xCB86DB),
    "거래소이슈": ("🏦거래소이슈", 0xFFD67E),
    "이슈": ("🚨주요이슈", 0xCB86DB),
}

# 영문판은 표시 이름만 교체 (한국어면 None)
_names = i18n.tab_names()
if _names:
    CATEGORIES = {k: (_names.get(k, n), c) for k, (n, c) in CATEGORIES.items()}


# 뉴스 안 들어가는 탭. CATEGORIES 에 넣으면 모델이 뉴스를 여기로 보냄
EXTRA_TOPICS = {
    "자료검색": ("🔍자료검색", 0x8EEE98),
}


def _load() -> dict:
    if os.path.exists(settings.topics_file):
        with open(settings.topics_file, encoding="utf-8") as f:
            return json.load(f)
    return {}


def _save(data: dict):
    with open(settings.topics_file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


async def ensure_topics(client: httpx.AsyncClient) -> dict:
    cache = _load()
    for cat, (name, color) in {**CATEGORIES, **EXTRA_TOPICS}.items():
        if cat in cache:
            continue
        r = await client.post(
            f"{API}/createForumTopic",
            json={
                "chat_id": settings.telegram_channel_id,
                "name": name,
                "icon_color": color,
            },
            timeout=15,
        )
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"토픽 생성 실패({name}): {data.get('description')}")
        cache[cat] = data["result"]["message_thread_id"]
        print(f"[topics] 생성됨: {name} (thread_id={cache[cat]})")
    _save(cache)
    return cache


def load() -> dict:
    return _load()


def thread_id_for(category: str) -> int | None:
    if not settings.use_topics:
        return None
    return _load().get(category)
