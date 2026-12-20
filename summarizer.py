"""Gemini 무료 티어 요약. summarize(item) 인터페이스는 예전 버전이랑 동일

SDK 가 sync 라 to_thread 로 감쌈. 503 잦아서 재시도 + 모델 폴백
"""
import asyncio
import json
import os
import re
import time

from google import genai
from google.genai import types

from config import settings
from models import NewsItem
from prompts import (
    BRIEFING_SYSTEM_PROMPT,
    INSIGHT_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    TERM_FIX_SYSTEM_PROMPT,
    build_insight_prompt,
    build_term_fix_prompt,
    build_user_prompt,
)

# ms 단위. 빼면 무한 대기 (백필 7시간 멈춤)
client = genai.Client(
    api_key=settings.gemini_api_key,
    http_options=types.HttpOptions(timeout=90_000),
)

# 키 없으면 client 공용 (한도 같이 깎임)
search_client = genai.Client(
    api_key=settings.gemini_search_api_key,
    http_options=types.HttpOptions(timeout=90_000),
) if settings.gemini_search_api_key else client

# SDK 타임아웃 안 먹을 때 대비
CALL_TIMEOUT = 120

# 분당 한도는 모델별(15). 스로틀 전역으로 두면 모델 수 상관없이 12건/분에 묶임
RATE_LIMIT_RPM = 12          # 15 에서 여유
_MIN_GAP = 60.0 / RATE_LIMIT_RPM
_gate = asyncio.Lock()
_last_call: dict[str, float] = {}


async def _throttle(model: str, kind: str = "기타"):
    # 호출 직전 유일한 통로라 집계도 여기서
    _count(model, kind)
    async with _gate:
        now = asyncio.get_running_loop().time()
        wait = _MIN_GAP - (now - _last_call.get(model, 0.0))
        if wait > 0:
            await asyncio.sleep(wait)
        _last_call[model] = asyncio.get_running_loop().time()


_rr = 0


# 2026-10-01 429 quotaValue 기준. 없는 모델은 500 취급
# flash-lite-latest 는 3.5-flash-lite 별칭이라 한도 통 공유
MODEL_DAILY_LIMIT = {
    "gemini-3.1-flash-lite": 500,
    "gemini-3.5-flash-lite": 500,
    "gemini-flash-lite-latest": 500,
    "gemini-3.6-flash": 20,
    "gemini-3.7-flash": 20,
    "gemini-3.5-flash": 20,
    "gemini-3-flash-preview": 20,
}
# 이하면 예비용
SMALL_LIMIT = 100


def _rotate(models: list[str]) -> list[str]:
    # 한도 큰 모델 먼저. 균등하게 돌리면 20회짜리가 초반에 다 털림 (2026-10-01)
    # 같은 등급끼리는 라운드로빈 (분당 한도가 모델별)
    global _rr
    if len(models) < 2:
        return models
    big = [m for m in models if MODEL_DAILY_LIMIT.get(m, 500) > SMALL_LIMIT]
    small = [m for m in models if m not in big]
    if len(big) >= 2:
        _rr = (_rr + 1) % len(big)
        big = big[_rr:] + big[:_rr]
    elif len(small) >= 2:
        _rr = (_rr + 1) % len(small)
        small = small[_rr:] + small[:_rr]
    return big + small


# 모델 -> 재시도 가능 시각. set 으로 되돌리지 말 것 (새벽 한 번 걸리고 3시간 발행 0)
COOLDOWN_SEC = int(os.getenv("MODEL_COOLDOWN_SEC", "900"))
_exhausted: dict[str, float] = {}


# 요약 외에 어디서 하루 240회+ 더 새는지 보려고. main 이 폴링 끝에 DB로 옮김
_calls: dict[str, int] = {}


def _count(model: str, kind: str) -> None:
    key = f"{model}|{kind}"
    _calls[key] = _calls.get(key, 0) + 1


def drain_calls() -> dict[str, int]:
    global _calls
    out, _calls = _calls, {}
    return out


