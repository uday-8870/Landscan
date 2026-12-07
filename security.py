"""Security utilities: Argon2id hashing, TOTP 2FA, signed sessions, CSRF, rate limiting, and upload checks."""
import base64
import hashlib
import hmac
import io
import os
import re
import secrets
import struct
import threading
import time
import zipfile
from collections import defaultdict, deque
from urllib.parse import urlparse

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError

HERE = os.path.dirname(__file__)
SECRET_FILE = os.path.join(HERE, ".session_secret")

EMAIL_RE = re.compile(r"^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,}$")
CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")

_PH = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2, hash_len=32, salt_len=16)

COMMON_PASSWORDS = frozenset({
    "1234567890", "12345678901", "0123456789", "9876543210", "password12", "password123",
    "password1234", "qwerty1234", "qwertyuiop", "abcdefghij", "letmein123", "welcome123",
    "admin12345", "administrator", "iloveyou12", "sunshine12", "princess12", "football12",
    "charlie123", "donald1234", "monkey1234", "dragon1234", "baseball12", "master1234",
    "michael123", "shadow1234", "ashley1234", "1111111111", "0000000000", "2222222222",
    "passw0rd12", "p@ssword12", "changeme12", "trustno123", "hyderabad1", "hyderabad12",
    "telangana1", "landscan12", "landscan123", "india12345", "password@1", "welcome@12",
})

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
    """Hash a password with Argon2id."""
    return _PH.hash(password)


def verify_password(password: str, stored: str) -> bool:
    """Verify Argon2id or legacy scrypt password hash in constant time."""
    try:
        if stored.startswith("$argon2"):
            return _PH.verify(stored, password)
        if stored.startswith("scrypt$"):
            _, n_s, r_s, p_s, salt_hex, dk_hex = stored.split("$")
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
    except (VerifyMismatchError, InvalidHashError, ValueError):
        return False
    return False


def validate_password(password: str) -> str:
    """Enforce min 10 chars and block common passwords without composition gimmicks."""
    if not isinstance(password, str):
        raise ValueError("Password must be text.")
    if len(password) < 10:
        raise ValueError("Use at least 10 characters for your password.")
    if len(password) > 128:
        raise ValueError("Password must be 128 characters or fewer.")
    low = password.strip().lower()
    if low in COMMON_PASSWORDS or len(set(low)) < 4:
        raise ValueError("That password is too common or repetitive. Choose a longer phrase.")
    return password


def normalize_email(email: str) -> str:
    if not isinstance(email, str):
        raise ValueError("Email address is required.")
    val = clean_text(email, 254).lower()
    if not val or not EMAIL_RE.match(val):
        raise ValueError("Enter a valid email address.")
    return val


