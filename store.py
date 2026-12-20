"""발행 이력 (sqlite). 중복 발행 방지용."""
import hashlib
import re
import sqlite3
import time
from contextlib import contextmanager
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# 블록미디어 RSS 링크에 utm_ 붙어서 옴
_TRACKING = re.compile(r"^(utm_.*|fbclid|gclid)$")


def normalize_url(url: str) -> str:
    """seen 키는 소스별 해시라 같은 기사가 다른 피드로 오면 못 잡음. URL 로 한 번 더 거름.
    일반 쿼리(?id=123)는 유지할 것.
    """
    if not url:
        return ""
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return url.strip().lower()
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    query = urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                       if not _TRACKING.match(k)])
    path = p.path.rstrip("/") or "/"
    return urlunsplit(("", host, path, query, "")).lstrip("/") or url.strip().lower()


def _as_float(v) -> float | None:
    """origin_at 이 TEXT 컬럼이라 문자열로 옴."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class Store:
    def __init__(self, path: str):
        self.path = path
        with self._conn() as c:
            c.execute(
                """CREATE TABLE IF NOT EXISTS seen (
                    key TEXT PRIMARY KEY,
                    source TEXT,
                    title TEXT,
                    published_at REAL
                )"""
            )
            c.execute(
                """CREATE TABLE IF NOT EXISTS published (
                    key TEXT PRIMARY KEY,
                    message_id INTEGER,
                    thread_id INTEGER,
                    source_url TEXT,
                    headline TEXT,
                    published_at REAL
                )"""
            )
            # 기존 DB 마이그레이션
            cols = {r[1] for r in c.execute("PRAGMA table_info(published)")}
            # origin_at 은 원 게시 시각 (발행 시각 아님)
            # mirror_ids 를 extra_ids 에 섞지 말 것. --resort 가 한 탭으로 몰아넣음
            for col in ("category", "lede", "text", "extra_ids",
                        "photo_file_id", "origin_at", "mirror_ids"):
                if col not in cols:
                    c.execute(f"ALTER TABLE published ADD COLUMN {col} TEXT")
            c.execute(
                """CREATE TABLE IF NOT EXISTS seen_urls (
                    url_key TEXT PRIMARY KEY,
                    source TEXT,
                    title TEXT,
                    first_seen REAL
                )"""
            )
            # 1회 백필. 안 하면 도입 직후 과거 기사 재발행됨
            if not c.execute("SELECT 1 FROM seen_urls LIMIT 1").fetchone():
                rows = c.execute(
                    "SELECT source_url, headline FROM published WHERE source_url IS NOT NULL"
                ).fetchall()
                now = time.time()
                c.executemany(
                    "INSERT OR IGNORE INTO seen_urls (url_key, source, title, first_seen)"
                    " VALUES (?,?,?,?)",
                    [(normalize_url(u), "backfill", t or "", now)
                     for u, t in rows if normalize_url(u)],
                )
                if rows:
                    print(f"[store] 기존 발행 {len(rows)}건을 URL 색인에 등록")

            c.execute(
                """CREATE TABLE IF NOT EXISTS digest_log (
                    scope TEXT,
                    window_end REAL,
                    message_id INTEGER,
                    PRIMARY KEY (scope, window_end)
                )"""
            )

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.path)
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def make_key(source: str, unique: str) -> str:
        return hashlib.sha256(f"{source}::{unique}".encode()).hexdigest()

    def is_seen(self, key: str) -> bool:
        with self._conn() as c:
            row = c.execute("SELECT 1 FROM seen WHERE key=?", (key,)).fetchone()
            return row is not None

    def is_url_seen(self, url: str) -> bool:
        k = normalize_url(url)
        if not k:
            return False
        with self._conn() as c:
            return c.execute("SELECT 1 FROM seen_urls WHERE url_key=?", (k,)).fetchone() is not None

    def mark_url_seen(self, url: str, source: str, title: str):
        k = normalize_url(url)
        if not k:
            return
        with self._conn() as c:
            c.execute(
                "INSERT OR IGNORE INTO seen_urls (url_key, source, title, first_seen)"
                " VALUES (?,?,?,?)",
                (k, source, title, time.time()),
            )

    def mark_seen(self, key: str, source: str, title: str):
        with self._conn() as c:
            c.execute(
                "INSERT OR IGNORE INTO seen (key, source, title, published_at) VALUES (?,?,?,?)",
                (key, source, title, time.time()),
            )

    def record_published(self, key: str, message_id: int, thread_id: int | None,
                         source_url: str, headline: str,
                         category: str = "", lede: str = "", text: str = "",
                         extra_ids: list | None = None, photo_file_id: str = "",
                         origin_at: float | None = None,
                         mirror_ids: list | None = None):
        with self._conn() as c:
            c.execute(
                """INSERT OR REPLACE INTO published
                   (key, message_id, thread_id, source_url, headline,
                    published_at, category, lede, text, extra_ids,
                    photo_file_id, origin_at, mirror_ids)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (key, message_id, thread_id, source_url, headline, time.time(),
                 category, lede, text, ",".join(str(i) for i in (extra_ids or [])),
                 photo_file_id, origin_at,
                 ",".join(str(i) for i in (mirror_ids or []))),
            )

    def all_published(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                """SELECT key, message_id, thread_id, category, headline, lede, text,
                          extra_ids, photo_file_id, origin_at, mirror_ids
                   FROM published ORDER BY published_at"""
            ).fetchall()
        return [
            {"key": r[0], "message_id": r[1], "thread_id": r[2], "category": r[3] or "",
             "headline": r[4] or "", "lede": r[5] or "", "text": r[6] or "",
             "extra_ids": [int(x) for x in (r[7] or "").split(",") if x.strip()],
             "photo_file_id": r[8] or "", "origin_at": _as_float(r[9]),
             "mirror_ids": [int(x) for x in (r[10] or "").split(",") if x.strip()]}
            for r in rows
        ]

    def update_published_ids(self, key: str, message_id: int, extra_ids: list):
        with self._conn() as c:
            c.execute(
                "UPDATE published SET message_id=?, extra_ids=? WHERE key=?",
                (message_id, ",".join(str(i) for i in extra_ids), key),
            )

    def update_published_location(self, key: str, message_id: int,
                                  thread_id: int | None, category: str):
        with self._conn() as c:
            c.execute(
                "UPDATE published SET message_id=?, thread_id=?, category=? WHERE key=?",
                (message_id, thread_id, category, key),
            )

    def published_between(self, start: float, end: float) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                """SELECT category, headline, lede, source_url, message_id, published_at
                   FROM published
                   WHERE published_at >= ? AND published_at < ?
                   ORDER BY published_at""",
                (start, end),
            ).fetchall()
        return [
            {"category": r[0] or "이슈", "headline": r[1], "lede": r[2] or "",
             "source_url": r[3] or "", "message_id": r[4], "published_at": r[5]}
            for r in rows
        ]

    def recent_for_dedup(self, hours: int = 12, limit: int = 10) -> list[dict]:
        """본문은 안 넣음. 토큰만 늘고 판정은 그대로."""
        since = time.time() - hours * 3600
        with self._conn() as c:
            rows = c.execute(
                """SELECT headline, lede, published_at, source_url
                   FROM published WHERE published_at >= ?
                   ORDER BY published_at DESC LIMIT ?""",
                (since, limit),
            ).fetchall()
        out = []
        for headline, lede, ts, url in rows:
            host = ""
            if url:
                host = url.split("//")[-1].split("/")[0].replace("www.", "")
            out.append({
                "headline": headline or "",
                "lede": lede or "",
                "when": time.strftime("%m-%d %H:%M", time.localtime(ts)),
                "source": host or "이전 발행",
            })
        return out

    def recent_headlines(self, hours: int = 24, limit: int = 400) -> list[tuple[str, str]]:
        """eventdup 용. 모델 안 거치니 수백 건이어도 상관없음."""
        since = time.time() - hours * 3600
        with self._conn() as c:
            rows = c.execute(
                """SELECT category, headline FROM published
                   WHERE published_at >= ? AND headline IS NOT NULL
                   ORDER BY published_at DESC LIMIT ?""",
                (since, limit),
            ).fetchall()
        return [(r[0] or "", r[1]) for r in rows]

    def kv_get(self, key: str, default: str = "") -> str:
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS kv "
                      "(k TEXT PRIMARY KEY, v TEXT)")
            row = c.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        return row[0] if row else default

    def kv_set(self, key: str, value: str) -> None:
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS kv "
                      "(k TEXT PRIMARY KEY, v TEXT)")
            c.execute("INSERT INTO kv (k, v) VALUES (?,?) "
                      "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, value))

    def add_call_counts(self, day: str, counts: dict) -> dict:
        """{"모델|종류": n}. 누적 후 전체 반환. 무료 한도 소진 원인 추적용."""
        import json as _json
        cur = _json.loads(self.kv_get(f"calls:{day}", "{}") or "{}")
        for k, v in (counts or {}).items():
            cur[k] = cur.get(k, 0) + int(v)
        self.kv_set(f"calls:{day}", _json.dumps(cur, ensure_ascii=False))
        return cur

    def searchable(self, limit: int = 30000) -> list[tuple]:
        """text 는 뺌. HTML/해시태그 잡음만 많음."""
        with self._conn() as c:
            rows = c.execute(
                """SELECT key, category, headline, lede, message_id, thread_id,
                          source_url, published_at
                   FROM published WHERE headline IS NOT NULL
                   ORDER BY published_at DESC LIMIT ?""", (limit,),
            ).fetchall()
        return [tuple(r) for r in rows]

    def all_headlines(self, limit: int = 30000) -> list[str]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT headline FROM published WHERE headline IS NOT NULL "
                "ORDER BY published_at DESC LIMIT ?", (limit,),
            ).fetchall()
        return [r[0] for r in rows]

    def digest_done(self, scope: str, window_end: float) -> bool:
        with self._conn() as c:
            row = c.execute(
                "SELECT 1 FROM digest_log WHERE scope=? AND window_end=?",
                (scope, window_end),
            ).fetchone()
            return row is not None

    def record_digest(self, scope: str, window_end: float, message_id: int):
        with self._conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO digest_log (scope, window_end, message_id) VALUES (?,?,?)",
                (scope, window_end, message_id),
            )

    def drop_published(self, key: str):
        """seen 은 남김 (재수집 방지)."""
        with self._conn() as c:
            c.execute("DELETE FROM published WHERE key=?", (key,))

    def forget(self, key: str):
        with self._conn() as c:
            c.execute("DELETE FROM seen WHERE key=?", (key,))
            c.execute("DELETE FROM published WHERE key=?", (key,))