def _rest(model: str, seconds: float | None = None):
    _exhausted[model] = time.monotonic() + (seconds or COOLDOWN_SEC)


def _is_quota_exhausted(msg: str) -> bool:
    # 일일 한도만 True. 분당 메시지에도 Per 가 들어가서 PerDay 로 봐야 함
    if "RESOURCE_EXHAUSTED" not in msg:
        return False
    return "PerDay" in msg and "PerMinute" not in msg


# 별칭 -> 실제 모델. 따로 두면 스로틀이 갈려서 429 더 남
MODEL_ALIAS = {
    "gemini-flash-lite-latest": "gemini-3.5-flash-lite",
}


def _candidates() -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for m in [settings.gemini_model, *FALLBACK_MODELS]:
        bucket = MODEL_ALIAS.get(m, m)
        if bucket in seen:
            continue
        seen.add(bucket)
        out.append(bucket)
    return out


def _usable(models: list[str]) -> list[str]:
    # 빈 리스트면 호출부가 포기. 전부 소진인데 그냥 돌리면 job 타임아웃 남
    now = time.monotonic()
    return [m for m in models if _exhausted.get(m, 0) <= now]


def all_exhausted() -> bool:
    # True 면 남은 건 실패 말고 미처리로 두고 다음 실행에 넘김
    return not _usable(_candidates())


# PerDay 용. retryDelay 쓰면 안 됨, 리셋(KST 16시) 전엔 안 풀려서 헛돎
DAILY_COOLDOWN_SEC = int(os.getenv("MODEL_DAILY_COOLDOWN_SEC", "3600"))


def _retry_after(msg: str) -> float:
    m = re.search(r"retry in ([0-9.]+)s", msg) or re.search(r"'retryDelay': '(\d+)s'", msg)
    if m:
        try:
            return min(float(m.group(1)) + 2, 90)
        except ValueError:
            pass
    return 20.0

# 품질 순. 한도가 모델별이라 늘리면 하루 처리량도 늘어남
# 넣지 말 것: 3.1-flash-lite-preview(주 모델이랑 한도 공유), gemma-4-*(빈 응답), 2.5-*(퇴역)
FALLBACK_MODELS = ["gemini-3.1-flash-lite", "gemini-3.6-flash",
                   "gemini-flash-lite-latest", "gemini-3.5-flash-lite",
                   "gemini-3.7-flash", "gemini-3.5-flash", "gemini-3-flash-preview"]

_config = types.GenerateContentConfig(
    system_instruction=SYSTEM_PROMPT,
    response_mime_type="application/json",
    temperature=0.7,
    max_output_tokens=1500,
)

# 트위터 캡처용. temperature 낮춤 (사실 왜곡)
_insight_config = types.GenerateContentConfig(
    system_instruction=INSIGHT_SYSTEM_PROMPT,
    response_mime_type="application/json",
    temperature=0.4,
    max_output_tokens=3000,
)


def _retryable(err: Exception, msg: str) -> bool:
    # 타임아웃도 재시도. 빼면 한 번 느려져도 바로 다음 모델로 넘어감
    if isinstance(err, (TimeoutError, asyncio.TimeoutError)):
        return True
    return ("503" in msg or "429" in msg or "UNAVAILABLE" in msg
            or "RESOURCE_EXHAUSTED" in msg)


def _extract_json(text: str) -> dict:
    # 모델이 JSON 앞뒤에 설명 붙이는 경우 있음
    text = text.replace("```json", "").replace("```", "").strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.DOTALL)
        if not m:
            raise
        return json.loads(m.group(0))


def _generate_sync(model: str, user_prompt: str) -> str:
    resp = client.models.generate_content(
        model=model, contents=user_prompt, config=_config
    )
    return resp.text or ""


def _generate_vision_sync(model: str, user_prompt: str, image: bytes | None,
                          mime: str) -> str:
    contents = [user_prompt] if image is None else [
        types.Part.from_bytes(data=image, mime_type=mime),
        user_prompt,
    ]
    resp = client.models.generate_content(
        model=model, contents=contents, config=_insight_config
    )
    return resp.text or ""


