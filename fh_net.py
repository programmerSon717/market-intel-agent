"""FadeHost 용 httpx 전송 계층 보조. fadehost_run.py 가 자식 프로세스 시작 때 install() 함

- 조건부 GET: 전에 ETag/Last-Modified 받은 URL 은 If-None-Match/If-Modified-Since 붙여 보냄
  304 오면 저장해 둔 본문으로 200 응답을 만들어 돌려줌. 수집 코드 입장에선 내용이 같음
- 바이트 집계: 앱이 보내고 받은 양을 직접 셈 (실제 전송량 num_bytes_downloaded 기준)
  호스트/컨테이너 지표 파일은 안 읽음 (FadeHost 런타임 검사에서 FLAGGED, 2026-12-21)
- 인증 헤더 있는 요청, 텔레그램/Gemini/GitHub API 는 캐시 안 함
"""
import hashlib
import json
import os
import threading
import time

import httpx

# 요청마다 TLS/TCP/헤더 오버헤드 추정치. 실측 아님. FadeHost 화면과 비교해서 조정할 것
OVERHEAD_PER_REQ = int(os.environ.get("FH_NET_OVERHEAD_BYTES", "3000"))
NO_CACHE_HOSTS = ("api.telegram.org", "generativelanguage.googleapis.com", "api.github.com",
                  "raw.githubusercontent.com", "googleapis.com")

_lock = threading.Lock()
STATS = {"req": 0, "down": 0, "up": 0, "c304": 0, "saved": 0}
_cache_dir = None


def _key(url):
    return hashlib.sha1(url.encode()).hexdigest()


def _cacheable(request):
    if request.method != "GET":
        return False
    if "authorization" in request.headers:
        return False
    host = request.url.host or ""
    return not any(host == h or host.endswith("." + h) for h in NO_CACHE_HOSTS)


def _load(url):
    try:
        p = os.path.join(_cache_dir, _key(url))
        with open(p + ".json") as f:
            meta = json.load(f)
        with open(p + ".body", "rb") as f:
            return meta, f.read()
    except Exception:
        return None, None


def _save(url, resp, body):
    etag, lm = resp.headers.get("etag"), resp.headers.get("last-modified")
    if not (etag or lm) or len(body) > 3 * 2**20:
        return
    try:
        p = os.path.join(_cache_dir, _key(url))
        keep = {k: v for k, v in resp.headers.items()
                if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")}
        with open(p + ".body.tmp", "wb") as f:
            f.write(body)
        with open(p + ".json.tmp", "w") as f:
            json.dump({"url": url, "etag": etag, "lm": lm, "headers": keep, "at": time.time()}, f)
        os.replace(p + ".body.tmp", p + ".body")
        os.replace(p + ".json.tmp", p + ".json")
    except Exception:
        pass


def _count(request, resp, saved=0):
    up = len(request.content or b"") + len(str(request.url)) + sum(len(k) + len(v) + 4 for k, v in request.headers.raw)
    with _lock:
        STATS["req"] += 1
        STATS["down"] += resp.num_bytes_downloaded + sum(len(k) + len(v) + 4 for k, v in resp.headers.raw)
        STATS["up"] += up
        if saved:
            STATS["c304"] += 1
            STATS["saved"] += saved


def _prepare(request):
    meta, body = (None, None)
    if _cache_dir and _cacheable(request):
        meta, body = _load(str(request.url))
        if meta and body is not None:
            if meta.get("etag") and "if-none-match" not in request.headers:
                request.headers["If-None-Match"] = meta["etag"]
            if meta.get("lm") and "if-modified-since" not in request.headers:
                request.headers["If-Modified-Since"] = meta["lm"]
    return meta, body


def _finish(request, resp, meta, body):
    if resp.status_code == 304 and meta is not None:
        _count(request, resp, saved=len(body))
        # 수집 코드는 200 + 본문을 기대함. 저장본으로 같은 응답을 만들어 줌
        return httpx.Response(200, headers=meta.get("headers") or {}, content=body,
                              request=request, extensions=resp.extensions)
    _count(request, resp)
    if _cache_dir and resp.status_code == 200 and _cacheable(request):
        _save(str(request.url), resp, resp.content)
    return resp


def install(cache_dir=None):
    global _cache_dir
    if getattr(httpx, "_fh_installed", False):
        return
    _cache_dir = cache_dir
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)
    a_send, s_send = httpx.AsyncClient.send, httpx.Client.send

    async def asend(self, request, **kw):
        meta, body = _prepare(request)
        resp = await a_send(self, request, **kw)
        if kw.get("stream"):
            _count(request, resp)
            return resp
        await resp.aread()
        return _finish(request, resp, meta, body)

    def ssend(self, request, **kw):
        meta, body = _prepare(request)
        resp = s_send(self, request, **kw)
        if kw.get("stream"):
            _count(request, resp)
            return resp
        resp.read()
        return _finish(request, resp, meta, body)

    httpx.AsyncClient.send, httpx.Client.send = asend, ssend
    httpx._fh_installed = True


def total_bytes(stats=None):
    s = stats or STATS
    return s["down"] + s["up"] + s["req"] * OVERHEAD_PER_REQ
