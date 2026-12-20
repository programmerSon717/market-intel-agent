"""텔레그램 채널 발행. parse_mode=HTML."""
import asyncio
import html
import re

import httpx

import topics
from i18n import T
from config import settings

API = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"


async def _post(client: httpx.AsyncClient, method: str, *, json=None, data=None,
                files=None, tries: int = 5) -> dict | None:
    """429 면 retry_after 만큼 쉬고 재시도. 빼면 재정렬 중 429로 73건 날아감."""
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/{method}"
    for attempt in range(tries):
        r = await client.post(url, json=json, data=data, files=files, timeout=60)
        if r.status_code == 200:
            return r.json().get("result", {})

        body = {}
        try:
            body = r.json()
        except Exception:
            pass

        if r.status_code == 429:
            wait = body.get("parameters", {}).get("retry_after", 5) + 1
            print(f"[publisher] 레이트리밋 — {wait}초 대기 후 재시도")
            await asyncio.sleep(wait)
            continue

        if 500 <= r.status_code < 600 and attempt < tries - 1:
            await asyncio.sleep(2 * (attempt + 1))
            continue

        print(f"[publisher] {method} 실패: {r.status_code} {str(body)[:180]}")
        return None

    print(f"[publisher] {method} 재시도 소진")
    return None


def render(data: dict, url: str) -> str:
    e = html.escape
    bullets = "\n".join(f"• {e(b)}" for b in data.get("bullets", []))
    tags = _build_tags(data)

    def field(key: str, emoji: str) -> str:
        # 모델이 이모지를 앞에 붙여 줄 때 있음
        return (data.get(key) or "").strip().removeprefix(emoji).strip()

    lede = field("lede", "☑️")
    comment = field("comment", "🐧")

    parts = [] if data.get("_headline_in_caption") else [
        f"{data.get('header_emoji', '📰')} <b>{e(data['headline'])}</b>", ""
    ]
    parts += [f"☑️ {e(lede)}"]

    origin_text = (data.get("origin_text") or "").strip()
    if origin_text:
        author, _ = origin_of(data)
        parts += ["", f"🗣 <b>{e(author)} {T('author_original')}</b>",
                  f"<blockquote expandable>{e(origin_text)}</blockquote>"]
        ko = (data.get("origin_text_ko") or "").strip()
        if ko:
            parts += [f"<blockquote expandable>{e(ko)}</blockquote>"]

    parts += [
        "",
        f"📁 <b>{e(data.get('section_title') or T('section_default'))}</b>",
        f"<blockquote>{bullets}</blockquote>",
    ]

    # 트윗 캡처 인사이트 전용
    for emoji, key, label in (
        ("📌", "context", T("insight_context")),
        ("📈", "impact", T("insight_impact")),
        ("🔍", "watch", T("insight_watch")),
    ):
        val = (data.get(key) or "").strip()
        val = val.removeprefix(emoji).strip()
        if val:
            parts += ["", f"{emoji} <b>{label}</b>", e(val)]

    # 안 지우면 펭귄 두 번 찍힘
    comment = comment.removeprefix("🐧").strip()
    parts += ["", f"🐧 {e(comment)}", ""]

    note = (data.get("update_note") or "").strip().removeprefix("🔁").strip()
    if note:
        parts += ["", f"🔁 <b>{T('update')}</b>", e(note), ""]

    # 백필 글만 값 있음
    posted = data.get("_posted_label")
    if posted and not data.get("_headline_in_caption"):
        parts += [f"🕒 {e(posted)} {T('posted')}", ""]

    parts += [_source_line(data, url), "", e(tags)]
    return "\n".join(parts)


# 소스명 꼬리표 떼고 매체명만. ex) "규제:미국(Bloomberg.com)", "CoinPost(일본)", "로이터(크립토)"
_GNEWS = re.compile(r"^규제:[^(]*\((.+)\)$")
_TAIL_PAREN = re.compile(r"\s*\((.+)\)\s*$")
_TAIL_WORD = re.compile(r"\s+(규제|정책|크립토)$")
_DROPPABLE = {"일본", "홍콩", "아시아", "싱가포르", "베트남", "중국", "한국",
              "미국", "영국", "UAE", "규제", "정책", "크립토"}


# 내부 키가 #US_Rates 로 나간 적 있음. 막연한 태그도 같이 막음
_VAGUE_TAGS = {"국내", "해외", "국내외"}


def _tab_tag(category: str) -> str:
    """ex) 'US Rates' -> '#미국매크로'. 모델에 맡기면 탭과 다른 태그 뱉음."""
    import topics as _topics
    entry = _topics.CATEGORIES.get(category)
    name = entry[0] if entry else category
    clean = re.sub(r"[^0-9A-Za-z가-힣]", "", name)
    return f"#{clean}" if clean else ""


def _build_tags(data: dict) -> str:
    import topics as _topics
    banned = set()
    for key, (name, _c) in _topics.CATEGORIES.items():
        if " " in key:
            banned |= {key.replace(" ", "").lower(), key.replace(" ", "_").lower()}
        # 안 막으면 #ExchangeWatch 두 번 붙음
        t = _tab_tag(key)
        if t:
            banned.add(t[1:].lower())

    out: list[str] = []
    first = _tab_tag(data.get("category", ""))
    if first:
        out.append(first)
    for t in data.get("hashtags", []):
        t = (t or "").strip()
        if not t:
            continue
        if not t.startswith("#"):
            t = "#" + t
        body = t[1:].replace(" ", "")
        if body.lower() in banned or body in _VAGUE_TAGS:
            continue
        if t not in out:
            out.append(t)
    return " ".join(out[:4])


