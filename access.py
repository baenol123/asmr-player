# -*- coding: utf-8 -*-
"""같은 Wi-Fi 의 다른 사람이 서버를 쓰지 못하게 하는 접속 코드.

PC 자신(localhost)은 코드 없이 들어오고, 폰은 처음 한 번만 `?t=코드` 가 붙은 주소로 들어오면
쿠키가 남아 그다음부터는 그냥 열린다. 환경변수 ASMR_AUTH=0 이면 예전처럼 아무나 들어온다.
"""
import hmac
import os
import secrets
from pathlib import Path

COOKIE = "asmr_token"
COOKIE_MAX_AGE = 400 * 86400   # 브라우저가 허용하는 최대치에 가깝게 — 폰에서 다시 입력할 일이 거의 없게
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"   # 폰에서 옮겨 적기 쉽게 헷갈리는 글자(0/o, 1/l/i)는 뺀다
TOKEN_LENGTH = 10
LOCAL_ADDRS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]"}
# 브라우저가 쿠키 없이 받아 가는 것들. 작품 정보가 없는 파일만 둔다
OPEN_PATHS = {"/manifest.json", "/static/icon.svg"}


def enabled():
    return os.environ.get("ASMR_AUTH", "1") != "0"


def new_token():
    return "".join(secrets.choice(ALPHABET) for _ in range(TOKEN_LENGTH))


def load_token(path):
    """환경변수 ASMR_TOKEN → 저장해 둔 코드 → 새로 만든 코드 순. 서버를 다시 켜도 같은 코드를 쓴다."""
    env = os.environ.get("ASMR_TOKEN", "").strip()
    if env:
        return env
    path = Path(path)
    try:
        saved = path.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    except OSError:
        pass
    token = new_token()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token, encoding="utf-8")
    return token


def host_name(host):
    """'localhost:8974' → 'localhost', '[::1]:8974' → '[::1]'."""
    host = (host or "").strip().lower()
    if host.startswith("["):
        return host[:host.find("]") + 1] if "]" in host else host
    return host.split(":", 1)[0]


def same(given, token):
    return bool(given) and hmac.compare_digest(given.strip().encode(), token.encode())


def check(token, path, remote_addr, host, query_token=None, cookie_token=None):
    """(들여보낼지, 쿠키를 새로 심을지).

    PC 에서 localhost 로 열 때만 코드 없이 통과시킨다. 주소(Host)까지 보는 이유는, 다른 사이트가
    DNS 를 127.0.0.1 로 돌려 PC 브라우저를 통해 들어오는 경우(DNS 리바인딩)를 막기 위해서다."""
    if path in OPEN_PATHS:
        return True, False
    if remote_addr in LOCAL_ADDRS and host_name(host) in LOCAL_HOSTS:
        return True, False
    if same(query_token, token):
        return True, True
    if same(cookie_token, token):
        return True, False
    return False, False


DENIED_HTML = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>접속 코드가 필요해요</title>
<style>
 body{font-family:system-ui,sans-serif;background:#111;color:#eee;display:flex;min-height:100vh;
      align-items:center;justify-content:center;margin:0}
 form{display:flex;flex-direction:column;gap:12px;width:min(320px,90vw)}
 input,button{font-size:18px;padding:12px;border-radius:10px;border:1px solid #444}
 input{background:#222;color:#eee}
 button{background:#6c5ce7;color:#fff;border:0}
 p{margin:0;color:#aaa;line-height:1.5}
</style></head>
<body><form method="get" action="/">
<p>서버 창에 표시된 <b>접속 코드</b>를 입력하세요.</p>
<input name="t" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="접속 코드" required>
<button>들어가기</button>
</form></body></html>
"""
