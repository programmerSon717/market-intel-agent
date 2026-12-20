"""FadeHost 상시 실행용. bot.yml 의 폴링 루프를 옮긴 것

  python fadehost_run.py

- 기본은 DRY-RUN. 실발행은 FH_LIVE=1 일 때만, 그것도 DB 가 /data/storage 에 있고 쓰기 될 때만
- DB 는 /data/storage 에 둠. /data/app 은 배포마다 레포 내용으로 초기화됨
- DB 없으면 안 뜸. 빈 DB 로 뜨면 최근 기사 전부 재발행됨
- 새 DB 는 /data/storage/incoming/botstate.sqlite3 에 올리고 재시작 (더 최신일 때만 교체, 기존 건 보관)
- git 커밋 안 함. 상태판은 GH_STATUS_TOKEN 있을 때 GitHub API 로 main 에 올림
- 외부 명령(셸, git) 안 띄움. 호스트 지표도 안 읽음. 트래픽은 앱이 주고받은 양을 직접 셈 (fh_net.py)
- FadeHost 화면 사용량(MB)을 /data/storage/traffic_dashboard.txt 에 적어 두면 그 값 기준으로 단계 판단
"""
import base64
import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
KST = datetime.timezone(datetime.timedelta(hours=9))

# bot.yml 기본값과 같게 맞춤 (저장소 vars 비어 있음, 2026-12-21 확인). 바꾸려면 FadeHost 환경변수로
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

# FadeHost 약관상 텔레그램 채널 스크래핑 금지. 실수로 넣어도 자식 프로세스에 안 넘김
FORBIDDEN = ("TG_WEB_CHANNELS", "TG_SOURCE_CHANNELS", "TG_API_ID", "TG_API_HASH")
_dropped = [k for k in FORBIDDEN if os.environ.pop(k, None)]

STORAGE = os.environ.get("FH_STORAGE", "/data/storage")
DB = os.environ.setdefault("DB_PATH", os.path.join(STORAGE, "botstate.sqlite3"))
TOPICS = os.environ.setdefault("TOPICS_FILE", os.path.join(STORAGE, "topics.json"))
os.environ.setdefault("PREFILTER_AUDIT_FILE", os.path.join(STORAGE, "prefilter_audit.jsonl"))

# 문서상 /data/app 은 배포마다 레포 기준으로 초기화. /data/app 아래 DB 는 다음 push 에 날아갈 수 있음
PERSIST = os.environ.get("FH_PERSIST", "/data/storage")
APP_DIR = os.environ.get("FH_APP_DIR", "/data/app")

POLL = int(os.environ["POLL_INTERVAL_SEC"])
URGENT = int(os.environ["URGENT_INTERVAL_SEC"])

# FH_DRY_RUN=1 이 있으면 FH_LIVE 무시. 둘 다 없으면 DRY
WANT_LIVE = os.environ.get("FH_LIVE") == "1" and os.environ.get("FH_DRY_RUN") != "1"
DRY = True
DRY_REASON = "기본값"

# 상태판. 토큰 없으면 생략 (봇 동작과 무관)
GH_TOKEN = os.environ.get("GH_STATUS_TOKEN", "")
GH_REPO = os.environ.get("GH_STATUS_REPO", "programmerSon717/market-intel-agent")
GH_BRANCH = os.environ.get("GH_STATUS_BRANCH", "main")
# 병행 테스트 중엔 GitHub 봇도 status.json 을 씀. dry 에선 기본으로 안 올림
STATUS_IN_DRY = os.environ.get("FH_STATUS_IN_DRY") == "1"
HISTORY_EVERY = int(os.environ.get("HISTORY_PUSH_SEC", "10800"))

# 외부 백업. 무료 플랜엔 백업 없음. 암호화한 DB 를 텔레그램 개인 채팅으로 보냄 (봇 파일 50MB 제한)
BACKUP_CHAT = os.environ.get("BACKUP_CHAT_ID", "")
BACKUP_EVERY = int(os.environ.get("BACKUP_SEC", "86400"))
BACKUP_PASS = os.environ.get("FH_BACKUP_PASSPHRASE", "")

# 무료 하루 1GB (in+out, Files/SFTP 포함). 넘으면 09:00 KST 까지 정지
# 앱 집계는 Files 업로드, 배포, TLS 일부를 못 봄. 900 전에 멈추도록 단계를 낮게 둠
TRAFFIC_STEPS = [int(x) for x in os.environ.get("FH_TRAFFIC_STEPS_MB", "700,800,850,880").split(",")]
TRAFFIC_LIMIT_MB = int(os.environ.get("FH_TRAFFIC_LIMIT_MB", "1000"))
# 백업 전송은 실발행에서만. dry 에서 확인하려면 FH_BACKUP_IN_DRY=1
BACKUP_IN_DRY = os.environ.get("FH_BACKUP_IN_DRY") == "1"
FAST_LANE = os.environ.get("FH_FAST_LANE", "1") == "1"

STATE_FILE = os.path.join(PERSIST, "fh_state.json")


# Actions 는 Secret 을 로그에서 가려줬지만 FadeHost 콘솔은 안 가림. 직접 가림
_SECRET_ENV = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_BOT_TOKEN_EN", "BACKUP_BOT_TOKEN", "ASSISTANT_BOT_TOKEN",
               "GH_STATUS_TOKEN", "GEMINI_API_KEY", "GEMINI_SEARCH_API_KEY", "ANTHROPIC_API_KEY",
               "FH_BACKUP_PASSPHRASE", "WORKFLOW_PAT")
_TOKEN_RE = re.compile(r"\d{6,12}:[A-Za-z0-9_-]{30,}|gh[pousr]_[A-Za-z0-9]{20,}"
                       r"|github_pat_[A-Za-z0-9_]{20,}|AIza[0-9A-Za-z_-]{30,}|sk-ant-[A-Za-z0-9_-]{20,}")


def redact(text):
    text = str(text)
    for k in _SECRET_ENV:
        v = os.environ.get(k, "")
        if len(v) >= 6:
            text = text.replace(v, "***")
    return _TOKEN_RE.sub("***", text)


def log(msg):
    print(redact(f"[{datetime.datetime.now(KST):%m-%d %H:%M:%S}] {msg}"), flush=True)


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(st):
    try:
        with open(STATE_FILE + ".tmp", "w") as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(STATE_FILE + ".tmp", STATE_FILE)
    except Exception as e:
        log(f"[경고] 상태 저장 실패: {e}")


STATE = {}
_UNCOUNTED = []


# ---------------------------------------------------------------- 저장소

