"""FadeHost 상시 실행용. bot.yml 의 폴링 루프를 옮긴 것

  python fadehost_run.py

- 기본은 DRY-RUN. 실발행은 FH_LIVE=1 일 때만, 그것도 DB 가 /data/storage 에 있고 쓰기 될 때만
- DB 는 /data/storage 에 둠. /data/app 은 배포마다 레포 내용으로 초기화됨
- DB 없으면 안 뜸. 빈 DB 로 뜨면 최근 기사 전부 재발행됨
- 새 DB 는 /data/storage/incoming/botstate.sqlite3 에 올리고 재시작 (더 최신일 때만 교체, 기존 건 보관)
- git 커밋 안 함. 상태판은 GH_STATUS_TOKEN 있을 때 GitHub API 로 main 에 올림
"""
import base64
import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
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
TRAFFIC_WARN_MB = int(os.environ.get("FH_TRAFFIC_WARN_MB", "700"))
TRAFFIC_SAVE_MB = int(os.environ.get("FH_TRAFFIC_SAVE_MB", "850"))
# 850 절약만으론 1GB 못 막음 (수집/긴급은 계속 돎). 950 넘으면 긴급만, 990 넘으면 UTC 자정까지 멈춤
TRAFFIC_HARD_MB = int(os.environ.get("FH_TRAFFIC_HARD_MB", "950"))
TRAFFIC_STOP_MB = int(os.environ.get("FH_TRAFFIC_STOP_MB", "990"))
TRAFFIC_LIMIT_MB = int(os.environ.get("FH_TRAFFIC_LIMIT_MB", "1000"))
# 백업 전송은 실발행에서만. dry 에서 확인하려면 FH_BACKUP_IN_DRY=1
BACKUP_IN_DRY = os.environ.get("FH_BACKUP_IN_DRY") == "1"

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


# ---------------------------------------------------------------- 자원

def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except Exception:
        return None


def read_net():
    raw = _read("/proc/net/dev")
    if not raw:
        return None
    rx = tx = 0
    for line in raw.splitlines()[2:]:
        name, _, rest = line.partition(":")
        if name.strip() == "lo":
            continue
        f = rest.split()
        if len(f) >= 9:
            rx += int(f[0])
            tx += int(f[8])
    return rx, tx


def usage_today():
    """컨테이너 네트워크 카운터를 UTC 날짜별로 누적. 재시작으로 카운터 리셋돼도 이어 붙임"""
    cur = read_net()
    if cur is None:
        return None
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    u = STATE.setdefault("usage", {})
    if u.get("day") != day:
        u.update(day=day, rx=0, tx=0, extra=0, since=time.time())
    lrx, ltx = u.get("last_rx", 0), u.get("last_tx", 0)
    u["rx"] = u.get("rx", 0) + (cur[0] - lrx if cur[0] >= lrx else cur[0])
    u["tx"] = u.get("tx", 0) + (cur[1] - ltx if cur[1] >= ltx else cur[1])
    u["last_rx"], u["last_tx"] = cur
    return (u["rx"] + u["tx"] + u.get("extra", 0)) / 2**20


def resources():
    out = {"at": datetime.datetime.now(KST).isoformat(timespec="seconds")}
    mb = usage_today()
    if mb is not None:
        u = STATE["usage"]
        out.update(traffic_mb=round(mb, 1), rx_mb=round(u["rx"] / 2**20, 1), tx_mb=round(u["tx"] / 2**20, 1))
    cg = "/sys/fs/cgroup"
    for k, f in (("mem_mb", "memory.current"), ("mem_peak_mb", "memory.peak"), ("mem_max_mb", "memory.max")):
        v = _read(f"{cg}/{f}")
        if v and v.isdigit():
            out[k] = round(int(v) / 2**20, 1)
    stat = _read(f"{cg}/cpu.stat")
    if stat:
        d = dict(line.split() for line in stat.splitlines() if len(line.split()) == 2)
        out["cpu_sec"] = round(int(d.get("usage_usec", 0)) / 1e6, 1)
        out["throttled"] = int(d.get("nr_throttled", 0))
        out["throttled_sec"] = round(int(d.get("throttled_usec", 0)) / 1e6, 1)
    out["cpu_max"] = _read(f"{cg}/cpu.max")
    try:
        du = shutil.disk_usage(PERSIST)
        out["disk_used_mb"] = round(du.used / 2**20)
        out["db_mb"] = round(os.path.getsize(DB) / 2**20, 1)
    except Exception:
        pass
    return out


def traffic_level():
    """0 정상, 1 절약(백업/이력/점검 멈춤), 2 긴급만, 3 정지. (단계, 오늘MB, 예상MB)

    예상치 = 지금까지 / 측정 시간 x 남은 시간. 예상이 한도 90% 넘으면 미리 절약
    Files/SFTP 업로드, 배포 때 패키지 설치는 컨테이너 카운터에 안 잡힘. 그만큼 여유 둘 것
    """
    u = STATE.get("usage", {})
    total = (u.get("rx", 0) + u.get("tx", 0) + u.get("extra", 0)) / 2**20
    now = datetime.datetime.now(datetime.timezone.utc)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    start = max(day0, u.get("since", day0))
    hours = max((now.timestamp() - start) / 3600, 0.5)
    left = 24 - (now.timestamp() - day0) / 3600
    proj = total + total / hours * left
    if total >= TRAFFIC_STOP_MB:
        lv = 3
    elif total >= TRAFFIC_HARD_MB:
        lv = 2
    elif total >= TRAFFIC_SAVE_MB or proj >= TRAFFIC_LIMIT_MB * 0.9:
        lv = 1
    else:
        lv = 0
    return lv, round(total, 1), round(proj, 1)