def source_label(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    m = _GNEWS.match(s)
    if m:
        s = m.group(1).strip()
    m = _TAIL_PAREN.search(s)
    if m:
        inner = m.group(1).strip()
        head = s[:m.start()].strip()
        # 지역/피드 표시거나 앞부분 반복(도메인)이면 뗌
        norm_head = head.replace(" ", "").lower()
        norm_inner = re.sub(r"\.(com|net|org|kr|jp|co\.kr|news|pro|io|info)$", "",
                            inner.replace(" ", "").lower())
        if inner in _DROPPABLE or norm_inner == norm_head:
            s = head
    return _TAIL_WORD.sub("", s).strip()


def origin_of(data: dict) -> tuple[str, str]:
    """주소 모르면 ''."""
    origin_url = (data.get("origin_url") or "").strip()
    author = (data.get("origin_author") or "").strip()
    platform = (data.get("origin_platform") or "").strip()

    # 트윗 주소는 추측 불가. 계정 페이지까지만
    if not origin_url and author.startswith("@") and platform == "X":
        origin_url = f"https://x.com/{author[1:]}"

    return (author or platform or "원문"), origin_url


def _source_line(data: dict, url: str) -> str:
    """퍼온 글은 원 게시물이 출처. 주소 모르면 이름만 (링크 지어내지 말 것)."""
    e = html.escape
    if not (data.get("_repost") or data.get("_insight")):
        link = f'<a href="{e(url)}">{T("source_link")}</a>'
        media = source_label(data.get("_source_name", ""))
        return f"{link} - {e(media)}" if media else link

    label, origin_url = origin_of(data)
    if origin_url:
        return f'📎 출처: <a href="{e(origin_url)}">{e(label)}</a>'
    return f"📎 출처: {e(label)}"


async def send_raw(client: httpx.AsyncClient, text: str, thread_id: int | None,
                   reply_to: int | None = None) -> int | None:
    """reroute/resort 용."""
    payload = {
        "chat_id": settings.telegram_channel_id,
        "text": text,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }
    if thread_id:
        payload["message_thread_id"] = thread_id
    if reply_to:
        payload["reply_parameters"] = {"message_id": reply_to}
    result = await _post(client, "sendMessage", json=payload)
    return result.get("message_id") if result else None


async def delete(client: httpx.AsyncClient, message_id: int) -> bool:
    result = await _post(client, "deleteMessage",
                         json={"chat_id": settings.telegram_channel_id,
                               "message_id": message_id}, tries=2)
    return result is not None


CAPTION_LIMIT = 1024


def render_caption(data: dict) -> str:
    e = html.escape
    parts = [f"{data.get('header_emoji', '📰')} <b>{e(data['headline'])}</b>"]
    posted = data.get("_posted_label")
    if posted:
        parts += ["", f"🕒 {e(posted)} 게시"]
    return "\n".join(parts)


async def publish(client: httpx.AsyncClient, data: dict, url: str,
                  image_url: str = "", image: bytes | None = None) -> int | None:
    """캡처는 직접 업로드 (링크 미리보기는 텔레그램이 가끔 안 그림).
    캡션 1024자 제한 때문에 사진 + 본문(답글) 두 개로 나눔.
    """
    category = data.get("category")
    thread_id = topics.thread_id_for(category) if category else None
    where = f"[{category}]" if thread_id else ""

    photo_id = None
    if image:
        _last_file_id.clear()
        photo_id = await _send_photo(client, image, render_caption(data), thread_id)
        if photo_id is None:
            print("[publisher] 사진 업로드 실패 — 본문만 발행합니다")
        elif _last_file_id:
            data["_photo_file_id"] = _last_file_id[0]

    data["_headline_in_caption"] = photo_id is not None
    text = render(data, url)
    data["_rendered"] = text

    payload = {
        "chat_id": settings.telegram_channel_id,
        "text": text,
        "parse_mode": "HTML",
        # 사진이랑 겹침
        "link_preview_options": {"is_disabled": True},
    }
    if thread_id:
        payload["message_thread_id"] = thread_id
    if photo_id:
        payload["reply_parameters"] = {"message_id": photo_id}

    result = await _post(client, "sendMessage", json=payload)
    if result is None:
        return photo_id

    body_id = result.get("message_id")
    data["_message_ids"] = [i for i in (photo_id, body_id) if i]

    pic = " +캡처" if photo_id else ""
    print(f"[publisher] 발행 완료{where}{pic}: {data['headline'][:50]}")
    return photo_id or body_id


async def _send_photo(client: httpx.AsyncClient, image: bytes, caption: str,
                      thread_id: int | None) -> int | None:
    data = {
        "chat_id": str(settings.telegram_channel_id),
        "caption": caption[:CAPTION_LIMIT],
        "parse_mode": "HTML",
    }
    if thread_id:
        data["message_thread_id"] = str(thread_id)

    result = await _post(client, "sendPhoto", data=data,
                         files={"photo": ("capture.jpg", image, "image/jpeg")})
    if result is None:
        return None
    sizes = result.get("photo") or []
    if sizes:
        _last_file_id.append(sizes[-1].get("file_id", ""))
    return result.get("message_id")


# 직전 sendPhoto file_id
_last_file_id: list[str] = []


async def send_photo_by_id(client: httpx.AsyncClient, file_id: str, caption: str,
                           thread_id: int | None) -> int | None:
    payload = {
        "chat_id": settings.telegram_channel_id,
        "photo": file_id,
        "caption": caption[:CAPTION_LIMIT],
        "parse_mode": "HTML",
    }
    if thread_id:
        payload["message_thread_id"] = thread_id
    result = await _post(client, "sendPhoto", json=payload)
    return result.get("message_id") if result else None