def _writable(d):
    try:
        os.makedirs(d, exist_ok=True)
        t = os.path.join(d, ".fh_write_test")
        with open(t, "w") as f:
            f.write("x")
        os.remove(t)
        return True
    except Exception as e:
        log(f"[저장소] {d} 쓰기 불가: {type(e).__name__} {e}")
        return False


def _db_stat(path):
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        n, last = c.execute("SELECT count(*), max(published_at) FROM published").fetchone()
        c.close()
        return n or 0, last or 0
    except Exception:
        return -1, 0


def _under(path, base):
    p, b = os.path.realpath(path), os.path.realpath(base)
    return p == b or p.startswith(b + os.sep)


def probe_persistence():
    # 재시작/배포마다 한 줄씩 남김. 줄 수가 이어지면 그 경로는 배포 넘어 살아남은 것
    stamp = datetime.datetime.now(KST).strftime("%m-%d_%H:%M:%S")
    out = {}
    for d in sorted({PERSIST, STORAGE, os.path.join(APP_DIR, "storage")}):
        f = os.path.join(d, ".fh_boot_log")
        prev = []
        try:
            with open(f) as fh:
                prev = fh.read().split()
        except FileNotFoundError:
            pass
        except Exception as e:
            log(f"[영속확인] {d} 읽기 실패: {e}")
        try:
            os.makedirs(d, exist_ok=True)
            with open(f, "a") as fh:
                fh.write(stamp + "\n")
            log(f"[영속확인] {d}: 이전 기동 {len(prev)}회 기록 남아 있음 (처음 {prev[0] if prev else '-'})")
            out[d] = len(prev)
        except Exception as e:
            log(f"[영속확인] {d}: 기록 불가 {type(e).__name__} {e}")
    return out


def _switch(target):
    global DB, STORAGE, TOPICS
    DB = target
    STORAGE = os.path.dirname(target)
    TOPICS = os.path.join(STORAGE, "topics.json")
    os.environ["DB_PATH"] = DB
    os.environ["TOPICS_FILE"] = TOPICS
    os.environ["PREFILTER_AUDIT_FILE"] = os.path.join(STORAGE, "prefilter_audit.jsonl")


def _copy_verified(src, dst):
    """sqlite backup API 로 복사 후 integrity + 건수 확인. 실패하면 dst 안 만듦"""
    n_src, _ = _db_stat(src)
    tmp = dst + ".tmp"
    a, b = sqlite3.connect(src), sqlite3.connect(tmp)
    a.backup(b)
    ok = b.execute("PRAGMA integrity_check").fetchone()[0]
    a.close(), b.close()
    n, _ = _db_stat(tmp)
    if ok != "ok" or n != n_src or n < 0:
        os.remove(tmp)
        return False, f"integrity={ok} 발행 {n}/{n_src}"
    os.replace(tmp, dst)
    return True, f"발행 {n}건, integrity ok"


def _set_aside(path):
    aside = f"{path}.old-{int(time.time())}"
    os.rename(path, aside)
    # 디스크 3GB. 보관본은 최근 2개만
    base = os.path.basename(path) + ".old-"
    d = os.path.dirname(path)
    olds = sorted(p for p in os.listdir(d) if p.startswith(base))
    for p in olds[:-2]:
        os.remove(os.path.join(d, p))
    return aside


def migrate_db():
    # DB 가 /data/app 아래면 /data/storage 로 복사해서 씀. 원본은 안 지움, 기존 대상도 덮어쓰지 않음
    if os.environ.get("FH_AUTO_MIGRATE", "1") != "1":
        return
    if not _under(DB, APP_DIR):
        return
    target = os.path.join(PERSIST, "botstate.sqlite3")
    if not os.path.exists(DB):
        # 배포로 /data/app 쪽이 지워진 경우. 환경변수는 옛 경로 그대로라 여기서 갈아탐
        if os.path.exists(target):
            log(f"[이전] {DB} 없음 (배포로 초기화된 듯). {target} 사용")
            _switch(target)
        return
    if not _writable(PERSIST):
        log(f"[이전] {PERSIST} 못 씀. {DB} 그대로 사용 (다음 배포에 지워질 수 있음)")
        return
    src_n, src_last = _db_stat(DB)
    if os.path.exists(target):
        dst_n, dst_last = _db_stat(target)
        if dst_n >= 0 and dst_last >= src_last:
            log(f"[이전] {target} 이미 있음 (발행 {dst_n}건). 그쪽 사용")
            _switch(target)
            return
        log(f"[이전] 기존 {target} 가 더 오래됨 -> {_set_aside(target)} 로 보관")
    ok, msg = _copy_verified(DB, target)
    if not ok:
        log(f"[이전] 검증 실패 {msg}. 원래 경로 유지")
        return
    log(f"[이전] {DB} -> {target} 복사 완료 ({msg}). 원본은 그대로 둠")
    _switch(target)


def import_incoming():
    # 컷오버 때 최신 DB 넣는 통로. 앱 켜진 채로 DB 교체하면 깨져서 파일 이름을 따로 둠
    inc = os.path.join(PERSIST, "incoming", "botstate.sqlite3")
    if not os.path.exists(inc):
        return
    n_new, last_new = _db_stat(inc)
    try:
        c = sqlite3.connect(f"file:{inc}?mode=ro", uri=True)
        ok = c.execute("PRAGMA integrity_check").fetchone()[0]
        c.close()
    except Exception as e:
        ok = f"{type(e).__name__} {e}"
    n_cur, last_cur = _db_stat(DB) if os.path.exists(DB) else (-1, 0)
    stamp = time.time_ns()
    if ok != "ok" or n_new <= 0:
        os.rename(inc, f"{inc}.rejected-{stamp}")
        log(f"[DB 반입] 거부: integrity={ok} 발행 {n_new}건. {inc}.rejected-{stamp} 로 치움")
        return
    if last_new < last_cur:
        os.rename(inc, f"{inc}.rejected-{stamp}")
        log(f"[DB 반입] 거부: 올린 DB 가 더 오래됨 (마지막 발행 {last_new:.0f} < {last_cur:.0f})")
        return
    target = os.path.join(PERSIST, "botstate.sqlite3")
    if os.path.exists(target):
        log(f"[DB 반입] 기존 DB(발행 {n_cur}건) -> {_set_aside(target)} 로 보관")
    _UNCOUNTED.append((os.path.getsize(inc), "Files 로 올린 DB"))
    os.replace(inc, target)
    when = datetime.datetime.fromtimestamp(last_new, KST).strftime("%m-%d %H:%M")
    log(f"[DB 반입] {target} 교체 (발행 {n_new}건, 마지막 발행 {when}, integrity ok)")
    _switch(target)
    # 테스트 중 쌓인 history/audit 는 버리고 main 최신본으로 다시 받음
    _reset_seed()


