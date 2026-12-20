"""FadeHost 상시 실행용. bot.yml 의 폴링 루프를 그대로 옮긴 것

  python fadehost_run.py

- DB 는 /data/storage 에 둠. /data/app 은 배포마다 레포 내용으로 초기화됨
- DB 없으면 안 뜸. 빈 DB 로 뜨면 최근 기사 전부 재발행됨 (Files 탭으로 먼저 올릴 것)
- git 커밋 안 함. 상태판은 GH_STATUS_TOKEN 있을 때만 GitHub API 로 올림
"""
import datetime
import gzip
import os
import shutil
import sqlite3
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
KST = datetime.timezone(datetime.timedelta(hours=9))

# bot.yml 기본값과 같게 맞춤. 바꾸려면 FadeHost 환경변수로
DEFAULTS = {
    "PYTHONUNBUFFERED": "1",
    "GEMINI_MODEL": "gemini-3.1-flash-lite",
    "MIN_IMPORTANCE": "3",
    "POLICY_MIN_IMPORTANCE": "3",
    "MAX_AGE_HOURS": "12",
    "USE_TOPICS": "true",
    "PREFILTER_AUDIT_ONLY": "1",
    "RUN_BUDGET_SEC": "150",
    "POLL_INTERVAL_SEC": "1200",
    "URGENT_INTERVAL_SEC": "300",
    "TE_MIN_IMPORTANCE": "1",
    "TE_CAL_MIN_IMPORTANCE": "2",
    "TE_CAL_FRESH_MIN": "45",
}
for k, v in DEFAULTS.items():
    os.environ.setdefault(k, v)

STORAGE = os.environ.get("FH_STORAGE", "/data/storage")
DB = os.environ.setdefault("DB_PATH", os.path.join(STORAGE, "botstate.sqlite3"))
TOPICS = os.environ.setdefault("TOPICS_FILE", os.path.join(STORAGE, "topics.json"))
os.environ.setdefault("PREFILTER_AUDIT_FILE", os.path.join(STORAGE, "prefilter_audit.jsonl"))

POLL = int(os.environ["POLL_INTERVAL_SEC"])
URGENT = int(os.environ["URGENT_INTERVAL_SEC"])
DRY = os.environ.get("FH_DRY_RUN") == "1"

# 상태판. 토큰 없으면 생략 (봇 동작과 무관)
GH_TOKEN = os.environ.get("GH_STATUS_TOKEN", "")
GH_REPO = os.environ.get("GH_STATUS_REPO", "programmerSon717/market-intel-agent")
STATUS_EVERY = int(os.environ.get("STATUS_PUSH_SEC", "3600"))
HISTORY_EVERY = int(os.environ.get("HISTORY_PUSH_SEC", "21600"))

# 외부 백업. 무료 플랜엔 백업 없음. gzip DB 를 텔레그램 개인 채팅으로 보냄 (50MB 제한)
BACKUP_CHAT = os.environ.get("BACKUP_CHAT_ID", "")
BACKUP_EVERY = int(os.environ.get("BACKUP_SEC", "86400"))


def log(msg):
    print(f"[{datetime.datetime.now(KST):%m-%d %H:%M:%S}] {msg}", flush=True)