async def generate_json(system_prompt: str, user_prompt: str,
                        max_tokens: int = 2000, *,
                        use_search_key: bool = False) -> dict | None:
    """다이제스트 등 범용. use_search_key 는 검색 봇용"""
    api = search_client if use_search_key else client
    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        response_mime_type="application/json",
        temperature=0.4,
        max_output_tokens=max_tokens,
    )

    def _call(model: str) -> str:
        resp = api.models.generate_content(
            model=model, contents=user_prompt, config=config
        )
        return resp.text or ""

    models = _rotate(_usable(_candidates()))
    if not models:
        return None
    last_err = None
    for model in models:
        for attempt in range(3):
            try:
                await _throttle(model, "json")
                return _extract_json(
                    await asyncio.wait_for(asyncio.to_thread(_call, model), CALL_TIMEOUT)
                )
            except Exception as e:
                last_err = e
                msg = str(e)
                if _is_quota_exhausted(msg):
                    if _exhausted.get(model, 0) <= time.monotonic():
                        wait = DAILY_COOLDOWN_SEC
                        _rest(model, wait)
                        left = [m for m in _usable(_candidates()) if m != model]
                        print(f"[모델] {model}(하루 {MODEL_DAILY_LIMIT.get(model,'?')}회) "
                              f"소진 — {wait/60:.0f}분 쉰다. "
                              + (f"남은 모델 {len(left)}개" if left
                                 else "**모든 모델 소진** — 다음 리셋은 KST 16시"))
                    break
                if _retryable(e, msg):
                    delay = _retry_after(msg) if "429" in msg or "RESOURCE_EXHAUSTED" in msg \
                        else 2 * (attempt + 1)
                    await asyncio.sleep(delay)
                    continue
                break

    print(f"[generate_json] 실패: {last_err}")
    return None


async def translate_terms(tokens: list[str]) -> dict[str, str] | None:
    # None = 호출 실패(한도 등), {} = 고칠 거 없음. lang.ensure 가 둘을 구분함
    if not tokens:
        return {}
    data = await generate_json(TERM_FIX_SYSTEM_PROMPT,
                               build_term_fix_prompt(tokens[:40]), max_tokens=800)
    if not data:
        return None
    terms = data.get("terms")
    if not isinstance(terms, dict):
        return None
    return {str(k): str(v) for k, v in terms.items() if k and v}


async def summarize_insight(item: NewsItem, posted_at: str) -> dict | None:
    # 이미지 없어도 summarize() 로 보내지 말 것. 퍼온 채널이 출처로 찍힘
    user_prompt = build_insight_prompt(item.body, item.url, posted_at,
                                       has_image=bool(item.image))
    models = _rotate(_usable(_candidates()))
    if not models:
        return None
    last_err = None

    for model in models:
        for attempt in range(3):
            try:
                await _throttle(model, "insight")
                text = await asyncio.wait_for(
                    asyncio.to_thread(_generate_vision_sync, model, user_prompt,
                                      item.image, item.image_mime),
                    CALL_TIMEOUT,
                )
                data = _extract_json(text)
                if not data.get("relevant"):
                    return None
                data["_insight"] = True
                return data
            except Exception as e:
                last_err = e
                msg = str(e)
                if _is_quota_exhausted(msg):
                    if _exhausted.get(model, 0) <= time.monotonic():
                        wait = DAILY_COOLDOWN_SEC
                        _rest(model, wait)
                        left = [m for m in _usable(_candidates()) if m != model]
                        print(f"[모델] {model}(하루 {MODEL_DAILY_LIMIT.get(model,'?')}회) "
                              f"소진 — {wait/60:.0f}분 쉰다. "
                              + (f"남은 모델 {len(left)}개" if left
                                 else "**모든 모델 소진** — 다음 리셋은 KST 16시"))
                    break
                if _retryable(e, msg):
                    delay = _retry_after(msg) if "429" in msg or "RESOURCE_EXHAUSTED" in msg \
                        else 2 * (attempt + 1)
                    await asyncio.sleep(delay)
                    continue
                break

    print(f"[insight] 실패 ({item.url}): {last_err}")
    return None


