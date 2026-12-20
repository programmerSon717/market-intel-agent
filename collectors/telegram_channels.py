"""외부 텔레그램 채널 수집 (Telethon, 개인 계정)

봇 API 로는 남의 채널 못 읽음. 로그인은 tg_login.py 로 1회
개인 계정 자동화라 읽기 전용, 저빈도로만. 과하면 계정 제한 걸림
"""
import os

from models import NewsItem

_client = None


async def _get_client():
    # start() 쓰지 말 것. 미인증이면 stdin 대기로 CI 멈춤
    global _client
    from config import settings

    if not (settings.tg_api_id and settings.tg_api_hash):
        return None
    if not os.path.exists("tg_session.session"):
        return None

    if _client is None:
        from telethon import TelegramClient

        c = TelegramClient("tg_session", int(settings.tg_api_id), settings.tg_api_hash)
        await c.connect()
        if not await c.is_user_authorized():
            print("[telegram] 세션 미인증 — python tg_login.py 로 로그인하세요. 이번엔 건너뜁니다.")
            await c.disconnect()
            return None
        _client = c
    return _client


async def _to_item(client, entity, ch, msg, with_image: bool) -> NewsItem | None:
    # 대부분 트위터 캡처라 본문이 이미지 안에 있음. 사진 있으면 캡션 짧아도 살림
    text = (msg.message or "").strip()
    has_photo = msg.photo is not None

    if not has_photo and len(text) < 40:
        return None

    uname = getattr(entity, "username", None) or str(entity.id)
    title = (text.split("\n")[0][:120] if text else f"[트위터 캡처] {uname}:{msg.id}")

    image = None
    if has_photo and with_image:
        try:
            image = await client.download_media(msg, file=bytes)
        except Exception as e:
            print(f"[telegram:{ch}] 이미지 다운로드 실패(msg {msg.id}): {e}")

    return NewsItem(
        source=f"TG:{ch}",
        unique_id=f"{uname}:{msg.id}",
        title=title,
        url=f"https://t.me/{uname}/{msg.id}",
        body=text[:2000],
        region_hint="",
        published_at=msg.date.timestamp() if msg.date else None,
        image=image,
        image_mime="image/jpeg",
    )


async def fetch(limit_per_channel: int = 10, with_image: bool = True) -> list[NewsItem]:
    from config import settings

    channels = settings.tg_source_channels
    if not channels:
        return []

    try:
        client = await _get_client()
        if client is None:
            return []
    except Exception as e:
        print(f"[telegram] 로그인 실패: {e}")
        return []

    items: list[NewsItem] = []
    for ch in channels:
        try:
            entity = await client.get_entity(ch)
            async for msg in client.iter_messages(entity, limit=limit_per_channel):
                item = await _to_item(client, entity, ch, msg, with_image)
                if item:
                    items.append(item)
        except Exception as e:
            print(f"[telegram:{ch}] 수집 실패: {e}")
    return items


async def fetch_since(since_epoch: float, with_image: bool = True) -> list[NewsItem]:
    """백필용"""
    from config import settings

    channels = settings.tg_source_channels
    if not channels:
        return []

    try:
        client = await _get_client()
        if client is None:
            print("[telegram] 세션 미인증 — python tg_login.py 로 먼저 로그인하세요.")
            return []
    except Exception as e:
        print(f"[telegram] 로그인 실패: {e}")
        return []

    items: list[NewsItem] = []
    for ch in channels:
        try:
            entity = await client.get_entity(ch)
            scanned = 0
            async for msg in client.iter_messages(entity, limit=None):
                if msg.date and msg.date.timestamp() < since_epoch:
                    break
                scanned += 1
                item = await _to_item(client, entity, ch, msg, with_image)
                if item:
                    items.append(item)
            print(f"[telegram:{ch}] {scanned}건 스캔 → {len(items)}건 수집")
        except Exception as e:
            print(f"[telegram:{ch}] 수집 실패: {e}")
    return items