def run(*args, timeout=None):
    cmd = [sys.executable, *args] + (["--dry-run"] if DRY and args[0] == "main.py" else [])
    try:
        return subprocess.run(cmd, cwd=ROOT, timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        log(f"[경고] 시간 초과로 중단: {' '.join(args)}")
        return -1


def prepare():
    os.makedirs(STORAGE, exist_ok=True)
    if not os.path.exists(DB) and os.environ.get("ALLOW_EMPTY_DB") != "1":
        log(f"[중단] {DB} 없음. Files 탭으로 기존 DB 먼저 올릴 것 (빈 DB 면 재발행 폭탄)")
        # 크래시 루프로 재시작 반복하지 않게 대기만 함
        while True:
            time.sleep(3600)
    if not os.path.exists(TOPICS) and os.path.exists(os.path.join(ROOT, "topics.json")):
        shutil.copy(os.path.join(ROOT, "topics.json"), TOPICS)
        log(f"topics.json 복사 -> {TOPICS}")

    # snapshot.py, tools/ 가 ROOT/botstate.sqlite3 를 직접 염. 코드 안 건드리고 링크로 맞춤
    link = os.path.join(ROOT, "botstate.sqlite3")
    if os.path.abspath(link) != os.path.abspath(DB):
        if os.path.lexists(link):
            os.remove(link)
        os.symlink(DB, link)

    # bot.yml "상태 DB 정리" 와 같은 쿼리
    try:
        c = sqlite3.connect(DB)
        t = time.time() - 60 * 86400
        a = c.execute("DELETE FROM seen WHERE published_at < ? AND source NOT LIKE '%공지'", (t,)).rowcount
        b = c.execute("DELETE FROM seen_urls WHERE first_seen < ? AND source NOT LIKE '%공지'", (t,)).rowcount
        c.commit()
        if a or b:
            c.execute("VACUUM")
        c.close()
        log(f"DB 정리 seen -{a}, seen_urls -{b}, {os.path.getsize(DB) // 2**20}MB")
    except Exception as e:
        log(f"[경고] DB 정리 실패, 그대로 진행: {e}")


def push_file(client, path, msg):
    import base64
    url = f"https://api.github.com/repos/{GH_REPO}/contents/{path}"
    h = {"Authorization": f"Bearer {GH_TOKEN}", "Accept": "application/vnd.github+json"}
    r = client.get(url, headers=h, params={"ref": "main"})
    sha = r.json().get("sha") if r.status_code == 200 else None
    with open(os.path.join(ROOT, path), "rb") as f:
        body = {"message": msg, "content": base64.b64encode(f.read()).decode(), "branch": "main"}
    if sha:
        body["sha"] = sha
    r = client.put(url, headers=h, json=body)
    return r.status_code


def push_status(with_history):
    if not GH_TOKEN:
        return
    import httpx
    files = ["docs/status.json"] + (["docs/history.jsonl"] if with_history else [])
    try:
        with httpx.Client(timeout=60) as client:
            for p in files:
                code = push_file(client, p, "chore: 상태판 갱신 [skip ci]")
                log(f"[상태판] {p} -> HTTP {code}")
    except Exception as e:
        log(f"[경고] 상태판 업로드 실패: {type(e).__name__} {e}")


def backup():
    if not BACKUP_CHAT:
        return
    import httpx
    os.makedirs(os.path.join(STORAGE, "backups"), exist_ok=True)
    stamp = datetime.datetime.now(KST).strftime("%Y%m%d-%H%M")
    raw = os.path.join(STORAGE, "backups", "botstate.backup.sqlite3")
    gz = os.path.join(STORAGE, "backups", f"botstate-{stamp}.sqlite3.gz")
    try:
        # 쓰는 중인 파일 그냥 복사하면 깨질 수 있음. backup API 로 뜰 것
        src, dst = sqlite3.connect(DB), sqlite3.connect(raw)
        src.backup(dst)
        ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
        src.close(), dst.close()
        with open(raw, "rb") as f, gzip.open(gz, "wb", compresslevel=9) as g:
            shutil.copyfileobj(f, g)
        os.remove(raw)
        # 로컬은 최근 2개만 (무료 디스크 3GB)
        olds = sorted(p for p in os.listdir(os.path.join(STORAGE, "backups")) if p.endswith(".gz"))
        for p in olds[:-2]:
            os.remove(os.path.join(STORAGE, "backups", p))
        token = os.environ.get("BACKUP_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN", "")
        with open(gz, "rb") as f:
            r = httpx.post(f"https://api.telegram.org/bot{token}/sendDocument",
                           data={"chat_id": BACKUP_CHAT, "caption": f"DB 백업 {stamp} integrity={ok}"},
                           files={"document": (os.path.basename(gz), f)}, timeout=300)
        log(f"[백업] {os.path.getsize(gz) // 2**20}MB integrity={ok} 전송 HTTP {r.status_code}")
    except Exception as e:
        log(f"[경고] 백업 실패: {type(e).__name__} {e}")


def main():
    prepare()
    log(f"시작 DB={DB} 폴링 {POLL}s 긴급 {URGENT}s{' DRY-RUN' if DRY else ''}")
    last_status = last_history = last_backup = 0.0
    rnd = 0
    while True:
        rnd += 1
        log(f"폴링 #{rnd}")
        run("main.py", "--once", timeout=900) and log("[경고] 폴링 실패, 다음 회차로")

        # 매시 첫 회차만. bot.yml 과 같음
        if datetime.datetime.now(KST).minute < 20:
            run("main.py", "--digest", timeout=600) and log("[경고] 다이제스트 실패")

        run("admin/snapshot.py", "--write", timeout=120)
        now = time.time()
        if now - last_status >= STATUS_EVERY:
            push_status(with_history=now - last_history >= HISTORY_EVERY)
            last_status = now
            if now - last_history >= HISTORY_EVERY:
                last_history = now
        if now - last_backup >= BACKUP_EVERY:
            backup()
            last_backup = now

        # 스윕 사이 빈 시간은 자료검색 응답 + 긴급 레인
        waited = 0
        while waited < POLL:
            sleep = min(URGENT, POLL - waited)
            t0 = time.time()
            # 병행 테스트 중엔 getUpdates 가 GitHub 쪽 봇과 업데이트를 뺏어감 (409). dry-run 이면 생략
            if not DRY:
                run("main.py", "--answer", "--seconds", str(sleep), timeout=sleep + 120)
            rest = sleep - (time.time() - t0)
            if rest > 0:
                time.sleep(rest)
            waited += sleep
            log("긴급 레인")
            run("main.py", "--urgent", timeout=280) and log("[경고] 긴급 레인 실패")


if __name__ == "__main__":
    main()
