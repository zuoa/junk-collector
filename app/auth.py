"""Lightweight admin authentication for /admin and /api/admin/* endpoints.

- Password source priority:
  1. Environment variable `BINLOG_ADMIN_PASSWORD` (recommended for production)
  2. Salted PBKDF2-HMAC-SHA256 hash stored locally in `data/admin.json` (0600)
     On first boot without env var, a random 16-char password is generated and
     written to `data/admin_password.txt` (0600).
- Sessions use HMAC-SHA256 signed HttpOnly cookies (no external dependencies).
"""

import hashlib
import hmac
import json
import os
import secrets
import time
from collections import defaultdict
from pathlib import Path
from typing import Optional

from fastapi import HTTPException, Request, Response

from app.config import DATA_DIR

ADMIN_CONFIG_PATH = DATA_DIR / "admin.json"
ADMIN_INITIAL_PW_PATH = DATA_DIR / "admin_password.txt"
SESSION_COOKIE_NAME = "binlog_admin_session"
SESSION_TTL_SECONDS = 7 * 86400
PBKDF2_ITERATIONS = 200_000

# Simple per-IP login brute-force protection: max 8 failures per 5 minutes
_failed_logins: dict[str, list[float]] = defaultdict(list)
_RATE_WINDOW = 300.0
_MAX_FAILS = 8


def _hash_password(password: str, salt_hex: Optional[str] = None) -> tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return salt.hex(), dk.hex()


def _write_secure_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def ensure_admin_config() -> dict:
    """Load or initialize admin.json (signing secret + password hash)."""
    if ADMIN_CONFIG_PATH.exists():
        try:
            cfg = json.loads(ADMIN_CONFIG_PATH.read_text(encoding="utf-8"))
            if cfg.get("secret_key") and cfg.get("pw_salt") and cfg.get("pw_hash"):
                return cfg
        except Exception:
            pass

    initial_pw = os.environ.get("BINLOG_ADMIN_PASSWORD", "").strip()
    generated = False
    if not initial_pw:
        initial_pw = secrets.token_urlsafe(12)
        generated = True

    salt_hex, hash_hex = _hash_password(initial_pw)
    cfg = {
        "secret_key": secrets.token_hex(32),
        "pw_salt": salt_hex,
        "pw_hash": hash_hex,
        "updated_ts": int(time.time()),
    }
    _write_secure_file(ADMIN_CONFIG_PATH, json.dumps(cfg, indent=2))

    if generated:
        _write_secure_file(
            ADMIN_INITIAL_PW_PATH,
            f"BINLOG 后台初始管理员密码: {initial_pw}\n"
            f"管理后台地址: /admin\n"
            f"建议登录后在后台修改密码，或通过环境变量 BINLOG_ADMIN_PASSWORD 配置后删除此文件。\n",
        )
    return cfg


def is_env_password_active() -> bool:
    return bool(os.environ.get("BINLOG_ADMIN_PASSWORD", "").strip())


def verify_password(password: str) -> bool:
    if not password:
        return False
    env_pw = os.environ.get("BINLOG_ADMIN_PASSWORD", "").strip()
    if env_pw:
        return hmac.compare_digest(password.encode("utf-8"), env_pw.encode("utf-8"))
    cfg = ensure_admin_config()
    _, candidate_hash = _hash_password(password, cfg["pw_salt"])
    return hmac.compare_digest(candidate_hash, cfg["pw_hash"])


def update_password(new_password: str) -> None:
    if len(new_password) < 6:
        raise ValueError("新密码长度至少为 6 位")
    cfg = ensure_admin_config()
    salt_hex, hash_hex = _hash_password(new_password)
    cfg["pw_salt"] = salt_hex
    cfg["pw_hash"] = hash_hex
    # Rotate signing key on password change to invalidate older sessions
    cfg["secret_key"] = secrets.token_hex(32)
    cfg["updated_ts"] = int(time.time())
    _write_secure_file(ADMIN_CONFIG_PATH, json.dumps(cfg, indent=2))
    # Remove plaintext bootstrap file once user sets their own password
    if ADMIN_INITIAL_PW_PATH.exists():
        try:
            ADMIN_INITIAL_PW_PATH.unlink()
        except OSError:
            pass


def _sign_token(payload: str, secret_key: str) -> str:
    return hmac.new(secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def create_session_token() -> str:
    cfg = ensure_admin_config()
    exp = int(time.time()) + SESSION_TTL_SECONDS
    nonce = secrets.token_hex(8)
    payload = f"{exp}.{nonce}"
    sig = _sign_token(payload, cfg["secret_key"])
    return f"{payload}.{sig}"


def verify_session_token(token: str) -> bool:
    if not token or token.count(".") != 2:
        return False
    exp_s, nonce, sig = token.split(".")
    if not exp_s.isdigit():
        return False
    if int(exp_s) < int(time.time()):
        return False
    cfg = ensure_admin_config()
    expected = _sign_token(f"{exp_s}.{nonce}", cfg["secret_key"])
    return hmac.compare_digest(sig, expected)


def is_admin_request(request: Request) -> bool:
    token = request.cookies.get(SESSION_COOKIE_NAME, "")
    return verify_session_token(token)


def require_admin(request: Request) -> None:
    if not is_admin_request(request):
        raise HTTPException(status_code=401, detail="需要管理员登录，请先访问 /admin")


def set_session_cookie(response: Response, request: Request) -> None:
    token = create_session_token()
    is_https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")


def check_login_rate_limit(client_ip: str) -> None:
    now = time.time()
    hist = [t for t in _failed_logins[client_ip] if now - t < _RATE_WINDOW]
    _failed_logins[client_ip] = hist
    if len(hist) >= _MAX_FAILS:
        raise HTTPException(status_code=429, detail="登录失败次数过多，请 5 分钟后再试")


def record_login_failure(client_ip: str) -> None:
    _failed_logins[client_ip].append(time.time())


def clear_login_failures(client_ip: str) -> None:
    _failed_logins.pop(client_ip, None)