def _reset_seed():
    for local in (os.path.join(STORAGE, "history.jsonl"), os.environ["PREFILTER_AUDIT_FILE"]):
        for p in (local, local + ".seeded"):
            if os.path.exists(p):
                os.remove(p)


def storage_ok():
    if not os.path.exists(DB):
        return False, f"DB 없음 {DB}"
    if not _under(DB, PERSIST):
        return False, f"DB 가 영구 경로({PERSIST}) 밖: {DB}"
    if _under(DB, APP_DIR) and not _under(PERSIST, APP_DIR):
        return False, f"DB 가 배포 때 초기화되는 {APP_DIR} 아래"
    if not _writable(PERSIST):
        return False, f"{PERSIST} 쓰기 불가"
    return True, ""


def decide_mode():
    global DRY, DRY_REASON
    if not WANT_LIVE:
        dry, why = True, "FH_LIVE=1 아님" if os.environ.get("FH_DRY_RUN") != "1" else "FH_DRY_RUN=1"
    else:
        ok, why = storage_ok()
        dry = not ok
        if dry:
            why = f"실발행 차단: {why}"
    if dry != DRY or why != DRY_REASON:
        log(f"[모드] {'DRY-RUN' if dry else '실발행'}{' (' + why + ')' if why else ''}")
    DRY, DRY_REASON = dry, why


def prepare():
    global STATE
    probe_persistence()
    migrate_db()
    if _writable(PERSIST):
        import_incoming()
    os.makedirs(STORAGE, exist_ok=True)
    STATE = load_state()
    # 기동마다 배포/패키지 설치분 추정치. 실측 아님
    _UNCOUNTED.append((int(os.environ.get("FH_BOOT_TRAFFIC_MB", "20")) * 2**20, "기동 시 배포/설치 추정"))
    for n, why in _UNCOUNTED:
        add_uncounted(n, why)
    _UNCOUNTED.clear()
    if _dropped:
        log(f"[환경] 약관상 금지라 무시: {', '.join(_dropped)}")
    if not os.path.exists(DB) and os.environ.get("ALLOW_EMPTY_DB") != "1":
        log(f"[중단] {DB} 없음. Files 탭으로 기존 DB 먼저 올릴 것 (빈 DB 면 재발행 폭탄)")
        # 크래시 루프로 재시작 반복하지 않게 대기만 함
        while True:
            time.sleep(3600)
    if not os.path.exists(TOPICS) and os.path.exists(os.path.join(ROOT, "topics.json")):
        shutil.copy(os.path.join(ROOT, "topics.json"), TOPICS)
        log(f"topics.json 복사 -> {TOPICS}")

    # snapshot.py, tools/ 가 ROOT/botstate.sqlite3 를 직접 염. 코드 안 건드리고 링크로 맞춤
    _link(os.path.join(ROOT, "botstate.sqlite3"), DB)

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
    env_check()
    decide_mode()
    if not DRY and not STATE.get("live_seeded"):
        # 처음 실발행으로 뜰 때. dry 동안 쌓인 history 를 main 에 올리면 GitHub 봇 기록이 덮임
        log("[상태판] 첫 실발행 기동. history/audit 를 main 최신본으로 다시 받음")
        _reset_seed()
        STATE["live_seeded"] = True
        save_state(STATE)
    seed_docs()


def _link(link, target):
    if os.path.abspath(link) == os.path.abspath(target):
        return
    try:
        if os.path.islink(link) or os.path.exists(link):
            os.remove(link)
        os.symlink(target, link)
    except Exception as e:
        log(f"[경고] 링크 실패 {link}: {e}")


def env_check():
    # 값은 안 찍음. 이름만
    need = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHANNEL_ID", "GEMINI_API_KEY")
    opt = ("GEMINI_SEARCH_API_KEY", "ASSISTANT_BOT_TOKEN", "ASSISTANT_BOT_USERNAME",
           "GH_STATUS_TOKEN", "BACKUP_CHAT_ID", "FH_BACKUP_PASSPHRASE")
    miss = [k for k in need if not os.environ.get(k)]
    have = [k for k in opt if os.environ.get(k)]
    changed = [f"{k}={os.environ[k]}" for k, v in DEFAULTS.items() if os.environ.get(k) != v]
    log(f"[환경] 필수 누락 {miss or '없음'} / 선택 설정 {have or '없음'} / 기본값과 다른 값 {changed or '없음'}")
    ch = os.environ.get("TELEGRAM_CHANNEL_ID", "")
    if ch.startswith("@"):
        log("[환경] TELEGRAM_CHANNEL_ID 가 @이름. 자료검색이 그룹 메시지를 못 알아봄 (assistant.py:219 숫자 비교). -100 숫자로 바꿀 것")
    if BACKUP_CHAT and len(BACKUP_PASS) < 12:
        log("[환경] BACKUP_CHAT_ID 있는데 FH_BACKUP_PASSPHRASE 가 12자 미만/없음. 백업 안 보냄 (평문 전송 금지)")


def _raw_from_main(path):
    import httpx
    url = f"https://raw.githubusercontent.com/{GH_REPO}/main/{path}"
    r = httpx.get(url, timeout=60, follow_redirects=True)
    r.raise_for_status()
    return r.content


def seed_docs():
    # fadehost 브랜치엔 history/audit 가 없음. 빈 파일로 시작해서 main 에 올리면 기존 이력이 날아감
    # 그래서 처음 한 번 main 것을 받아 storage 에 두고, 받기 전엔 올리지 않음
    for name, local in (("docs/history.jsonl", os.path.join(STORAGE, "history.jsonl")),
                        ("docs/prefilter_audit.jsonl", os.environ["PREFILTER_AUDIT_FILE"])):
        flag = local + ".seeded"
        if not os.path.exists(flag):
            try:
                data = _raw_from_main(name)
                if os.path.exists(local):
                    # 받기 전에 이미 쌓인 줄은 뒤에 붙임
                    with open(local, "rb") as f:
                        data = data.rstrip(b"\n") + b"\n" + f.read()
                with open(local + ".tmp", "wb") as f:
                    f.write(data)
                os.replace(local + ".tmp", local)
                open(flag, "w").close()
                log(f"[상태판] main 의 {name} 받아 둠 ({len(data) // 1024}KB)")
            except Exception as e:
                log(f"[상태판] {name} 받기 실패, 이 파일은 안 올림: {type(e).__name__} {e}")
    _link(os.path.join(ROOT, "docs", "history.jsonl"), os.path.join(STORAGE, "history.jsonl"))


def seeded(local):
    return os.path.exists(local + ".seeded")


