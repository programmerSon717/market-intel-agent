"""탭 글을 원 게시일 순으로 재정렬. 텔레그램에 순서 변경 API가 없어서 지우고 다시 올림.

    python main.py --resort [--only 이슈] [--dry-run]

모델 호출 없음. 저장된 본문, photo file_id 재사용.
"""
import asyncio
import html
from datetime import datetime, timedelta, timezone

import httpx

import publisher
import topics

KST = timezone(timedelta(hours=9))

# 텔레그램은 탭 열면 맨 아래로 감. 그래서 과거가 위
NEWEST_ON_TOP = False


def _sort_key(row: dict) -> float:
    return row.get("origin_at") or 0.0


def _caption(row: dict) -> str:
    e = html.escape
    parts = [f"📰 <b>{e(row['headline'])}</b>"]
    if row.get("origin_at"):
        dt = datetime.fromtimestamp(row["origin_at"], KST)
        parts += ["", f"🕒 {dt:%Y-%m-%d %H:%M} KST 게시"]
    return "\n".join(parts)


async def run(client: httpx.AsyncClient, store, only: str | None = None,
              dry_run: bool = False) -> None:
    rows = [r for r in store.all_published() if r["text"]]
    if only:
        rows = [r for r in rows if r["category"] == only]
    if not rows:
        print("[resort] 정렬할 글이 없습니다 (발행 원문이 저장된 글만 대상)")
        return

    by_cat: dict[str, list] = {}
    for r in rows:
        by_cat.setdefault(r["category"] or "이슈", []).append(r)

    for category, group in by_cat.items():
        group.sort(key=_sort_key, reverse=NEWEST_ON_TOP)
        order = "최신 → 과거" if NEWEST_ON_TOP else "과거 → 최신"
        print(f"\n[{category}] {len(group)}건 재정렬 ({order})")

        if dry_run:
            for r in group:
                when = (datetime.fromtimestamp(r["origin_at"], KST).strftime("%m-%d %H:%M")
                        if r.get("origin_at") else "  ?  ")
                print(f"   {when}  {r['headline'][:50]}")
            continue

        thread_id = topics.thread_id_for(category)

        # 전부 지우고 나서 올릴 것. 번갈아 하면 순서 섞임
        for r in group:
            for mid in [r["message_id"], *r.get("extra_ids", [])]:
                await publisher.delete(client, mid)
                await asyncio.sleep(0.3)

        for r in group:
            photo_id = None
            if r.get("photo_file_id"):
                photo_id = await publisher.send_photo_by_id(
                    client, r["photo_file_id"], _caption(r), thread_id
                )
            body_id = await publisher.send_raw(client, r["text"], thread_id,
                                               reply_to=photo_id)
            if not body_id and not photo_id:
                print(f"   [실패] {r['headline'][:40]}")
                continue
            ids = [i for i in (photo_id, body_id) if i]
            store.update_published_ids(r["key"], ids[0], ids[1:])
            await asyncio.sleep(5)

        print(f"[{category}] 완료")
