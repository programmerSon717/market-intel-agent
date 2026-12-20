"""자료검색. 봇에게 1:1로 질문하면 발행 이력에서 찾아서 답함.

    python main.py --answer                # 기본 240초 동안 질문을 받는다
    python main.py --answer --seconds 60
    python main.py --ask "체인링크 요번에 업뎃된거 뭐임?"   # 콘솔에서 시험

검색(BM25)은 코드, 모델은 후보 고르기 + 짧은 답만. 질문당 1회, DAILY_BUDGET 넘으면 검색 결과만
토픽은 공개라 답은 1:1 로만, 그룹 멤버만 (getChatMember)
webhook 걸려 있으면 getUpdates 409 남
"""

import asyncio
import os
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

import publisher
import search
import summarizer
from config import settings
from prompts import ANSWER_SYSTEM_PROMPT, build_answer_prompt

TOPIC_NAME = "자료검색"


def _bot_token() -> str:
    return settings.assistant_bot_token or settings.telegram_bot_token


def _api(method: str, token: str | None = None) -> str:
    return f"https://api.telegram.org/bot{token or _bot_token()}/{method}"


def _bot_id(token: str) -> str:
    return (token or "").split(":", 1)[0] or "0"

# 늘려도 정확도 그대로, 토큰만 늘어남
CANDIDATES = int(os.getenv("ANSWER_CANDIDATES", "6"))
MAX_LINKS = int(os.getenv("ANSWER_MAX_LINKS", "3"))
DAILY_BUDGET = int(os.getenv("ANSWER_DAILY_BUDGET", "60"))
POLL_TIMEOUT = int(os.getenv("ANSWER_POLL_TIMEOUT", "25"))

_CMD = re.compile(r"^/(찾아|검색|ask|find)(@\S+)?\s*")


KST = timezone(timedelta(hours=9))


def _today() -> str:
    # 발행 한도랑 같은 KST 기준
    return datetime.now(tz=KST).strftime("%Y-%m-%d")


def _budget_left(store) -> int:
    day, _, used = store.kv_get("answer_budget", "::0").partition(":")
    used = used.lstrip(":")
    if day != _today():
        return DAILY_BUDGET
    try:
        return max(0, DAILY_BUDGET - int(used or 0))
    except ValueError:
        return DAILY_BUDGET


def _budget_spend(store) -> None:
    left = _budget_left(store)
    used = DAILY_BUDGET - left + 1
    store.kv_set("answer_budget", f"{_today()}::{used}")


async def compose(store, question: str, now: float | None = None) -> str:
    idx = search.index(store)
    hits = idx.search(question, limit=CANDIDATES, now=now)
    if not hits:
        return ("🔍 발행 이력에서 관련 기사를 못 찾았습니다.\n"
                "고유명사(프로젝트·기관 이름)를 넣어 다시 물어보시면 더 잘 찾습니다.")

    answer = ""
    picked = list(range(min(MAX_LINKS, len(hits))))
    # 없다면서 기사 세 건 붙이면 그게 답인 줄 앎
    nothing_fits = False

    may_call = _budget_left(store) > 0 and not summarizer.all_exhausted()
    if may_call:
        data = await summarizer.generate_json(
            ANSWER_SYSTEM_PROMPT, build_answer_prompt(question, hits),
            max_tokens=900, use_search_key=True,
        )
        _budget_spend(store)
        if data:
            answer = (data.get("answer") or "").strip()
            raw = data.get("picks") or []
            # 범위 밖 번호 가끔 옴
            idxs = [int(i) for i in raw
                    if isinstance(i, (int, str)) and str(i).isdigit()
                    and 0 <= int(i) < len(hits)]
            if idxs:
                picked = list(dict.fromkeys(idxs))[:MAX_LINKS]
            elif answer:
                # 답은 있는데 picks 비었음 = 맞는 기사 없음
                nothing_fits = True
                picked = picked[:2]

    return render(question, hits, picked, answer, nothing_fits)


def render(question: str, hits: list[dict], picked: list[int], answer: str,
           nothing_fits: bool = False) -> str:
    import html as _h
    e = _h.escape

    parts = [f"🔍 <b>{e(question[:120])}</b>", ""]
    if answer:
        parts += [e(answer), ""]
    else:
        parts += ["<i>검색 결과만 보여드립니다 (요약 한도 소진)</i>", ""]

    parts.append("🤔 <b>혹시 이건가요</b>" if nothing_fits
                 else "📎 <b>관련 발행글</b>")
    for n in picked:
        h = hits[n]
        when = time.strftime("%m-%d %H:%M", time.localtime(h["published_at"]))
        link = search.channel_link(settings.telegram_channel_id,
                                   h["message_id"], h["thread_id"])
        title = e(h["headline"])
        head = f'<a href="{link}">{title}</a>' if link else title
        tail = f" <i>(같은 사건 {h['dupes'] + 1}건)</i>" if h["dupes"] else ""
        parts.append(f"• {head}\n   <i>{when} · {e(h['category'])}</i>{tail}")
    return "\n".join(parts)


def thread_id() -> int | None:
    import topics
    return topics.load().get(TOPIC_NAME)


# {user_id: (확인시각, 멤버여부)}
_member_cache: dict[int, tuple[float, bool]] = {}
MEMBER_TTL = 3600.0

OK_STATUS = {"creator", "administrator", "member", "restricted"}


