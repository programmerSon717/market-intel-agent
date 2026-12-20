"""TE 경제 캘린더. 기사보다 빨라서 발표 수치는 여기서 받음

시각은 UTC (08:30 ET = 12:30 UTC 로 확인). 틀리면 방금 발표 판정 전부 어긋남
국가 칸에 표가 중첩돼 있어서 <tr> 매칭 말고 data-id 위치로 자름
컬럼: [시각, (국가), 지표명, 실제, 이전, 예측치, 예상]
"""
import datetime
import html
import os
import re

import httpx

from models import NewsItem

URL = "https://ko.tradingeconomics.com/calendar"
SOURCE = "TE 캘린더"
UA = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/128.0 Safari/537.36"),
}

# 전체 받으면 하루 74건이라 탭 도배
WANTED = re.compile(
    r"소비자물가|CPI|인플레이션|PCE|생산자물가|PPI|비농업|실업률|고용|"
    r"구매관리자|PMI|ISM|GDP|성장률|국내총생산|금리|FOMC", re.I)

# 2 이상 평일 10건 정도, 1 까지면 30건 넘음
MIN_IMPORTANCE = int(os.getenv("TE_CAL_MIN_IMPORTANCE", "2"))

# 지난 발표 뒤늦게 올리지 말 것
FRESH_MIN = int(os.getenv("TE_CAL_FRESH_MIN", "45"))

_US = ("US",)


def _cells(block: str) -> list[str]:
    no_nested = re.sub(r"<table.*?</table>", "<td></td>", block, flags=re.S)
    return [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", c)).split())
            for c in re.findall(r"<td[^>]*>(.*?)(?=<td|</tr>|$)", no_nested, re.S)]


def _dt(date_str: str, time_str: str) -> datetime.datetime | None:
    # 종일 이벤트는 시각 없음 -> None
    if not date_str or not time_str:
        return None
    try:
        t = datetime.datetime.strptime(time_str.strip(), "%I:%M %p").time()
    except ValueError:
        return None
    try:
        d = datetime.date.fromisoformat(date_str)
    except ValueError:
        return None
    return datetime.datetime.combine(d, t, tzinfo=datetime.timezone.utc)


def _num(v: str) -> str:
    # 개정치 표시(®) 제거
    return re.sub(r"\s*®\s*", "", v or "").strip()


def parse(page: str) -> list[dict]:
    starts = [m.start() for m in re.finditer(r'<tr[^>]*\bdata-id="\d+"', page)]
    starts.append(len(page))
    out = []
    for i in range(len(starts) - 1):
        b = page[starts[i]:starts[i + 1]]
        rid = re.search(r'data-id="(\d+)"', b)
        date = re.search(r"class='\s*(\d{4}-\d{2}-\d{2})'", b)
        iso = re.search(r'calendar-iso"[^>]*>([^<]+)', b)
        if not (rid and date):
            continue
        c = _cells(b)
        if len(c) < 5:
            continue
        lv = re.findall(r"calendar-date-(\d)", b)
        out.append({
            "id": rid.group(1),
            "iso": (iso.group(1).strip() if iso else ""),
            "when": _dt(date.group(1), c[0]),
            "event": c[3],
            "actual": _num(c[4]),
            "previous": _num(c[5]) if len(c) > 5 else "",
            "forecast": _num(c[7]) if len(c) > 7 else "",
            "importance": int(lv[0]) if lv else 1,
            "url": "https://tradingeconomics.com" + (
                re.search(r'data-url="([^"]*)"', b).group(1)
                if re.search(r'data-url="([^"]*)"', b) else ""),
        })
    return out


async def fetch(client: httpx.AsyncClient) -> list[NewsItem]:
    try:
        r = await client.get(URL, headers=UA, timeout=25, follow_redirects=True)
        r.raise_for_status()
        rows = parse(r.text)
    except Exception as e:
        print(f"[te-calendar] fetch 실패 ({type(e).__name__}): {e or '(메시지 없음)'}")
        return []

    now = datetime.datetime.now(datetime.timezone.utc)
    items, ready = [], 0
    for row in rows:
        if row["importance"] < MIN_IMPORTANCE or not WANTED.search(row["event"]):
            continue
        if not row["actual"] or row["actual"] == "-":
            continue          # 발표 전, 연설 등
        when = row["when"]
        if when is None:
            continue
        age_min = (now - when).total_seconds() / 60
        if not (-5 <= age_min <= FRESH_MIN):
            continue
        ready += 1
        head = f"[{row['iso']}] {row['event']} — 실제 {row['actual']}"
        detail = [f"지표: {row['event']}", f"국가: {row['iso']}",
                  f"실제: {row['actual']}"]
        if row["forecast"]:
            head += f" (예상 {row['forecast']})"
            detail.append(f"시장 예상: {row['forecast']}")
        if row["previous"]:
            detail.append(f"직전: {row['previous']}")
        detail.append("출처: Trading Economics 경제 캘린더 (발표 즉시 집계된 확정치)")
        items.append(NewsItem(
            source=SOURCE,
            unique_id=row["id"],
            title=head,
            url=row["url"],
            body="\n".join(detail),
            region_hint=f"지표:캘린더/{row['iso']}",
            published_at=when.timestamp(),
        ))
    if rows:
        print(f"[te-calendar] 행 {len(rows)}건 중 방금 발표 {ready}건")
    return items
