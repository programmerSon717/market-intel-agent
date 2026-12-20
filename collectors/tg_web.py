"""t.me/s/<채널> 웹 미리보기 수집. 로그인 없이 Actions 에서도 됨

페이지당 20건, ?before=<id> 로 과거 조회
비공개 채널은 안 됨 -> telegram_channels.py
"""
import asyncio
import html
import re

import httpx

from models import NewsItem

BASE = "https://t.me/s/{channel}"
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}

_MSG_SPLIT = re.compile(r'(?=<div class="tgme_widget_message[^"]*"[^>]*data-post=")')
_POST_ID = re.compile(r'data-post="([^"/]+)/(\d+)"')
_DATETIME = re.compile(r'datetime="([^"]+)"')
_PHOTO = re.compile(r"background-image:url\('(https://cdn\d*\.telesco\.pe/file/[^']+)'\)")
_TEXT = re.compile(
    r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', re.DOTALL
)
_TAG = re.compile(r"<[^>]+>")
_HREF = re.compile(r'href="(https?://[^"]+)"')

# 출처로 못 씀
_INTERNAL = ("t.me/", "telegram.me/", "telegram.org/")


def _origin_links(block: str) -> list[str]:
    out = []
    for u in _HREF.findall(block):
        u = html.unescape(u)
        if any(k in u for k in _INTERNAL):
            continue
        if u not in out:
            out.append(u)
    return out


def _clean_text(raw: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", raw)
    s = _TAG.sub("", s)
    return html.unescape(s).strip()


def parse_page(page_html: str) -> list[dict]:
    out = []
    for block in _MSG_SPLIT.split(page_html):
        m = _POST_ID.search(block)
        if not m:
            continue
        channel, msg_id = m.group(1), int(m.group(2))

        dt = _DATETIME.search(block)
        text_m = _TEXT.search(block)
        photos = _PHOTO.findall(block)

        out.append({
            "channel": channel,
            "id": msg_id,
            "datetime": dt.group(1) if dt else None,
            "text": _clean_text(text_m.group(1)) if text_m else "",
            "photos": photos,
            "links": _origin_links(block),
        })
    return out


async def _download(client: httpx.AsyncClient, url: str) -> bytes | None:
    try:
        r = await client.get(url, headers=UA, timeout=30, follow_redirects=True)
        r.raise_for_status()
        return r.content
    except Exception as e:
        print(f"[tg_web] 이미지 다운로드 실패: {type(e).__name__} {str(e)[:60]}")
        return None


async def fetch_since(client: httpx.AsyncClient, channel: str, since_epoch: float,
                      with_image: bool = True, max_pages: int = 40) -> list[NewsItem]:
    # max_pages: 무한 조회 방지
    channel = channel.lstrip("@")
    collected: dict[int, dict] = {}
    before: int | None = None
    reached = False

    for page in range(max_pages):
        url = BASE.format(channel=channel) + (f"?before={before}" if before else "")
        try:
            r = await client.get(url, headers=UA, timeout=30, follow_redirects=True)
            r.raise_for_status()
        except Exception as e:
            print(f"[tg_web:{channel}] 페이지 요청 실패: {e}")
            break

        msgs = parse_page(r.text)
        if not msgs:
            break

        for m in msgs:
            collected[m["id"]] = m

        oldest = min(m["id"] for m in msgs)
        oldest_dt = min((m["datetime"] or "9999") for m in msgs)
        if oldest_dt != "9999":
            from datetime import datetime
            if datetime.fromisoformat(oldest_dt).timestamp() < since_epoch:
                reached = True
                break
        if before == oldest:
            break
        before = oldest

    if not reached:
        print(f"[tg_web:{channel}] {max_pages}페이지까지 훑음 — 기준일까지 못 갔을 수 있음")

    from datetime import datetime

    items: list[NewsItem] = []
    for m in sorted(collected.values(), key=lambda x: x["id"]):
        if not m["datetime"]:
            continue
        ts = datetime.fromisoformat(m["datetime"]).timestamp()
        if ts < since_epoch:
            continue

        text = m["text"]
        if not m["photos"] and len(text) < 40:
            continue

        photo_url = m["photos"][0] if m["photos"] else ""
        image = None
        if photo_url and with_image:
            image = await _download(client, photo_url)
            await asyncio.sleep(0.3)

        items.append(
            NewsItem(
                source=f"TG:@{m['channel']}",
                unique_id=f"{m['channel']}:{m['id']}",
                title=(text.split("\n")[0][:120] if text
                       else f"[트위터 캡처] {m['channel']}:{m['id']}"),
                url=f"https://t.me/{m['channel']}/{m['id']}",
                body=text[:2000],
                region_hint="",
                published_at=ts,
                image=image,
                image_mime="image/jpeg",
                image_url=photo_url,
                origin_url=m["links"][0] if m["links"] else "",
            )
        )

    print(f"[tg_web:{channel}] {len(collected)}건 훑음 → 기준일 이후 {len(items)}건 수집")
    return items
