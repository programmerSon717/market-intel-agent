"""발행 이력을 eventdup 으로 재생해서 차단 건수 집계 (효과 측정용, 문턱 검증은 eval_dedup)

    python tools/replay_dedup.py --db botstate.sqlite3
    python tools/replay_dedup.py --days 7 --show 30

결과는 하한값. 운영에선 모델 쪽 판정도 추가로 걸림.
IDF 는 전체 이력으로 학습할 것. 재생 구간만 쓰면 그 구간 사건 이름이 흔한 단어 취급됨.
"""

import argparse
import os
import sqlite3
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import eventdup  # noqa: E402

# main.process_items 와 같은 값 유지. 다르면 측정 의미 없음
WINDOW_HOURS = int(os.getenv("DEDUP_CODE_HOURS", "36"))
WINDOW_LIMIT = int(os.getenv("DEDUP_CODE_LIMIT", "500"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="botstate.sqlite3")
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--show", type=int, default=20, help="막힌 글 예시 개수")
    args = ap.parse_args()

    con = sqlite3.connect(args.db)
    eventdup.set_corpus(
        h for (h,) in con.execute(
            "SELECT headline FROM published WHERE headline IS NOT NULL")
    )
    rows = con.execute(
        """SELECT published_at, category, headline FROM published
           WHERE headline IS NOT NULL
             AND published_at > strftime('%s','now',?)
           ORDER BY published_at ASC""",
        (f"-{args.days} days",),
    ).fetchall()
    if not rows:
        print("재생할 발행 이력이 없다.")
        return

    window: list[tuple[float, str]] = []
    blocked: list[tuple[str, str, str, float]] = []
    kept_by_tab: Counter = Counter()
    blocked_by_tab: Counter = Counter()

    for ts, cat, head in rows:
        cat = cat or ""
        if eventdup.skip(cat):
            kept_by_tab[cat] += 1
            continue
        cutoff = ts - WINDOW_HOURS * 3600
        window = [(t, h) for t, h in window if t >= cutoff][-WINDOW_LIMIT:]

        hit = eventdup.find_covered(head, [h for _t, h in window])
        if hit:
            blocked.append((cat, head, hit[0], hit[1]))
            blocked_by_tab[cat] += 1
            continue
        kept_by_tab[cat] += 1
        window.append((ts, head))

    total = len(rows)
    nb = len(blocked)
    judged = sum(v for k, v in kept_by_tab.items() if not eventdup.skip(k)) + nb
    print(f"재생 구간 {args.days}일 · 발행 {total:,}건")
    print(f"  코드 판정 대상(서술형 탭) {judged:,}건")
    print(f"  같은 사건으로 막힘        {nb:,}건  "
          f"({nb / judged * 100:.1f}% of 판정 대상, {nb / total * 100:.1f}% of 전체)")
    print(f"  창: 최근 {WINDOW_HOURS}시간 / 최대 {WINDOW_LIMIT}건  문턱 {eventdup.SIM_FLOOR}")

    print("\n── 탭별 ──")
    for cat in sorted(set(kept_by_tab) | set(blocked_by_tab)):
        b, k = blocked_by_tab[cat], kept_by_tab[cat]
        tag = "  (판정 제외)" if eventdup.skip(cat) else ""
        rate = f"{b / (b + k) * 100:5.1f}%" if (b + k) else "    - "
        print(f"  {cat:<16} 발행 {k:>5}  막힘 {b:>4}  {rate}{tag}")

    if args.show:
        print(f"\n── 막힌 글 예시 (점수 높은 순 {args.show}건) ──")
        for cat, head, prev, sim in sorted(blocked, key=lambda r: -r[3])[:args.show]:
            print(f"  {sim:.2f} [{cat}]")
            print(f"       막힘 {head}")
            print(f"       기존 {prev}")


if __name__ == "__main__":
    main()