def save_mode():
    return traffic_level()[0] >= 1


def add_uncounted(nbytes, why):
    """카운터에 안 잡히는 트래픽(Files 업로드, 배포 때 패키지 설치)을 오늘 사용량에 더함"""
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    u = STATE.setdefault("usage", {})
    if u.get("day") != day:
        u.update(day=day, rx=0, tx=0, since=time.time())
    u["extra"] = u.get("extra", 0) + int(nbytes)
    log(f"[트래픽] 카운터 밖 {nbytes / 2**20:.0f}MB 반영 ({why})")


def log_resources(extra=None):
    r = resources()
    if extra:
        r.update(extra)
    STATE["last_resources"] = r
    t = r.get("traffic_mb")
    warn = ""
    if t is not None:
        lv, _, proj = traffic_level()
        r["traffic_level"], r["traffic_proj_mb"] = lv, proj
        warn = f" 예상 {proj}MB"
        if lv == 3:
            warn += f" [정지] {TRAFFIC_STOP_MB}MB 넘음. UTC 자정(09:00 KST)까지 수집 멈춤"
        elif lv == 2:
            warn += f" [긴급만] {TRAFFIC_HARD_MB}MB 넘음. 전체 수집 멈추고 긴급 레인만"
        elif lv == 1:
            warn += f" [절약] 백업/이력 업로드/점검 멈춤"
        elif t >= TRAFFIC_WARN_MB:
            warn += f" [경고] 오늘 트래픽 {TRAFFIC_WARN_MB}MB 넘음"
    log(f"[자원] 트래픽 오늘 {t}MB (in {r.get('rx_mb')}/out {r.get('tx_mb')}) "
        f"메모리 {r.get('mem_mb')}/{r.get('mem_max_mb')}MB 최대 {r.get('mem_peak_mb')} "
        f"CPU 스로틀 {r.get('throttled')}회 {r.get('throttled_sec')}s "
        f"디스크 {r.get('disk_used_mb')}MB 지연 {r.get('late_sec', 0)}s{warn}")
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

def run(*args, timeout=None):
    """자식 출력은 한 줄씩 받아 토큰 가린 뒤 찍음 (봇 코드가 예외를 그대로 print 하는 곳 있음)"""
    import threading
    cmd = [sys.executable, *args] + (["--dry-run"] if DRY and args[0] == "main.py" else [])
    p = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace", bufsize=1)
    killed = []

    def _kill():
        killed.append(1)
        p.kill()
    timer = threading.Timer(timeout, _kill) if timeout else None
    if timer:
        timer.start()
    try:
        for line in p.stdout:
            sys.stdout.write(redact(line))
        sys.stdout.flush()
        rc = p.wait()
    finally:
        if timer:
            timer.cancel()
    if killed:
        log(f"[경고] 시간 초과로 중단: {' '.join(args)}")
        return -1
    return rc


def overview_count():
    try:
        out = subprocess.run([sys.executable, "tools/overview_count.py"], cwd=ROOT,
                             capture_output=True, text=True, timeout=30).stdout.strip()
        return int(out or 0)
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

    git_ok = bool(s.sh("git", "rev-parse", "--verify", "-q", "origin/main")) \
        and os.environ.get("FH_FORCE_API") != "1"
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
        usage_today()
        return traffic_level()[0]
    except Exception:
        return 0


def full_round(rnd, late):
    decide_mode()
    lv = level_now()
    log(f"폴링 #{rnd}{' DRY-RUN' if DRY else ''}")
    if lv >= 2:
        log(f"[트래픽] {'정지' if lv == 3 else '긴급만'} 단계라 전체 수집/브리핑 건너뜀")
    else:
        run("main.py", "--once", timeout=900) and log("[경고] 폴링 실패, 다음 회차로")

    digest_done = False
    # 매시 첫 회차만. bot.yml 과 같음
    if lv < 2 and datetime.datetime.now(KST).minute < 20:
        before = overview_count()
        run("main.py", "--digest", timeout=600) and log("[경고] 다이제스트 실패")
        digest_done = not DRY and overview_count() > before >= 0

    # 여기부터는 부가 기능. 어떤 예외도 발행 루프를 죽이면 안 됨
    try:
        log_resources({"late_sec": round(late), "mode": "dry" if DRY else "live"})
        os.environ["FH_MODE_NOW"] = "dry" if DRY else "live"
        os.environ["FH_MODE_REASON"] = DRY_REASON
        # 출력 버렸다가 상태판 조용히 멈춘 적 있음. 실패 사유는 남길 것
        run("fadehost_run.py", "--snapshot", timeout=180) and log("[경고] 상태판 생성 실패")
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


def main():
    prepare()
    log(f"시작 DB={DB} 폴링 {POLL}s 긴급 {URGENT}s {'DRY-RUN' if DRY else '실발행'}")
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
                if not DRY and wait > 20 and level_now() < 3:
                    run("main.py", "--answer", "--seconds", str(int(wait)), timeout=int(wait) + 120)
                rest = slot - time.time()
                if rest > 0:
                    time.sleep(rest)
            decide_mode()
            late_u = time.time() - slot
            if level_now() >= 3:
                log("[트래픽] 정지 단계라 긴급 레인 건너뜀")
            else:
                log(f"긴급 레인{f' (지연 {late_u:.0f}s)' if late_u > 30 else ''}")
                run("main.py", "--urgent", timeout=280) and log("[경고] 긴급 레인 실패")
            k += 1
        base = nxt if nxt >= time.time() - URGENT else time.time()


if __name__ == "__main__":
    if "--snapshot" in sys.argv:
        snapshot_main()
    else:
        main()
