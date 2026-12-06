"""Security utilities: password hashing, signed sessions, rate limiting, and input checks."""
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from urllib.parse import urlparse

HERE = os.path.dirname(__file__)
SECRET_FILE = os.path.join(HERE, ".session_secret")

EMAIL_RE = re.compile(r"^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}$")
CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")

_secret_lock = threading.Lock()
_cached_secret = None


def get_secret() -> bytes:
    """Return signing secret from env or a local gitignored key file."""
    global _cached_secret
    env_val = os.environ.get("SESSION_SECRET", "").strip()
    if env_val:
        return env_val.encode("utf-8")
    with _secret_lock:
        if _cached_secret:
            return _cached_secret
        if os.path.exists(SECRET_FILE):
            with open(SECRET_FILE, "r", encoding="utf-8") as f:
                val = f.read().strip()
                if len(val) >= 32:
                    _cached_secret = val.encode("utf-8")
                    return _cached_secret
        val = secrets.token_hex(32)
        try:
            fd = os.open(SECRET_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(val)
        except OSError:
            pass
        _cached_secret = val.encode("utf-8")
        return _cached_secret


def hash_password(password: str) -> str:
    """Hash a password using scrypt with a random 16 byte salt."""
    salt = secrets.token_bytes(16)
    n, r, p = 16384, 8, 1
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${n}${r}${p}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Verify a password in constant time."""
    try:
        alg, n_s, r_s, p_s, salt_hex, dk_hex = stored.split("$")
        if alg != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(dk_hex)
        got = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
            dklen=len(expected),
        )
        return hmac.compare_digest(got, expected)
    except Exception:
        return False


def validate_password(password: str) -> str:
    """Check password rules and return the validated password or raise ValueError."""
    if not isinstance(password, str):
        raise ValueError("Password must be text.")
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    if len(password) > 128:
        raise ValueError("Password must be 128 characters or fewer.")
    if not any(c.isalpha() for c in password) or not any(c.isdigit() for c in password):
        raise ValueError("Password must include at least one letter and one number.")
    return password


def normalize_email(email: str) -> str:
    """Normalize and validate an email address."""
    if not isinstance(email, str):
        raise ValueError("Email address is required.")
    val = clean_text(email, 254).lower()
    if not val or not EMAIL_RE.match(val):
        raise ValueError("Enter a valid email address.")
    return val


def clean_text(text: str, max_len: int = 80, allow_empty: bool = False) -> str:
    """Strip control characters, collapse whitespace, and cap length."""
    if text is None:
        if allow_empty:
            return ""
        raise ValueError("Text value is required.")
    s = CTRL_RE.sub(" ", str(text)).strip()
    s = " ".join(s.split())
    if not s and not allow_empty:
        raise ValueError("This field cannot be empty.")
    return s[:max_len]


def safe_next(target: str, default: str = "/app") -> str:
    """Prevent open redirect by allowing only local single slash paths."""
    if not target or not isinstance(target, str):
        return default
    t = CTRL_RE.sub("", target).strip()
    if not t.startswith("/") or t.startswith("//") or t.startswith("/\\"):
        return default
    parsed = urlparse(t)
    if parsed.scheme or parsed.netloc:
        return default
    return t


def sign_token(raw_token: str) -> str:
    """Create HMAC signed cookie payload from a random session token."""
    sig = hmac.new(get_secret(), raw_token.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{raw_token}.{sig}"


def verify_signed_token(cookie_val: str):
    """Verify HMAC cookie payload and return raw token or None."""
    if not cookie_val or "." not in cookie_val:
        return None
    raw_token, sig = cookie_val.rsplit(".", 1)
    if not raw_token or not sig:
        return None
    expected = hmac.new(get_secret(), raw_token.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    return raw_token


def token_hash(raw_token: str) -> str:
    """Hash a session token before storing in SQLite."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def client_ip(request) -> str:
    """Determine client IP safely, preferring the proxy appended address over spoofable leftmost entries."""
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd:
        parts = [p.strip() for p in fwd.split(",") if p.strip()]
        if parts:
            return parts[-1][:64]
    real_ip = request.headers.get("x-real-ip", "").strip()
    if real_ip:
        return real_ip[:64]
    return request.client.host if request.client else "unknown"


class RateLimiter:
    """Thread safe sliding window rate limiter."""

    def __init__(self):
        self._lock = threading.Lock()
        self._hits = defaultdict(deque)

    def check(self, bucket: str, key: str, limit: int, window_sec: int):
        now = time.time()
        cutoff = now - window_sec
        full_key = f"{bucket}:{key}"
        with self._lock:
            q = self._hits[full_key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                retry = max(1, int(q[0] + window_sec - now) + 1)
                return False, retry
            q.append(now)
            if len(self._hits) > 5000:
                stale = [k for k, dq in self._hits.items() if not dq or dq[-1] <= cutoff]
                for k in stale[:1000]:
                    self._hits.pop(k, None)
            return True, 0


LIMITER = RateLimiter()