# ---------------------------------------------------------------- 트래픽/자원
# 호스트/컨테이너 지표 파일은 안 읽음 (FadeHost 런타임 검사에서 FLAGGED, 2026-12-21)
# 트래픽은 앱이 httpx 로 주고받은 바이트를 직접 셈 (fh_net). FadeHost 화면 값이 기준


def add_bytes(n):
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    u = STATE.setdefault("usage", {})
    if u.get("day") != day:
        u.clear()
        u.update(day=day, app=0, extra=0, since=time.time())
    u["app"] = u.get("app", 0) + int(n)


def add_uncounted(nbytes, why):
    """앱이 못 세는 트래픽(Files 업로드, 배포 때 패키지 설치)을 오늘 사용량에 더함"""
    add_bytes(0)
    STATE["usage"]["extra"] = STATE["usage"].get("extra", 0) + int(nbytes)
    log(f"[트래픽] 앱 집계 밖 {nbytes / 2**20:.0f}MB 반영 ({why})")


_parent_seen = 0


def collect_parent_bytes():
    # 이 프로세스(상태판 업로드, 백업 전송, 이력 받기)가 쓴 양
    global _parent_seen
    import fh_net
    cur = fh_net.total_bytes()
    if cur > _parent_seen:
        add_bytes(cur - _parent_seen)
        _parent_seen = cur