# bullet 10~16개라 토큰 넉넉히
_briefing_config = types.GenerateContentConfig(
    system_instruction=BRIEFING_SYSTEM_PROMPT,
    response_mime_type="application/json",
    temperature=0.3,
    max_output_tokens=4000,
)


def _generate_briefing_sync(model: str, user_prompt: str) -> str:
    resp = client.models.generate_content(
        model=model, contents=user_prompt, config=_briefing_config
    )
    return resp.text or ""


async def summarize_briefing(item: NewsItem) -> dict | None:
    """FOMC/연준 연설용. summarize() 랑 프롬프트, 출력 길이만 다름"""
    user_prompt = build_user_prompt(
        item.source, item.title, item.url, item.body, item.region_hint
    )
    models = _rotate(_usable(_candidates()))
    if not models:
        return None
    last_err = None
    for model in models:
        for attempt in range(3):
            try:
                await _throttle(model, "briefing")
                text = await asyncio.wait_for(
                    asyncio.to_thread(_generate_briefing_sync, model, user_prompt),
                    CALL_TIMEOUT,
                )
                data = _extract_json(text)
                if not data.get("relevant"):
                    return None
                return data
            except Exception as e:
                last_err = e
                msg = str(e)
                if _is_quota_exhausted(msg):
                    if _exhausted.get(model, 0) <= time.monotonic():
                        wait = DAILY_COOLDOWN_SEC
                        _rest(model, wait)
                        left = [m for m in _usable(_candidates()) if m != model]
                        print(f"[모델] {model}(하루 {MODEL_DAILY_LIMIT.get(model,'?')}회) "
                              f"소진 — {wait/60:.0f}분 쉰다. "
                              + (f"남은 모델 {len(left)}개" if left
                                 else "**모든 모델 소진** — 다음 리셋은 KST 16시"))
                    break
                if _retryable(e, msg):
                    delay = _retry_after(msg) if "429" in msg or "RESOURCE_EXHAUSTED" in msg \
                        else 2 * (attempt + 1)
                    await asyncio.sleep(delay)
                    continue
                break
    print(f"[briefing] 실패 ({item.title[:40]}): {last_err}")
    return None


async def summarize(item: NewsItem, recent: list | None = None) -> dict | None:
    """실패/무관 기사면 None. recent 넘기면 중복 판정까지 같이 함"""
    user_prompt = build_user_prompt(
        item.source, item.title, item.url, item.body, item.region_hint, recent
    )
    models = _rotate(_usable(_candidates()))
    if not models:
        return None
    last_err = None

    for model in models:
        for attempt in range(3):
            try:
                await _throttle(model, "summary")
                text = await asyncio.wait_for(
                    asyncio.to_thread(_generate_sync, model, user_prompt), CALL_TIMEOUT
                )
                data = _extract_json(text)
                if not data.get("relevant"):
                    return None
                return data
            except Exception as e:
                last_err = e
                msg = str(e)
                if _is_quota_exhausted(msg):
                    if _exhausted.get(model, 0) <= time.monotonic():
                        wait = DAILY_COOLDOWN_SEC
                        _rest(model, wait)
                        left = [m for m in _usable(_candidates()) if m != model]
                        print(f"[모델] {model}(하루 {MODEL_DAILY_LIMIT.get(model,'?')}회) "
                              f"소진 — {wait/60:.0f}분 쉰다. "
                              + (f"남은 모델 {len(left)}개" if left
                                 else "**모든 모델 소진** — 다음 리셋은 KST 16시"))
                    break
                if _retryable(e, msg):
                    delay = _retry_after(msg) if "429" in msg or "RESOURCE_EXHAUSTED" in msg \
                        else 2 * (attempt + 1)
                    await asyncio.sleep(delay)
                    continue
                break  # 파싱 실패 등

    print(f"[summarizer] 실패 ({item.title[:40]}): {last_err}")
    return None
