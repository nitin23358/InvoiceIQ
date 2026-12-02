"""Authentication (JWT bearer), password hashing (scrypt) and role-based access control."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import User

ROLES = ["viewer", "ap_clerk", "ap_manager", "admin"]
PERMISSIONS = {
    "read": {"viewer", "ap_clerk", "ap_manager", "admin"},
    "upload": {"ap_clerk", "ap_manager", "admin"},
    "review": {"ap_clerk", "ap_manager", "admin"},
    "approve": {"ap_clerk", "ap_manager", "admin"},  # within limits; overrides need approve_exception
    "approve_exception": {"ap_manager", "admin"},
    "approve_high_value": {"ap_manager", "admin"},
    "send_comms": {"ap_manager", "admin"},
    "manage_master_data": {"ap_manager", "admin"},
    "manage_rules": {"admin"},
    "demo_admin": {"admin"},
}


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_b64, dk_b64 = stored.split("$")
        salt, dk = base64.b64decode(salt_b64), base64.b64decode(dk_b64)
        cand = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=len(dk))
        return hmac.compare_digest(cand, dk)
    except Exception:
        return False


def create_token(user: User) -> str:
    s = get_settings()
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user.id), "email": user.email, "role": user.role, "iat": now,
               "exp": now + timedelta(minutes=s.jwt_ttl_minutes)}
    return jwt.encode(payload, s.jwt_secret, algorithm="HS256")


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, get_settings().jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token") from exc


_URL_TOKEN_ROUTES = re.compile(r"/api/(?:runs/\d+/stream|invoices/\d+/(?:document|pages/\d+\.png))")
_bearer = HTTPBearer(auto_error=False)


def current_user(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
                 db: Session = Depends(get_db)) -> User:
    token = creds.credentials if creds else None
    # EventSource / <img> / <iframe> cannot set headers: ?token= is accepted on streaming and file routes only
    if token is None and request.method == "GET" and _URL_TOKEN_ROUTES.fullmatch(request.url.path):
        token = request.query_params.get("token")
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication required")
    data = decode_token(token)
    user = db.get(User, int(data["sub"]))
    if user is None or not user.active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "User not found or inactive")
    return user


def require(permission: str):
    def dep(user: User = Depends(current_user)) -> User:
        if user.role not in PERMISSIONS[permission]:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Your role ({user.role}) does not allow: {permission}")
        return user

    return dep


def can(user: User, permission: str) -> bool:
    return user.role in PERMISSIONS[permission]


class RateLimiter:
    """Simple in-process sliding-window limiter (per key). Replace with Redis for multi-instance."""

    def __init__(self):
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def check(self, key: str, limit: int, window_s: float = 60.0):
        now = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and now - q[0] > window_s:
                q.popleft()
            if len(q) >= limit:
                raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests - please slow down")
            q.append(now)


limiter = RateLimiter()