def clean_text(text: str, max_len: int = 80, allow_empty: bool = False) -> str:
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
    sig = hmac.new(get_secret(), raw_token.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{raw_token}.{sig}"


def verify_signed_token(cookie_val: str):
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
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


# ---------- TOTP 2FA (RFC 6238) ----------

def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _totp_at(secret_b32: str, counter: int) -> str:
    pad = "=" * ((8 - len(secret_b32) % 8) % 8)
    key = base64.b32decode(secret_b32.upper() + pad, casefold=True)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[off:off + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def verify_totp_code(secret_b32: str, code: str) -> bool:
    if not secret_b32 or not isinstance(code, str):
        return False
    clean = re.sub(r"\s+", "", code)
    if not re.match(r"^\d{6}$", clean):
        return False
    step = int(time.time() // 30)
    return any(hmac.compare_digest(_totp_at(secret_b32, step + d), clean) for d in (-1, 0, 1))


def totp_uri(email: str, secret_b32: str) -> str:
    from urllib.parse import quote
    lbl = quote(f"LandScan:{email}")
    return f"otpauth://totp/{lbl}?secret={secret_b32}&issuer=LandScan&digits=6&period=30"


# ---------- client IP & sliding rate limiter ----------

def client_ip(request) -> str:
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
    """Thread safe sliding window rate limiter with exponential backoff support."""

    def __init__(self):
        self._lock = threading.Lock()
        self._hits = defaultdict(deque)
        self._penalties = {}

    def check(self, bucket: str, key: str, limit: int, window_sec: int, backoff: bool = False):
        now = time.time()
        cutoff = now - window_sec
        full_key = f"{bucket}:{key}"
        with self._lock:
            pen = self._penalties.get(full_key)
            if pen and pen[1] > now:
                return False, max(1, int(pen[1] - now) + 1)
            q = self._hits[full_key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                if backoff:
                    strikes = (pen[0] + 1) if pen else 1
                    cool = min(900, 15 * (2 ** min(strikes - 1, 6)))
                    self._penalties[full_key] = (strikes, now + cool)
                    return False, cool
                retry = max(1, int(q[0] + window_sec - now) + 1)
                return False, retry
            q.append(now)
            if len(self._hits) > 5000:
                stale = [k for k, dq in self._hits.items() if not dq or dq[-1] <= cutoff]
                for k in stale[:1000]:
                    self._hits.pop(k, None)
            return True, 0


LIMITER = RateLimiter()


# ---------- Zipped Shapefile (.zip) safe parser ----------

MAX_ZIP_MEMBERS = 20
MAX_ZIP_UNCOMPRESSED = 10 * 1024 * 1024


def parse_shapefile_zip(raw_bytes: bytes) -> list:
    """Safely parse the first Polygon ring from a zipped ESRI Shapefile without writing to disk."""
    if not raw_bytes.startswith(b"PK\x03\x04"):
        raise ValueError("File is not a valid ZIP archive.")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile:
        raise ValueError("Corrupted ZIP archive.")

    infos = zf.infolist()
    if len(infos) > MAX_ZIP_MEMBERS:
        raise ValueError("ZIP archive contains too many files.")
    total_uncompressed = 0
    shp_info = None
    for info in infos:
        name = info.filename.replace("\\", "/")
        if name.startswith("/") or ".." in name.split("/"):
            raise ValueError("Unsafe file path inside ZIP archive.")
        total_uncompressed += max(0, info.file_size)
        if total_uncompressed > MAX_ZIP_UNCOMPRESSED:
            raise ValueError("ZIP archive expands past the 10 MB limit.")
        if name.lower().endswith(".shp") and not info.is_dir() and shp_info is None:
            shp_info = info

    if shp_info is None:
        raise ValueError("No .shp file found inside the ZIP archive.")

    data = zf.read(shp_info)
    if len(data) < 100 or struct.unpack(">I", data[0:4])[0] != 9994:
        raise ValueError("Invalid Shapefile header.")

    pos = 100
    while pos + 8 <= len(data):
        rec_len_words = struct.unpack(">I", data[pos + 4:pos + 8])[0]
        rec_bytes = rec_len_words * 2
        rec_start = pos + 8
        rec_end = rec_start + rec_bytes
        if rec_end > len(data):
            break
        rec = data[rec_start:rec_end]
        if len(rec) >= 4:
            shape_type = struct.unpack("<I", rec[0:4])[0]
            if shape_type in (5, 15, 25) and len(rec) >= 44:
                num_parts, num_points = struct.unpack("<II", rec[36:44])
                if num_parts >= 1 and num_points >= 3 and num_points <= 5000:
                    parts_end = 44 + 4 * num_parts
                    pts_end = parts_end + 16 * num_points
                    if pts_end <= len(rec):
                        parts = struct.unpack(f"<{num_parts}I", rec[44:parts_end])
                        first_start = parts[0]
                        first_end = parts[1] if num_parts > 1 else num_points
                        ring = []
                        for idx in range(first_start, min(first_end, num_points)):
                            off = parts_end + idx * 16
                            x, y = struct.unpack("<dd", rec[off:off + 16])
                            ring.append([x, y])
                        if len(ring) >= 3:
                            return ring
        pos = rec_end
    raise ValueError("No WGS84 polygon geometry found in Shapefile.")
