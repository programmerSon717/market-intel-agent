"""DB 암호화 백업/복구 (FadeHost 무료 플랜엔 백업 없음)

  python tools/fh_backup.py make    <db> <out.fhb>
  python tools/fh_backup.py restore <in.fhb> <out.sqlite3>
  python tools/fh_backup.py check   <in.fhb>

- 암호는 FH_BACKUP_PASSPHRASE 환경변수, 없으면 입력 받음. 잃어버리면 복구 불가
- 형식: FHB1 + salt + (길이, nonce, AES-256-GCM 조각) 반복. 조각 순서/끝 표시를 AAD 에 넣어서 잘린 파일도 실패로 잡힘
- cryptography 는 google-auth 가 이미 끌고 옴. requirements 따로 안 늘림
"""
import gzip
import getpass
import hashlib
import os
import shutil
import sqlite3
import struct
import sys
import tempfile

MAGIC = b"FHB1"
CHUNK = 1 << 20
# scrypt n=2^15, r=8 -> 메모리 32MB. 무료 256MB 에서 이 이상 올리지 말 것
N, R, P = 1 << 15, 8, 1


def _key(passphrase, salt):
    return hashlib.scrypt(passphrase.encode(), salt=salt, n=N, r=R, p=P,
                          maxmem=64 * 1024 * 1024, dklen=32)


def _passphrase(confirm=False):
    p = os.environ.get("FH_BACKUP_PASSPHRASE", "")
    if p:
        return p
    p = getpass.getpass("백업 암호: ")
    if confirm and p != getpass.getpass("한 번 더: "):
        sys.exit("암호 불일치")
    return p


def encrypt_file(src, dst, passphrase):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if len(passphrase) < 12:
        raise ValueError("암호 12자 이상")
    salt = os.urandom(16)
    aes = AESGCM(_key(passphrase, salt))
    size = os.path.getsize(src)
    with open(src, "rb") as f, open(dst, "wb") as out:
        out.write(MAGIC + salt)
        idx, done = 0, 0
        while True:
            buf = f.read(CHUNK)
            done += len(buf)
            last = done >= size
            nonce = os.urandom(12)
            ct = aes.encrypt(nonce, buf, struct.pack(">IB", idx, last))
            out.write(struct.pack(">I", len(ct)) + nonce + ct)
            idx += 1
            if last:
                break


def decrypt_file(src, dst, passphrase):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    with open(src, "rb") as f, open(dst, "wb") as out:
        head = f.read(20)
        if head[:4] != MAGIC:
            raise ValueError("FHB1 백업 파일 아님")
        aes = AESGCM(_key(passphrase, head[4:20]))
        idx = 0
        while True:
            raw = f.read(4)
            if len(raw) < 4:
                raise ValueError("파일 잘림 (끝 조각 없음)")
            n = struct.unpack(">I", raw)[0]
            nonce, ct = f.read(12), f.read(n)
            if len(ct) < n:
                raise ValueError("파일 잘림")
            # 마지막 조각 여부를 모르니 둘 다 시도. 틀린 쪽은 InvalidTag
            for last in (False, True):
                try:
                    out.write(aes.decrypt(nonce, ct, struct.pack(">IB", idx, last)))
                    break
                except Exception:
                    if last:
                        raise ValueError(f"복호화 실패 (조각 {idx}). 암호가 틀렸거나 손상")
            idx += 1
            if last:
                if f.read(1):
                    raise ValueError("끝 조각 뒤에 데이터 남음")
                return


def db_summary(path):
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    ok = c.execute("PRAGMA integrity_check").fetchone()[0]
    n, last = c.execute("SELECT count(*), max(published_at) FROM published").fetchone()
    c.close()
    return ok, n or 0, last or 0


def make(db, out, passphrase, workdir=None):
    """sqlite backup API 로 뜨고 gzip 후 암호화. (integrity, 발행 건수, 크기) 반환"""
    workdir = workdir or os.path.dirname(os.path.abspath(out))
    snap = tempfile.mktemp(dir=workdir, suffix=".sqlite3")
    gz = snap + ".gz"
    try:
        src, dst = sqlite3.connect(db), sqlite3.connect(snap)
        src.backup(dst)
        src.close(), dst.close()
        ok, n, _ = db_summary(snap)
        if ok != "ok":
            raise ValueError(f"원본 사본 integrity={ok}")
        with open(snap, "rb") as f, gzip.open(gz, "wb", compresslevel=6) as g:
            shutil.copyfileobj(f, g, CHUNK)
        os.remove(snap)
        encrypt_file(gz, out + ".tmp", passphrase)
        os.replace(out + ".tmp", out)
        return ok, n, os.path.getsize(out)
    finally:
        for p in (snap, gz, out + ".tmp"):
            if os.path.exists(p):
                os.remove(p)


def restore(src, out, passphrase):
    if os.path.exists(out):
        raise FileExistsError(f"{out} 이미 있음. 덮어쓰지 않음")
    gz = out + ".gz.tmp"
    try:
        decrypt_file(src, gz, passphrase)
        with gzip.open(gz, "rb") as g, open(out + ".tmp", "wb") as f:
            shutil.copyfileobj(g, f, CHUNK)
        ok, n, last = db_summary(out + ".tmp")
        if ok != "ok":
            raise ValueError(f"복구본 integrity={ok}")
        os.replace(out + ".tmp", out)
        return ok, n, last
    finally:
        for p in (gz, out + ".tmp"):
            if os.path.exists(p):
                os.remove(p)


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    cmd = sys.argv[1]
    if cmd == "make" and len(sys.argv) == 4:
        ok, n, size = make(sys.argv[2], sys.argv[3], _passphrase(confirm=True))
        print(f"백업 완료 integrity={ok} 발행 {n}건 {size / 2**20:.1f}MB")
    elif cmd == "restore" and len(sys.argv) == 4:
        import datetime
        ok, n, last = restore(sys.argv[2], sys.argv[3], _passphrase())
        when = datetime.datetime.fromtimestamp(last).strftime("%m-%d %H:%M") if last else "-"
        print(f"복구 완료 integrity={ok} 발행 {n}건 마지막 발행 {when}")
    elif cmd == "check" and len(sys.argv) == 3:
        with tempfile.TemporaryDirectory() as d:
            ok, n, _ = restore(sys.argv[2], os.path.join(d, "x.sqlite3"), _passphrase())
        print(f"정상 integrity={ok} 발행 {n}건")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
