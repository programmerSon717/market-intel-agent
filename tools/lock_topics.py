"""뉴스 탭 닫기 (일반 멤버 글쓰기 차단)

    python tools/lock_topics.py --dry-run
    python tools/lock_topics.py
    python tools/lock_topics.py --unlock      # 되돌리기

권한이 그룹 단위라 토픽 close 로 처리
봇에 can_manage_topics 없으면 닫는 순간 발행 멈춤. 권한 확인 후 진행 (--unlock 은 확인 생략)
"""

import argparse
import asyncio
import os
import sys

import httpx

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import topics  # noqa: E402
from config import settings  # noqa: E402

API = f"https://api.telegram.org/bot{settings.telegram_bot_token}"

# 비어 있음 = 전부 닫음. 자료검색은 1:1 로 옮김 (그룹에서 물으면 검색 내역이 다 보임)
KEEP_OPEN: set[str] = set()

def _guide() -> str:
    name = (settings.assistant_bot_username or "").lstrip("@")
    where = (f'<a href="https://t.me/{name}">@{name}</a>' if name
             else "검색 봇")
    return (
        "🔍 <b>자료검색 쓰는 법</b>\n\n"
        f"검색은 {where} 와의 <b>1:1 대화</b>에서만 됩니다.\n"
        "여기서 주고받으면 누가 무엇을 찾아봤는지 모두에게 보이기 때문입니다.\n\n"
        f"① {where} 대화창을 엽니다 (처음 한 번 '시작')\n"
        "② 그냥 물어보세요 — 예: <code>체인링크 요번에 업뎃된거 뭐임?</code>\n\n"
        "발행된 기사에서 찾아 요약과 원문 링크를 보내 드립니다.\n"
        "<i>주고받은 내용은 본인만 볼 수 있습니다.</i>"
    )

# 이미 원하는 상태. 실패 아님
_ALREADY = ("TOPIC_CLOSED", "TOPIC_NOT_MODIFIED", "already", "TOPIC_ID_INVALID")


async def _call(client: httpx.AsyncClient, method: str, **payload) -> tuple[bool, str]:
    r = await client.post(f"{API}/{method}", json=payload, timeout=20)
    body = r.json()
    if body.get("ok"):
        return True, ""
    return False, str(body.get("description", r.status_code))


async def _check_rights(client: httpx.AsyncClient) -> bool:
    me = (await client.get(f"{API}/getMe", timeout=15)).json()
    bot_id = me.get("result", {}).get("id")
    if not bot_id:
        print("[에러] getMe 실패 — 토큰을 확인하세요.")
        return False

    chat = (await client.get(f"{API}/getChat",
                             params={"chat_id": settings.telegram_channel_id},
                             timeout=15)).json().get("result", {})
    if not chat.get("is_forum"):
        print("[에러] 이 그룹은 주제(Topics)가 꺼져 있습니다.")
        return False

    m = (await client.get(f"{API}/getChatMember",
                          params={"chat_id": settings.telegram_channel_id,
                                  "user_id": bot_id}, timeout=15)
         ).json().get("result", {})
    status = m.get("status")
    manage = m.get("can_manage_topics")
    print(f"대상: {chat.get('title')}")
    print(f"봇: @{me['result'].get('username')}  상태={status}  "
          f"can_manage_topics={manage}")

    if status != "administrator" or not manage:
        print("\n[중단] 봇이 '주제 관리' 권한을 가진 관리자가 아닙니다.\n"
              "       이대로 탭을 닫으면 **봇의 발행도 막힙니다.**\n"
              "       그룹 설정 > 관리자 > 봇 > '주제 관리'를 켜고 다시 실행하세요.")
        return False
    return True


async def run(unlock: bool, dry_run: bool) -> None:
    async with httpx.AsyncClient() as client:
        if not unlock and not await _check_rights(client):
            return

        mapping = topics.load()
        if not mapping:
            print(f"[에러] {settings.topics_file} 가 비어 있습니다. "
                  f"먼저 python setup_topics.py 를 실행하세요.")
            return

        to_close, to_open = [], []
        for name, tid in sorted(mapping.items()):
            if unlock or name in KEEP_OPEN:
                to_open.append((name, tid))
            else:
                to_close.append((name, tid))

        verb = "되돌리기(전부 열기)" if unlock else "뉴스 탭 닫기"
        print(f"\n== {verb} ==")
        print(f"  닫을 탭 {len(to_close)}개 / 열어 둘 탭 {len(to_open)}개"
              f"{'  (dry-run: 바꾸지 않음)' if dry_run else ''}\n")

        for name, tid in to_close:
            print(f"  🔒 닫기  {name} (thread {tid})")
            if dry_run:
                continue
            ok, why = await _call(client, "closeForumTopic",
                                  chat_id=settings.telegram_channel_id,
                                  message_thread_id=tid)
            if not ok and not any(a in why for a in _ALREADY):
                print(f"      실패: {why}")

        for name, tid in to_open:
            print(f"  🔓 열기  {name} (thread {tid})")
            if dry_run:
                continue
            ok, why = await _call(client, "reopenForumTopic",
                                  chat_id=settings.telegram_channel_id,
                                  message_thread_id=tid)
            if not ok and not any(a in why for a in _ALREADY):
                print(f"      실패: {why}")

        # General 은 topics.json 에 없음. 전용 메서드 필요
        method = "reopenGeneralForumTopic" if unlock else "closeGeneralForumTopic"
        print(f"  {'🔓 열기' if unlock else '🔒 닫기'}  General (기본 탭)")
        if not dry_run:
            ok, why = await _call(client, method,
                                  chat_id=settings.telegram_channel_id)
            if not ok and not any(a in why for a in _ALREADY):
                print(f"      실패: {why}")

        guide_tid = mapping.get("자료검색")
        if guide_tid and not unlock and not dry_run:
            r = await client.post(f"{API}/sendMessage", json={
                "chat_id": settings.telegram_channel_id,
                "message_thread_id": guide_tid, "text": _guide(),
                "parse_mode": "HTML",
                "link_preview_options": {"is_disabled": True}}, timeout=20)
            body = r.json()
            if body.get("ok"):
                mid = body["result"]["message_id"]
                await _call(client, "pinChatMessage",
                            chat_id=settings.telegram_channel_id,
                            message_id=mid, disable_notification=True)
                print("  📌 자료검색 탭에 사용법 안내문 고정")
            else:
                print(f"  안내문 실패: {body.get('description')}")

        if dry_run:
            print("\ndry-run 이었습니다. --dry-run 을 빼면 실제로 적용합니다.")
        elif unlock:
            print("\n완료. 모든 탭을 다시 열었습니다.")
        else:
            print(f"\n완료. 일반 멤버는 어느 탭에도 글을 쓸 수 없습니다"
                  f"{' (열어 둔 탭: ' + ', '.join(sorted(KEEP_OPEN)) + ')' if KEEP_OPEN else ''}.\n"
                  f"검색은 봇과의 1:1 대화로만 합니다 — 서로의 검색 내역이 보이지 않습니다.\n"
                  f"봇은 닫힌 탭에도 계속 발행합니다(관리자 + 주제 관리 권한).\n"
                  f"되돌리려면: python tools/lock_topics.py --unlock")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--unlock", action="store_true", help="전부 다시 열기")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    asyncio.run(run(args.unlock, args.dry_run))


if __name__ == "__main__":
    main()