async def _is_member(client: httpx.AsyncClient, user_id: int) -> bool:
    hit = _member_cache.get(user_id)
    if hit and time.time() - hit[0] < MEMBER_TTL:
        return hit[1]
    # 검색 봇은 그룹에 없을 수 있음. 발행 봇 토큰으로 조회
    url = _api("getChatMember", settings.telegram_bot_token)
    try:
        r = await client.get(url, params={"chat_id": settings.telegram_channel_id,
                                          "user_id": user_id}, timeout=20)
        ok = (r.json().get("result") or {}).get("status") in OK_STATUS
    except (httpx.HTTPError, ValueError) as exc:
        print(f"[자료검색] 멤버 확인 실패({user_id}): {exc}")
        return False
    _member_cache[user_id] = (time.time(), ok)
    return ok


def guide_line() -> str:
    name = settings.assistant_bot_username.lstrip("@")
    return (f"👉 @{name} 대화창을 열고 물어보세요 (처음 한 번 '시작')"
            if name else "저와의 대화창을 열고 같은 질문을 보내 주세요.")


async def _send(client: httpx.AsyncClient, chat_id, text: str,
                thread_id: int | None = None, reply_to: int | None = None,
                token: str | None = None):
    # publisher.send_raw 는 뉴스 그룹 전용이라 따로 둠
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
               "link_preview_options": {"is_disabled": True}}
    if thread_id:
        payload["message_thread_id"] = thread_id
    if reply_to:
        payload["reply_parameters"] = {"message_id": reply_to}
    url = _api("sendMessage", token)
    try:
        r = await client.post(url, json=payload, timeout=30)
        if r.status_code != 200:
            print(f"[자료검색] 전송 실패 {r.status_code}: {r.text[:140]}")
    except httpx.HTTPError as exc:
        print(f"[자료검색] 전송 오류: {exc}")


async def _get_updates(client: httpx.AsyncClient, offset: int) -> list[dict]:
    url = _api("getUpdates")
    try:
        r = await client.post(url, json={
            "offset": offset, "timeout": POLL_TIMEOUT, "limit": 20,
            "allowed_updates": ["message"],
        }, timeout=POLL_TIMEOUT + 15)
    except httpx.HTTPError as exc:
        print(f"[자료검색] getUpdates 통신 실패: {exc}")
        return []
    if r.status_code != 200:
        print(f"[자료검색] getUpdates {r.status_code}: {r.text[:160]}")
        return []
    return r.json().get("result", [])


def _classify(msg: dict, tid: int | None) -> tuple[str, str] | None:
    """("dm" | "group", 질문) 또는 None"""
    chat = msg.get("chat") or {}
    if (msg.get("from") or {}).get("is_bot"):
        return None

    text = (msg.get("text") or msg.get("caption") or "").strip()
    text = _CMD.sub("", text).strip()
    if not text or text.startswith("/"):
        return None
    text = text[:300]

    if chat.get("type") == "private":
        return "dm", text
    if str(chat.get("id")) == str(settings.telegram_channel_id):
        if tid and msg.get("message_thread_id") == tid:
            return "group", text
    return None


async def run(client: httpx.AsyncClient, store, seconds: int = 240,
              dry_run: bool = False) -> None:
    """bot.yml 루프가 스윕 사이사이 호출. 짧게 여러 번이 응답 빠름"""
    tid = thread_id()
    # 봇별 offset. 봇 바꾸면 update_id 체계가 달라서 이전 값 쓰면 질문 통째로 건너뜀
    okey = f"answer_offset:{_bot_id(_bot_token())}"
    offset = int(store.kv_get(okey, "0") or 0)
    deadline = time.monotonic() + seconds
    answered = 0
    nudged = 0

    while time.monotonic() < deadline:
        updates = await _get_updates(client, offset)
        if not updates:
            continue
        for up in updates:
            offset = max(offset, up.get("update_id", 0) + 1)
            msg = up.get("message") or {}
            got = _classify(msg, tid)
            if not got:
                continue
            where, question = got
            user = (msg.get("from") or {}).get("id")

            if where == "group":
                # 여기 답하면 다 보임
                nudged += 1
                if not dry_run:
                    await _send(client, msg["chat"]["id"],
                                "🔒 검색 결과는 <b>1:1 대화</b>로만 보내 드립니다.\n"
                                "여기서 답하면 다른 분들께도 보이기 때문입니다.\n\n"
                                + guide_line(),
                                thread_id=tid, reply_to=msg.get("message_id"),
                                token=settings.telegram_bot_token)
                continue

            if not await _is_member(client, user):
                print(f"[자료검색] 그룹 멤버가 아니라 거절: {user}")
                if not dry_run:
                    await _send(client, msg["chat"]["id"],
                                "이 봇은 뉴스 그룹 멤버만 쓸 수 있습니다.")
                continue

            print(f"[자료검색] 질문(1:1 {user}): {question[:50]}")
            text = await compose(store, question)
            if dry_run:
                print(text)
            else:
                await _send(client, msg["chat"]["id"], text,
                            reply_to=msg.get("message_id"))
            answered += 1
        # 답한 뒤 저장. 누락보다 중복 답변이 나음
        store.kv_set(okey, str(offset))

    if answered or nudged:
        print(f"[자료검색] 1:1 답변 {answered}건 · 그룹 안내 {nudged}건 "
              f"(남은 모델 한도 {_budget_left(store)}회)")


async def ask_once(store, question: str) -> None:
    print(await compose(store, question))


def main() -> None:                      # pragma: no cover
    import sys
    from store import Store
    q = " ".join(sys.argv[1:])
    if not q:
        sys.exit('사용법: python assistant.py "질문"')
    asyncio.run(ask_once(Store(settings.db_path), q))


if __name__ == "__main__":               # pragma: no cover
    main()
