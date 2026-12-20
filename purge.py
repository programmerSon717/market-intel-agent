"""크립토 무관 글(반도체, 정치 등) 정리. 헤드라인 + 요약문으로 판정.

    python main.py --purge [--only 이슈] [--dry-run]
"""
import asyncio

import publisher
from prompts import PURGE_SYSTEM_PROMPT, build_purge_prompt
from summarizer import generate_json

BATCH = 25


async def judge(rows: list) -> dict[int, bool]:
    """판정 실패한 건은 True(보존)."""
    out: dict[int, bool] = {}
    for base in range(0, len(rows), BATCH):
        chunk = rows[base:base + BATCH]
        data = await generate_json(PURGE_SYSTEM_PROMPT, build_purge_prompt(chunk),
                                   max_tokens=3000)
        if not data:
            print(f"  [경고] {base}~{base + len(chunk) - 1}번 판정 실패 — 보존합니다")
            continue
        for r in data.get("results", []):
            try:
                idx = base + int(r["i"])
            except (KeyError, ValueError, TypeError):
                continue
            if idx < len(rows):
                out[idx] = bool(r.get("crypto", True))
        print(f"  판정 {len(out)}/{len(rows)}건")
    return out


async def run(client, store, only: str | None = None, dry_run: bool = False) -> None:
    rows = store.all_published()
    if only:
        rows = [r for r in rows if r["category"] == only]
    if not rows:
        print("[purge] 검토할 글이 없습니다")
        return

    print(f"[purge] 발행 이력 {len(rows)}건 검토")
    verdicts = await judge(rows)

    drop = [r for i, r in enumerate(rows) if verdicts.get(i, True) is False]
    if not drop:
        print("[purge] 무관한 글이 없습니다")
        return

    print(f"\n[purge] 무관 판정 {len(drop)}건"
          f"{' (dry-run — 지우지 않음)' if dry_run else ''}")
    for r in drop:
        print(f"   [{r['category']}] {r['headline'][:55]}")

    if dry_run:
        return

    gone = 0
    for r in drop:
        ok = False
        # mirror_ids 빠뜨리면 다른 탭에 남음
        for mid in [r["message_id"], *r.get("extra_ids", []), *r.get("mirror_ids", [])]:
            if await publisher.delete(client, mid):
                ok = True
            await asyncio.sleep(0.3)
        if ok:
            # seen 까지 지우면 다음 수집 때 또 올라옴
            store.drop_published(r["key"])
            gone += 1

    print(f"\n[purge] {gone}건 삭제 완료")
