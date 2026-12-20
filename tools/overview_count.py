"""overview 누적 발행 횟수. 워크플로가 다이제스트 전후로 비교함

로그 grep 은 문구 바뀌면 깨져서 이걸로. 실패해도 0 출력 (루프 안 멈추게)
"""
import os
import sqlite3

try:
    db = os.getenv("DB_PATH", "botstate.sqlite3")
    con = sqlite3.connect(db)
    print(con.execute(
        "SELECT count(*) FROM digest_log WHERE scope='overview'").fetchone()[0])
except Exception:
    print(0)