def dashboard_mb():
    """FadeHost 화면 사용량 보정. /data/storage/traffic_dashboard.txt 에 화면 숫자(MB)만 적어 두면 씀

    적은 시각 이후 앱 집계 증가분을 더해서 추정. 오늘(UTC) 적은 값만 유효
    """
    p = os.path.join(PERSIST, "traffic_dashboard.txt")
    try:
        mtime = os.path.getmtime(p)
        val = float(open(p).read().strip().split()[0])
    except Exception:
        return None
    day0 = datetime.datetime.now(datetime.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    if mtime < day0.timestamp():
        return None
    u = STATE.setdefault("usage", {})
    cal = STATE.setdefault("dash", {})
    if cal.get("mtime") != mtime:
        cal.update(mtime=mtime, value=val, app_at=u.get("app", 0))
        log(f"[트래픽] 화면 사용량 {val:.0f}MB 반영 (traffic_dashboard.txt)")
    return cal["value"] + (u.get("app", 0) - cal.get("app_at", 0)) / 2**20


def traffic_level():
    """(단계, 오늘MB, 예상MB)

    0 정상 / 1 700MB~ 부가 요청 줄임 / 2 800MB~ 일반 RSS 절반 주기 / 3 850MB~ 전체 수집 멈춤(긴급, 거래소만)
    4 880MB~ 수집 전부 멈춤 (UTC 자정 = 09:00 KST 까지)
    예상치(지금까지 / 경과 x 남은 시간)가 900 넘으면 최소 1단계, 1000 넘으면 최소 2단계
    """
    u = STATE.get("usage", {})
    own = (u.get("app", 0) + u.get("extra", 0)) / 2**20
    dash = dashboard_mb()
    total = max(own, dash) if dash is not None else own
    now = datetime.datetime.now(datetime.timezone.utc)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    start = max(day0, u.get("since", day0))
    hours = max((now.timestamp() - start) / 3600, 1.0)
    left = 24 - (now.timestamp() - day0) / 3600
    proj = total + total / hours * left
    lv = 0
    for i, lim in enumerate(TRAFFIC_STEPS, 1):
        if total >= lim:
            lv = i
    if proj >= TRAFFIC_LIMIT_MB:
        lv = max(lv, 2)
    elif proj >= TRAFFIC_LIMIT_MB * 0.9:
        lv = max(lv, 1)
    return lv, round(total, 1), round(proj, 1)


def save_mode():
    return traffic_level()[0] >= 1


def resources():
    import resource
    out = {"at": datetime.datetime.now(KST).isoformat(timespec="seconds")}
    u = STATE.get("usage", {})
    out["app_mb"] = round(u.get("app", 0) / 2**20, 1)
    out["extra_mb"] = round(u.get("extra", 0) / 2**20, 1)
    lv, total, proj = traffic_level()
    out.update(traffic_mb=total, traffic_proj_mb=proj, traffic_level=lv)
    # getrusage 는 이 앱 프로세스 자기 값만. 호스트 정보 아님
    me, ch = resource.getrusage(resource.RUSAGE_SELF), resource.getrusage(resource.RUSAGE_CHILDREN)
    scale = 1 if sys.platform == "darwin" else 1024   # 리눅스 KB, 맥 바이트
    out["rss_peak_mb"] = round(me.ru_maxrss * scale / 2**20, 1)
    out["child_rss_peak_mb"] = round(ch.ru_maxrss * scale / 2**20, 1)
    out["cpu_sec"] = round(me.ru_utime + me.ru_stime + ch.ru_utime + ch.ru_stime, 1)
    try:
        out["db_mb"] = round(os.path.getsize(DB) / 2**20, 1)
    except Exception:
        pass
    return out


LEVEL_NAME = {0: "정상", 1: "부가 요청 축소", 2: "일반 RSS 절반 주기", 3: "긴급/거래소만", 4: "수집 정지"}


def log_resources(extra=None):
    collect_parent_bytes()
    r = resources()
    if extra:
        r.update(extra)
    STATE["last_resources"] = r
    log(f"[자원] 트래픽 오늘 {r['traffic_mb']}MB (앱 {r['app_mb']} + 집계 밖 {r['extra_mb']}) "
        f"예상 {r['traffic_proj_mb']}MB 단계 {r['traffic_level']} {LEVEL_NAME[r['traffic_level']]} / "
        f"메모리 최대 본체 {r['rss_peak_mb']}MB 자식 {r['child_rss_peak_mb']}MB / CPU 누적 {r['cpu_sec']}s / "
        f"지연 {r.get('late_sec', 0)}s")
    try:
        p = os.path.join(STORAGE, "fh_metrics.jsonl")
        with open(p, "a") as f:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        if os.path.getsize(p) > 2 * 2**20:
            lines = open(p).read().splitlines()[-3000:]
            open(p, "w").write("\n".join(lines) + "\n")
    except Exception:
        pass
    save_state(STATE)


# ---------------------------------------------------------------- 실행
# 셸/서브프로세스 명령 안 씀. multiprocessing spawn 으로 새 파이썬을 띄워 같은 스크립트를 실행
# (bot.yml 처럼 회차마다 새 프로세스라 모듈 전역 상태가 안 섞임)

# FadeHost 에서 막혔거나 죽은 피드. 원래 config 는 GitHub 봇용으로 그대로 둠
DROP_DEFAULT = "Arabian Business,CryptoSlate,CryptoSlate 규제,Blockworks 정책"
# 같은 분야 공식 RSS. tools/fh_probe.py 로 Mac 200 확인 (2026-12-21). FadeHost 접근은 [점검] 로그로 확인
EXTRA_SOURCES = [
    ("Gulf Business", "https://gulfbusiness.com/feed/", "UAE"),
    ("The National 비즈니스", "https://www.thenationalnews.com/arc/outboundfeeds/rss/category/business/?outputType=xml", "UAE"),
    ("Khaleej Times 비즈니스", "https://www.khaleejtimes.com/stories.rss?category=business", "UAE"),
    ("CryptoNews", "https://cryptonews.com/news/feed/", "해외"),
    ("BeInCrypto", "https://beincrypto.com/feed/", "해외"),
    # 업비트 공지 API 가 FadeHost 에서 429. 국내 상장 기사 보강용 (ETag 지원, 47KB)
    ("디지털애셋", "https://www.digitalasset.works/rss/allArticle.xml", "국내"),
]


def _apply_sources():
    from config import settings
    drop = {x.strip() for x in os.environ.get("FH_DROP_SOURCES", DROP_DEFAULT).split(",") if x.strip()}
    before = len(settings.rss_sources)
    settings.rss_sources = [s for s in settings.rss_sources if s[0] not in drop]
    if os.environ.get("FH_EXTRA_SOURCES", "1") == "1":
        have = {s[0] for s in settings.rss_sources}
        settings.rss_sources += [s for s in EXTRA_SOURCES if s[0] not in have]
    return before, len(settings.rss_sources)


class _Redacting:
    def __init__(self, raw):
        self.raw = raw

    def write(self, s):
        return self.raw.write(redact(s))

    def flush(self):
        self.raw.flush()

    def __getattr__(self, k):
        return getattr(self.raw, k)


def _child(script, argv, stats_path):
    """spawn 된 자식에서 실행. 출력 가림 + 조건부 GET + 바이트 집계 후 원래 스크립트를 그대로 돌림"""
    import runpy
    sys.stdout, sys.stderr = _Redacting(sys.stdout), _Redacting(sys.stderr)
    os.chdir(ROOT)
    sys.path.insert(0, ROOT)
    import fh_net
    fh_net.install(os.path.join(PERSIST, "http_cache") if os.environ.get("FH_HTTP_CACHE", "1") == "1" else None)
    code = 0
    try:
        if script in ("main.py", "fast"):
            _apply_sources()
        if script == "fast":
            code = _fast_lane()
        elif script == "snapshot":
            snapshot_main()
        else:
            sys.argv = [script, *argv]
            runpy.run_path(os.path.join(ROOT, script), run_name="__main__")
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except BaseException as e:
        print(f"[자식 오류] {script}: {type(e).__name__} {e}")
        code = 1
    finally:
        try:
            with open(stats_path, "w") as f:
                json.dump(fh_net.STATS, f)
        except Exception:
            pass
        sys.stdout.flush()
        sys.stderr.flush()
    sys.exit(code or 0)


def _fast_lane():
    """거래소 공지만 짧은 주기로. 분류/중복/요약/발행은 main.process_items 그대로"""
    import asyncio
    import importlib
    import httpx
    dry = os.environ.get("FH_DRY_NOW", "1") != "0"
    sys.argv = ["main.py"] + (["--dry-run"] if dry else [])
    import main as bot
    # 업비트는 FadeHost IP 에서 429. 전체 수집 때만 시도 (빈도 올리지 않음)
    names = [x.strip() for x in os.environ.get("FH_FAST_SOURCES", "binance,bithumb").split(",")
             if x.strip() in ("binance", "bithumb", "upbit")]

    async def go():
        async with httpx.AsyncClient() as client:
            items = []
            for n in names:
                mod = importlib.import_module(f"collectors.{n}")
                items += await mod.fetch(client)
            if items:
                await bot.process_items(client, items, warm=False, dry_run=dry)
    asyncio.run(go())
    return 0


# 자식으로 돌리는 건 이 목록뿐. 인자도 고정 (명령 문자열 조립 안 함)
ALLOWED = {
    ("main.py", "--once"), ("main.py", "--digest"), ("main.py", "--urgent"), ("main.py", "--answer"),
    ("admin/build_docs.py", None), ("tools/fh_probe.py", None), ("snapshot", None), ("fast", None),
}


def run(script, *args, timeout=None):
    import multiprocessing as mp
    if (script, args[0] if args else None) not in ALLOWED:
        raise ValueError(f"허용 안 된 실행 대상: {script} {args[:1]}")
    ctx = mp.get_context("spawn")
    os.makedirs(os.path.join(PERSIST, "tmp"), exist_ok=True)
    stats_path = os.path.join(PERSIST, "tmp", f"net-{time.time_ns()}.json")
    argv = list(args) + (["--dry-run"] if DRY and script == "main.py" else [])
    os.environ["FH_DRY_NOW"] = "1" if DRY else "0"
    p = ctx.Process(target=_child, args=(script, argv, stats_path), daemon=False)
    p.start()
    p.join(timeout)
    rc = p.exitcode
    if p.is_alive():
        p.kill()
        p.join(10)
        log(f"[경고] 시간 초과로 중단: {script} {' '.join(args)}")
        rc = -1
    try:
        import fh_net
        st = json.load(open(stats_path))
        add_bytes(fh_net.total_bytes(st))
        _NET_ROUND["req"] += st["req"]
        _NET_ROUND["c304"] += st["c304"]
        _NET_ROUND["saved"] += st["saved"]
        os.remove(stats_path)
    except Exception:
        pass
    return rc or 0


_NET_ROUND = {"req": 0, "c304": 0, "saved": 0}


def overview_count():
    # tools/overview_count.py 와 같은 쿼리. 프로세스 안 띄우고 바로 읽음
    try:
        c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        n = c.execute("SELECT count(*) FROM digest_log WHERE scope='overview'").fetchone()[0]
        c.close()
        return n
    except Exception:
        return -1


# ---------------------------------------------------------------- 상태판

def _gh(method, path, **kw):
    import httpx
    h = {"Authorization": f"Bearer {GH_TOKEN}", "Accept": "application/vnd.github+json",
         "X-GitHub-Api-Version": "2022-11-28"}
    return httpx.request(method, f"https://api.github.com/repos/{GH_REPO}{path}",
                         headers=h, timeout=60, **kw)


BOT = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")
OWNER = ("programmerSon717", "73008892+programmerSon717@users.noreply.github.com")


def push_files(files, msg, who=BOT):
    """여러 파일을 커밋 하나로. 내용 같으면 커밋 안 함. 반환: 짧은 결과 문자열"""
    blobs = {}
    for attempt in range(3):
        r = _gh("GET", f"/git/ref/heads/{GH_BRANCH}")
        if r.status_code != 200:
            return f"ref HTTP {r.status_code}"
        head = r.json()["object"]["sha"]
        base_tree = _gh("GET", f"/git/commits/{head}").json()["tree"]["sha"]
        items = []
        for path, data in files.items():
            if path not in blobs:
                b = _gh("POST", "/git/blobs", json={"content": base64.b64encode(data).decode(),
                                                    "encoding": "base64"})
                if b.status_code != 201:
                    return f"blob HTTP {b.status_code}"
                blobs[path] = b.json()["sha"]
            items.append({"path": path, "mode": "100644", "type": "blob", "sha": blobs[path]})
        t = _gh("POST", "/git/trees", json={"base_tree": base_tree, "tree": items})
        if t.status_code != 201:
            return f"tree HTTP {t.status_code}"
        if t.json()["sha"] == base_tree:
            return "변경 없음"
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ident = {"name": who[0], "email": who[1], "date": now}
        c = _gh("POST", "/git/commits", json={"message": msg, "tree": t.json()["sha"],
                                              "parents": [head], "author": ident, "committer": ident})
        if c.status_code != 201:
            return f"commit HTTP {c.status_code}"
        u = _gh("PATCH", f"/git/refs/heads/{GH_BRANCH}", json={"sha": c.json()["sha"], "force": False})
        if u.status_code == 200:
            return f"{c.json()['sha'][:7]} ({len(files)}개)"
        # 그 사이 다른 커밋이 올라감. 다시 받아서 재시도
        time.sleep(2 + attempt * 3)
    return "ref 갱신 3회 실패"


def push_status(digest_done):
    if not GH_TOKEN:
        return
    if DRY and not STATUS_IN_DRY:
        return
    sp = os.path.join(ROOT, "docs", "status.json")
    if not os.path.exists(sp):
        log("[상태판] status.json 없음. 업로드 생략")
        return
    files = {}
    with open(sp, "rb") as f:
        files["docs/status.json"] = f.read()
    hp = os.path.join(ROOT, "docs", "handoff.json")
    if os.path.exists(hp):
        data = open(hp, "rb").read()
        h = hashlib.sha1(data).hexdigest()
        if STATE.get("handoff_sha") != h:
            files["docs/handoff.json"] = data
    now = time.time()
    hist = False
    if now - STATE.get("history_pushed", 0) >= HISTORY_EVERY and not save_mode():
        for path, local in (("docs/history.jsonl", os.path.join(STORAGE, "history.jsonl")),
                            ("docs/prefilter_audit.jsonl", os.environ["PREFILTER_AUDIT_FILE"])):
            if seeded(local) and os.path.exists(local):
                files[path] = open(local, "rb").read()
                hist = True
    # bot.yml 과 같은 메시지/작성자. 상태판 리듬 계산이 "발행 이력" 커밋 간격을 씀
    if digest_done:
        msg, who = f"digest: {datetime.datetime.now(KST):%m-%d %H}시 브리핑 [skip ci]", OWNER
    else:
        msg, who = "chore: 발행 이력 갱신 [skip ci]", BOT
    try:
        res = push_files(files, msg, who)
        log(f"[상태판] {GH_BRANCH} <- {res}")
        if res[0].isalnum() and "HTTP" not in res and "실패" not in res:
            if "docs/handoff.json" in files:
                STATE["handoff_sha"] = hashlib.sha1(files["docs/handoff.json"]).hexdigest()
            if hist:
                STATE["history_pushed"] = now
    except Exception as e:
        log(f"[경고] 상태판 업로드 실패: {type(e).__name__} {e}")


def snapshot_main():
    """python fadehost_run.py --snapshot. admin/snapshot.py 를 그대로 쓰되 git 없으면 API 로 채움"""
    sys.path.insert(0, ROOT)
    from admin import snapshot as s

    # FadeHost 에선 외부 명령(git, du) 안 띄움. 커밋 정보는 .git 파일 직접 읽기 + GitHub API
    s.sh = lambda *a, **k: ""
    git_ok = False
    if not git_ok:
        s._is_ancestor = lambda sha, head: False
        if GH_TOKEN:
            s.collect_git = _api_git
            s.collect_versions = _api_versions
        else:
            # 토큰 없이 커밋별 조회하면 비인증 60회/시간 금방 다 씀. 어차피 안 올라가니 비움
            s.collect_git = lambda: {"head": None, "remote_head": None, "dirty": False, "commits": []}
            s.collect_versions = lambda limit=25: []
    if GH_TOKEN:
        orig = s.get_json

        def get_json(url):
            # FadeHost IP 는 여러 앱이 같이 써서 비인증 60회/시간 금방 막힘
            try:
                import httpx
                r = httpx.get(url, headers={"Accept": "application/vnd.github+json",
                                            "Authorization": f"Bearer {GH_TOKEN}"}, timeout=20)
                r.raise_for_status()
                return r.json()
            except Exception:
                return orig(url)
        s.get_json = get_json
    # snapshot.main 은 --write 있을 때만 파일 씀
    sys.argv = [sys.argv[0], "--write"]
    s.main()
    # FadeHost 쪽 상태는 별도 키로. 기존 화면 키는 안 건드림
    p = os.path.join(ROOT, "docs", "status.json")
    snap = json.load(open(p, encoding="utf-8"))
    st = load_state()
    snap["fadehost"] = {
        "mode": os.environ.get("FH_MODE_NOW", "?"),
        "reason": os.environ.get("FH_MODE_REASON", ""),
        "db": DB, "git_local": git_ok,
        "resources": st.get("last_resources"),
        "backup": st.get("backup"),
        "deploy": deploy_info(),
    }
    # 상태판 head 는 실제로 도는 커밋으로
    if snap["fadehost"]["deploy"]["running"]:
        snap.setdefault("git", {})["head"] = snap["fadehost"]["deploy"]["running"]
    with open(p, "w", encoding="utf-8") as f:
        f.write(json.dumps(snap, ensure_ascii=False))


def _api_json(path, params=None):
    import httpx
    h = {"Accept": "application/vnd.github+json"}
    if GH_TOKEN:
        h["Authorization"] = f"Bearer {GH_TOKEN}"
    r = httpx.get(f"https://api.github.com/repos/{GH_REPO}{path}", params=params, headers=h, timeout=30)
    r.raise_for_status()
    return r.json()


def _kst(ts):
    return datetime.datetime.fromtimestamp(ts, KST).isoformat()


def _ts(iso):
    return int(datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp())


def _deployed_head():
    """fadehost 브랜치 최신 커밋 (배포됐다는 보장 없음)"""
    try:
        c = _api_json("/commits/fadehost")
        return {"sha": c["sha"][:7], "subject": c["commit"]["message"].splitlines()[0]}
    except Exception as e:
        return {"error": f"{type(e).__name__}"}


def local_head(root=ROOT):
    """지금 돌고 있는 코드의 커밋. git 명령 없이 .git 파일만 읽음. 못 읽으면 None"""
    try:
        g = os.path.join(root, ".git")
        if os.path.isfile(g):
            # worktree/submodule 은 .git 이 "gitdir: 경로" 파일
            g = open(g).read().split("gitdir:", 1)[1].strip()
            g = g if os.path.isabs(g) else os.path.join(root, g)
        head = open(os.path.join(g, "HEAD")).read().strip()
        if not head.startswith("ref:"):
            return head if re.fullmatch(r"[0-9a-f]{40}", head) else None
        ref = head.split(":", 1)[1].strip()
        common = g
        if os.path.exists(os.path.join(g, "commondir")):
            common = os.path.normpath(os.path.join(g, open(os.path.join(g, "commondir")).read().strip()))
        for d in (g, common):
            f = os.path.join(d, ref)
            if os.path.exists(f):
                return open(f).read().strip()
            pk = os.path.join(d, "packed-refs")
            if os.path.exists(pk):
                for line in open(pk):
                    parts = line.split()
                    if len(parts) == 2 and parts[1] == ref:
                        return parts[0]
    except Exception:
        pass
    return None


def deploy_info():
    branch = _deployed_head()
    local = local_head()
    info = {"running": local[:7] if local else None, "branch_head": branch.get("sha"),
            "branch_subject": branch.get("subject")}
    if local and branch.get("sha"):
        info["pending"] = not local.startswith(branch["sha"])
    else:
        info["pending"] = None
    if info["pending"]:
        info["note"] = ("fadehost 브랜치에 아직 안 돈 커밋 있음. FadeHost 앱 Overview 에서 Redeploy "
                        "(자동 배포가 안 됐거나 Roll back 으로 고정된 상태)")
    elif local is None:
        info["note"] = "실행 중 커밋 확인 불가 (.git 못 읽음). FadeHost Deploys 탭에서 확인"
    return info


def _api_git():
    try:
        data = _api_json("/commits", {"sha": "main", "per_page": 40})
    except Exception as e:
        return {"head": None, "remote_head": None, "dirty": False, "commits": [], "error": str(e)[:120]}
    commits = []
    for c in data:
        ts = _ts(c["commit"]["committer"]["date"])
        commits.append({"sha": c["sha"][:7], "ts": ts, "when": _kst(ts),
                        "subject": c["commit"]["message"].splitlines()[0]})
    dep = _deployed_head()
    return {"head": dep.get("sha"), "remote_head": commits[0]["sha"] if commits else None,
            "dirty": False, "commits": commits}


def _api_versions(limit=25):
    # 커밋 300개 목록이 회당 약 1MB. 3시간에 한 번만 새로 받고 나머진 저장본 재사용
    vp = os.path.join(STORAGE, "fh_versions.json")
    try:
        cached = json.load(open(vp))
        if time.time() - cached["at"] < int(os.environ.get("FH_VERSIONS_SEC", "10800")):
            return cached["versions"]
    except Exception:
        pass
    out = _api_versions_fetch(limit)
    if out:
        try:
            json.dump({"at": time.time(), "versions": out}, open(vp, "w"), ensure_ascii=False)
        except Exception:
            pass
    return out


def _api_versions_fetch(limit=25):
    from admin.snapshot import PRESERVED
    cache_p = os.path.join(STORAGE, "fh_commit_files.json")
    try:
        cache = json.load(open(cache_p))
    except Exception:
        cache = {}
    # 상태 커밋이 20분마다 쌓여서 100개면 하루 반치. 3쪽(300개)까지 봄
    data = []
    for page in (1, 2, 3):
        try:
            data += _api_json("/commits", {"sha": "main", "per_page": 100, "page": page})
        except Exception:
            break
    if not data:
        return []
    # 배포된 fadehost 커밋이 "Sync from main <sha>" 면 그 sha 가 현재 버전
    src = None
    subj = _deployed_head().get("subject", "")
    if subj.startswith("Sync from main "):
        src = subj.split()[3]
    out, seen_src = [], src is None
    for c in data:
        sha = c["sha"]
        subject = c["commit"]["message"].splitlines()[0]
        if src and sha.startswith(src):
            seen_src = True
        # 상태 커밋은 docs 만 바꿈. 파일 조회 안 하고 건너뜀
        if subject.startswith(("chore: 발행 이력", "digest:", "chore: 상태판")):
            continue
        if sha not in cache:
            try:
                cache[sha] = [f["filename"] for f in _api_json(f"/commits/{sha}").get("files", [])]
            except Exception:
                continue
        code = [f for f in cache[sha] if not f.startswith(PRESERVED)]
        if not code:
            continue
        ts = _ts(c["commit"]["committer"]["date"])
        body = c["commit"]["message"].split("\n", 1)[1] if "\n" in c["commit"]["message"] else ""
        note = next((l.strip() for l in body.splitlines() if l.strip()), "")
        out.append({"sha": sha, "short": sha[:7], "ts": ts, "when": _kst(ts), "subject": subject,
                    "note": note[:160], "files": code[:12], "file_count": len(code),
                    "revert": subject.startswith("revert:"),
                    "current": bool(src) and seen_src and not any(v["current"] for v in out)})
        if len(out) >= limit:
            break
    try:
        json.dump(cache, open(cache_p, "w"))
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- 백업

def backup():
    if not BACKUP_CHAT or len(BACKUP_PASS) < 12:
        return
    if DRY and not BACKUP_IN_DRY:
        return
    if save_mode():
        log("[백업] 트래픽 절약 모드라 건너뜀")
        return
    import httpx
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import fh_backup
    d = os.path.join(PERSIST, "backups")
    os.makedirs(d, exist_ok=True)
    stamp = datetime.datetime.now(KST).strftime("%Y%m%d-%H%M")
    out = os.path.join(d, f"botstate-{stamp}.fhb")
    res = {"at": stamp}
    try:
        ok, n, size = fh_backup.make(DB, out, BACKUP_PASS, workdir=d)
        res.update(integrity=ok, published=n, mb=round(size / 2**20, 1))
        for p in sorted(x for x in os.listdir(d) if x.endswith(".fhb"))[:-2]:
            os.remove(os.path.join(d, p))
        token = os.environ.get("BACKUP_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN", "")
        with open(out, "rb") as f:
            r = httpx.post(f"https://api.telegram.org/bot{token}/sendDocument",
                           data={"chat_id": BACKUP_CHAT,
                                 "caption": f"DB 백업 {stamp} 발행 {n}건 integrity={ok} (FHB1 암호화)"},
                           files={"document": (os.path.basename(out), f)}, timeout=300)
        res["sent"] = r.status_code
        log(f"[백업] {res['mb']}MB 발행 {n}건 integrity={ok} 전송 HTTP {r.status_code}")
    except Exception as e:
        # status.json 으로 공개 저장소에 나감. 토큰 섞이면 안 됨
        res["error"] = redact(f"{type(e).__name__} {e}")[:200]
        log(f"[경고] 백업 실패: {res['error']}")
    STATE["backup"] = res
    if res.get("sent") == 200:
        STATE["backup_at"] = time.time()
    save_state(STATE)


# ---------------------------------------------------------------- 루프

def level_now():
    try:
        collect_parent_bytes()
        return traffic_level()[0]
    except Exception:
        return 0


def full_round(rnd, late):
    decide_mode()
    lv = level_now()
    log(f"폴링 #{rnd}{' DRY-RUN' if DRY else ''}")
    for k in _NET_ROUND:
        _NET_ROUND[k] = 0
    t0 = time.time()
    if lv >= 3:
        log(f"[트래픽] {LEVEL_NAME[lv]} 단계라 전체 수집 건너뜀")
    elif lv == 2 and rnd % 2 == 0:
        log("[트래픽] 800MB 넘음. 전체 수집은 40분 주기로 (긴급/거래소 레인은 그대로)")
    else:
        run("main.py", "--once", timeout=900) and log("[경고] 폴링 실패, 다음 회차로")
    took = time.time() - t0

    digest_done = False
    # 매시 첫 회차만. bot.yml 과 같음. 브리핑은 DB 만 읽어서 트래픽 거의 없음
    if lv < 4 and datetime.datetime.now(KST).minute < 20:
        before = overview_count()
        run("main.py", "--digest", timeout=600) and log("[경고] 다이제스트 실패")
        digest_done = not DRY and overview_count() > before >= 0

    # 여기부터는 부가 기능. 어떤 예외도 발행 루프를 죽이면 안 됨
    try:
        log_resources({"late_sec": round(late), "mode": "dry" if DRY else "live", "full_sec": round(took),
                       "req": _NET_ROUND["req"], "not_modified": _NET_ROUND["c304"],
                       "saved_kb": _NET_ROUND["saved"] // 1024})
        os.environ["FH_MODE_NOW"] = "dry" if DRY else "live"
        os.environ["FH_MODE_REASON"] = DRY_REASON
        # 출력 버렸다가 상태판 조용히 멈춘 적 있음. 실패 사유는 남길 것
        if lv >= 1 and rnd % 3 and not digest_done:
            pass   # 700MB 넘으면 상태판은 1시간에 한 번
        else:
            run("snapshot", timeout=180) and log("[경고] 상태판 생성 실패")
            run("admin/build_docs.py", timeout=60) and log("[경고] 문서 갱신 실패")
            push_status(digest_done)
    except Exception as e:
        log(f"[경고] 상태판/자원 처리 실패, 발행은 계속: {type(e).__name__} {e}")

    now = time.time()
    # 실패해도 매 회차 25MB 씩 다시 만들지 않게 1시간 간격 재시도
    if now - STATE.get("backup_at", 0) >= BACKUP_EVERY and now - STATE.get("backup_try_at", 0) >= 3600:
        STATE["backup_try_at"] = now
        try:
            backup()
        except Exception as e:
            log(f"[경고] 백업 처리 실패, 발행은 계속: {type(e).__name__} {e}")


def urgent_slot(late_u):
    if level_now() >= 4:
        log("[트래픽] 수집 정지 단계라 긴급 레인 건너뜀 (09:00 KST 재개)")
        return
    log(f"긴급 레인{f' (지연 {late_u:.0f}s)' if late_u > 30 else ''}")
    run("main.py", "--urgent", timeout=280) and log("[경고] 긴급 레인 실패")
    # 거래소 공지는 전체 수집(20분) 기다리지 않고 5분마다. 304 면 요청당 1KB 안쪽
    if FAST_LANE:
        run("fast", timeout=120) and log("[경고] 거래소 레인 실패")


def main():
    prepare()
    log(f"시작 DB={DB} 폴링 {POLL}s 긴급 {URGENT}s {'DRY-RUN' if DRY else '실발행'}")
    try:
        before, after = _apply_sources()
        log(f"[소스] RSS {before} -> {after}개 (FadeHost 차단분 빼고 대체 공식 RSS 추가. FH_DROP_SOURCES / FH_EXTRA_SOURCES)")
    except Exception as e:
        log(f"[경고] 소스 목록 확인 실패: {type(e).__name__} {e}")
    if os.environ.get("FH_PROBE", "1") == "1" and not save_mode():
        run("tools/fh_probe.py", timeout=120) and log("[경고] 소스 점검 실패")

    base = time.time()
    rnd = 0
    while True:
        rnd += 1
        late = time.time() - base
        full_round(rnd, late)

        # 기준 시각에 맞춰 돌림. 실행 시간만큼 매 회차 밀리던 것 방지 (bot.yml 은 회당 2~3분씩 밀림)
        nxt = base + POLL
        if time.time() > nxt:
            log(f"[주기] 전체 수집이 {time.time() - base:.0f}s 걸려 다음 주기 넘김. 기준 재설정")
            nxt = time.time() + URGENT
        k = 1
        while True:
            slot = base + URGENT * k
            if slot > nxt:
                break
            now = time.time()
            if now > slot + URGENT:
                k += 1
                log("[주기] 긴급 레인 한 칸 밀려서 건너뜀")
                continue
            wait = slot - now
            if wait > 0:
                # 스윕 사이 빈 시간은 자료검색. 병행 테스트 중엔 getUpdates 가 GitHub 쪽과 뺏고 뺏겨서 (409) dry 면 생략
                if not DRY and wait > 20 and level_now() < 4:
                    run("main.py", "--answer", "--seconds", str(int(wait)), timeout=int(wait) + 120)
                rest = slot - time.time()
                if rest > 0:
                    time.sleep(rest)
            decide_mode()
            urgent_slot(time.time() - slot)
            k += 1
        base = nxt if nxt >= time.time() - URGENT else time.time()


if __name__ == "__main__":
    if "--snapshot" in sys.argv:
        snapshot_main()
    else:
        main()
