"""User accounts, server side sessions, saved plot history, password reset, 2FA, and audit logging."""
import json
import logging
import os
import secrets
import smtplib
import sqlite3
import threading
import time
import uuid
from email.message import EmailMessage

from security import (
    clean_text,
    generate_totp_secret,
    hash_password,
    normalize_email,
    sign_token,
    token_hash,
    totp_uri,
    validate_password,
    verify_password,
    verify_signed_token,
    verify_totp_code,
)

HERE = os.path.dirname(__file__)
SESSION_DAYS = 7
SESSION_IDLE_SECONDS = 86400
MAX_FAILED_LOGINS = 5
LOCKOUT_SECONDS = 300
RESET_TTL_SECONDS = 1800
VERIFY_TTL_SECONDS = 86400
MAX_SAVED_PER_USER = 100

_lock = threading.Lock()
_log = logging.getLogger("landscan.auth")
_DUMMY_HASH = hash_password("DummyTimingEqualizerPhrase")


def db_path() -> str:
    return os.environ.get("LANDSCAN_DB") or os.environ.get("LABELS_DB") or os.path.join(HERE, "landscan.db")


def _conn():
    c = sqlite3.connect(db_path(), timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    return c


def _cols(c, table: str) -> set:
    return {r["name"] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}


def init_db():
    """Create and migrate auth, session, token, saved report, and audit tables."""
    with _lock, _conn() as c:
        c.execute(
            """CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                email_verified INTEGER NOT NULL DEFAULT 0,
                totp_secret TEXT,
                totp_enabled INTEGER NOT NULL DEFAULT 0,
                failed_attempts INTEGER NOT NULL DEFAULT 0,
                locked_until REAL NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                last_login_at REAL
            )"""
        )
        u_cols = _cols(c, "users")
        if "email_verified" not in u_cols:
            c.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0")
        if "totp_secret" not in u_cols:
            c.execute("ALTER TABLE users ADD COLUMN totp_secret TEXT")
        if "totp_enabled" not in u_cols:
            c.execute("ALTER TABLE users ADD COLUMN totp_enabled INTEGER NOT NULL DEFAULT 0")

        c.execute(
            """CREATE TABLE IF NOT EXISTS sessions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                user_agent TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                last_seen_at REAL NOT NULL DEFAULT 0,
                expires_at REAL NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )"""
        )
        s_cols = _cols(c, "sessions")
        if "last_seen_at" not in s_cols:
            c.execute("ALTER TABLE sessions ADD COLUMN last_seen_at REAL NOT NULL DEFAULT 0")
            c.execute("UPDATE sessions SET last_seen_at=created_at WHERE last_seen_at=0")

        c.execute(
            """CREATE TABLE IF NOT EXISTS password_resets(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                used_at REAL,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS email_verifications(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                used_at REAL,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS saved_reports(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                public_id TEXT UNIQUE,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                lat REAL NOT NULL,
                lon REAL NOT NULL,
                radius REAL,
                polygon_json TEXT,
                area_m2 REAL NOT NULL,
                risk INTEGER NOT NULL,
                verdict TEXT NOT NULL,
                growth TEXT NOT NULL,
                summary_json TEXT NOT NULL,
                created_at REAL NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )"""
        )
        sr_cols = _cols(c, "saved_reports")
        if "public_id" not in sr_cols:
            c.execute("ALTER TABLE saved_reports ADD COLUMN public_id TEXT")
        for r in c.execute("SELECT id FROM saved_reports WHERE public_id IS NULL OR public_id=''").fetchall():
            c.execute("UPDATE saved_reports SET public_id=? WHERE id=?", (uuid.uuid4().hex, r["id"]))

        c.execute(
            """CREATE TABLE IF NOT EXISTS audit_logs(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                action TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                ip TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            )"""
        )
        c.execute("CREATE INDEX IF NOT EXISTS idx_sessions_exp ON sessions(expires_at)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_saved_user ON saved_reports(user_id, created_at DESC)")
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_saved_pub ON saved_reports(public_id)")


init_db()


def promote_admin_from_env():
    target = os.environ.get("LANDSCAN_ADMIN_EMAIL", "").strip().lower()
    if not target:
        return
    with _lock, _conn() as c:
        c.execute("UPDATE users SET role='admin' WHERE email=?", (target,))


def log_event(action: str, detail: str = "", user_id=None, ip: str = ""):
    init_db()
    act = clean_text(action, 60)
    det = clean_text(detail, 240, allow_empty=True)
    ip_s = clean_text(ip, 64, allow_empty=True)
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO audit_logs(user_id, action, detail, ip, created_at) VALUES(?,?,?,?,?)",
            (user_id, act, det, ip_s, time.time()),
        )
    _log.info(json.dumps({"event": act, "user_id": user_id, "ip": ip_s, "detail": det}))


def send_email(to_addr: str, subject: str, body: str) -> bool:
    """Send transactional email via SMTP when configured; returns False if unconfigured."""
    host = os.environ.get("SMTP_HOST", "").strip()
    if not host:
        return False
    port = int(os.environ.get("SMTP_PORT", "587") or 587)
    user = os.environ.get("SMTP_USER", "").strip()
    pw = os.environ.get("SMTP_PASSWORD", "").strip()
    sender = os.environ.get("SMTP_FROM", user or "no-reply@landscan.local").strip()
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        with smtplib.SMTP(host, port, timeout=10) as s:
            s.starttls()
            if user and pw:
                s.login(user, pw)
            s.send_message(msg)
        return True
    except Exception:
        _log.warning("SMTP delivery failed")
        return False


def _public_user(row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "email": row["email"],
        "role": row["role"],
        "email_verified": bool(row["email_verified"]),
        "totp_enabled": bool(row["totp_enabled"]),
        "created_at": row["created_at"],
    }


def create_user(name: str, email: str, password: str) -> dict:
    init_db()
    clean_name = clean_text(name, 60)
    if len(clean_name) < 2:
        raise ValueError("Please enter your name with at least 2 characters.")
    clean_email = normalize_email(email)
    validate_password(password)
    pw_hash = hash_password(password)
    now = time.time()
    role = "user"
    admin_env = os.environ.get("LANDSCAN_ADMIN_EMAIL", "").strip().lower()
    if admin_env and clean_email == admin_env:
        role = "admin"
    with _lock, _conn() as c:
        exists = c.execute("SELECT id FROM users WHERE email=?", (clean_email,)).fetchone()
        if exists:
            raise ValueError("Unable to create account with those details. Try signing in instead.")
        cur = c.execute(
            "INSERT INTO users(name, email, password_hash, role, email_verified, created_at) VALUES(?,?,?,?,0,?)",
            (clean_name, clean_email, pw_hash, role, now),
        )
        row = c.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone()
    return _public_user(row)


def create_guest_user() -> dict:
    init_db()
    uid = secrets.token_hex(6)
    now = time.time()
    pw_hash = hash_password(secrets.token_urlsafe(24))
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO users(name, email, password_hash, role, email_verified, created_at) VALUES(?,?,?,?,0,?)",
            ("Guest visitor", f"guest_{uid}@guest.landscan.local", pw_hash, "guest", now),
        )
        row = c.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone()
    return _public_user(row)


def authenticate_user(email: str, password: str, totp_code: str = None) -> dict:
    """Authenticate by email and password (+ TOTP if enabled) with constant response timing."""
    init_db()
    clean_email = normalize_email(email)
    if not isinstance(password, str) or not password:
        verify_password("invalid", _DUMMY_HASH)
        raise ValueError("Email or password is incorrect.")
    now = time.time()
    err_msg = None
    needs_totp = False
    fresh = None
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM users WHERE email=?", (clean_email,)).fetchone()
        if not row or row["role"] == "guest":
            verify_password(password, _DUMMY_HASH)
            err_msg = "Email or password is incorrect."
        elif row["locked_until"] and row["locked_until"] > now:
            verify_password(password, _DUMMY_HASH)
            mins = max(1, int((row["locked_until"] - now) // 60) + 1)
            err_msg = f"Too many failed attempts. Try again in {mins} minutes."
        elif not verify_password(password, row["password_hash"]):
            fails = row["failed_attempts"] + 1
            locked_until = now + LOCKOUT_SECONDS if fails >= MAX_FAILED_LOGINS else 0
            c.execute(
                "UPDATE users SET failed_attempts=?, locked_until=? WHERE id=?",
                (0 if locked_until else fails, locked_until, row["id"]),
            )
            err_msg = (
                "Too many failed attempts. Try again in 5 minutes."
                if locked_until
                else "Email or password is incorrect."
            )
        elif row["totp_enabled"]:
            if not totp_code:
                needs_totp = True
            elif not verify_totp_code(row["totp_secret"] or "", totp_code):
                err_msg = "Invalid 6 digit authenticator code."
            else:
                c.execute(
                    "UPDATE users SET failed_attempts=0, locked_until=0, last_login_at=? WHERE id=?",
                    (now, row["id"]),
                )
                fresh = c.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
        else:
            c.execute(
                "UPDATE users SET failed_attempts=0, locked_until=0, last_login_at=? WHERE id=?",
                (now, row["id"]),
            )
            fresh = c.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()

    if needs_totp:
        raise PermissionError("TOTP_REQUIRED")
    if err_msg:
        raise ValueError(err_msg)
    return _public_user(fresh)


def create_session(user_id: int, user_agent: str = "", old_cookie: str = None) -> str:
    """Create a server tracked session, rotating out any prior session cookie."""
    init_db()
    if old_cookie:
        revoke_session(old_cookie)
    raw = secrets.token_urlsafe(32)
    th = token_hash(raw)
    now = time.time()
    exp = now + SESSION_DAYS * 86400
    ua = clean_text(user_agent or "", 180, allow_empty=True)
    with _lock, _conn() as c:
        c.execute("DELETE FROM sessions WHERE expires_at < ? OR last_seen_at < ?", (now, now - SESSION_IDLE_SECONDS))
        c.execute(
            "INSERT INTO sessions(user_id, token_hash, user_agent, created_at, last_seen_at, expires_at) VALUES(?,?,?,?,?,?)",
            (user_id, th, ua, now, now, exp),
        )
    return sign_token(raw)


def get_session_user(cookie_val: str):
    """Validate cookie signature, absolute timeout, and idle timeout."""
    raw = verify_signed_token(cookie_val)
    if not raw:
        return None
    init_db()
    th = token_hash(raw)
    now = time.time()
    with _lock, _conn() as c:
        row = c.execute(
            """SELECT u.id, u.name, u.email, u.role, u.email_verified, u.totp_enabled, u.created_at,
                      s.id AS sid, s.last_seen_at, s.expires_at
               FROM sessions s
               JOIN users u ON u.id = s.user_id
               WHERE s.token_hash=?""",
            (th,),
        ).fetchone()
        if not row:
            return None
        if row["expires_at"] < now or (row["last_seen_at"] and now - row["last_seen_at"] > SESSION_IDLE_SECONDS):
            c.execute("DELETE FROM sessions WHERE id=?", (row["sid"],))
            return None
        if now - (row["last_seen_at"] or 0) > 60:
            c.execute("UPDATE sessions SET last_seen_at=? WHERE id=?", (now, row["sid"]))
    return _public_user(row)


def revoke_session(cookie_val: str):
    raw = verify_signed_token(cookie_val)
    if not raw:
        return
    init_db()
    with _lock, _conn() as c:
        c.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(raw),))


def revoke_all_user_sessions(user_id: int):
    init_db()
    with _lock, _conn() as c:
        c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


# ---------- email verification & password reset ----------

def create_email_verification(user_id: int):
    init_db()
    raw = secrets.token_urlsafe(32)
    now = time.time()
    with _lock, _conn() as c:
        c.execute("DELETE FROM email_verifications WHERE user_id=?", (user_id,))
        c.execute(
            "INSERT INTO email_verifications(user_id, token_hash, created_at, expires_at) VALUES(?,?,?,?)",
            (user_id, token_hash(raw), now, now + VERIFY_TTL_SECONDS),
        )
    return raw


def consume_email_verification(raw_token: str) -> bool:
    if not raw_token:
        return False
    init_db()
    now = time.time()
    th = token_hash(raw_token.strip())
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT * FROM email_verifications WHERE token_hash=? AND used_at IS NULL AND expires_at > ?",
            (th, now),
        ).fetchone()
        if not row:
            return False
        c.execute("UPDATE email_verifications SET used_at=? WHERE id=?", (now, row["id"]))
        c.execute("UPDATE users SET email_verified=1 WHERE id=?", (row["user_id"],))
    return True


def create_password_reset(email: str):
    """Create a 30 min single use reset token if the non guest user exists."""
    init_db()
    try:
        clean_email = normalize_email(email)
    except ValueError:
        return None, None
    raw = secrets.token_urlsafe(32)
    now = time.time()
    with _lock, _conn() as c:
        user = c.execute("SELECT id, email, role FROM users WHERE email=?", (clean_email,)).fetchone()
        if not user or user["role"] == "guest":
            return None, None
        c.execute("DELETE FROM password_resets WHERE user_id=?", (user["id"],))
        c.execute(
            "INSERT INTO password_resets(user_id, token_hash, created_at, expires_at) VALUES(?,?,?,?)",
            (user["id"], token_hash(raw), now, now + RESET_TTL_SECONDS),
        )
    return raw, {"id": user["id"], "email": user["email"]}


def consume_password_reset(raw_token: str, new_password: str) -> dict:
    if not raw_token:
        raise ValueError("Reset link is invalid or expired.")
    validate_password(new_password)
    pw_hash = hash_password(new_password)
    init_db()
    now = time.time()
    th = token_hash(raw_token.strip())
    uid = None
    email = None
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT pr.*, u.email FROM password_resets pr JOIN users u ON u.id=pr.user_id "
            "WHERE pr.token_hash=? AND pr.used_at IS NULL AND pr.expires_at > ?",
            (th, now),
        ).fetchone()
        if not row:
            raise ValueError("Reset link is invalid or expired.")
        uid = row["user_id"]
        email = row["email"]
        c.execute("UPDATE password_resets SET used_at=? WHERE id=?", (now, row["id"]))
        c.execute("UPDATE users SET password_hash=?, failed_attempts=0, locked_until=0 WHERE id=?", (pw_hash, uid))
        c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
    return {"id": uid, "email": email}


def change_password(user_id: int, current_password: str, new_password: str) -> str:
    validate_password(new_password)
    init_db()
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not row or not verify_password(current_password, row["password_hash"]):
            raise ValueError("Current password is incorrect.")
        pw_hash = hash_password(new_password)
        c.execute("UPDATE users SET password_hash=? WHERE id=?", (pw_hash, user_id))
        c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        return row["email"]


# ---------- TOTP 2FA ----------

def setup_totp(user_id: int) -> dict:
    init_db()
    sec = generate_totp_secret()
    with _lock, _conn() as c:
        row = c.execute("SELECT email FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            raise ValueError("Account not found.")
        c.execute("UPDATE users SET totp_secret=?, totp_enabled=0 WHERE id=?", (sec, user_id))
    return {"secret": sec, "uri": totp_uri(row["email"], sec)}


def enable_totp(user_id: int, code: str):
    init_db()
    with _lock, _conn() as c:
        row = c.execute("SELECT totp_secret FROM users WHERE id=?", (user_id,)).fetchone()
        if not row or not row["totp_secret"]:
            raise ValueError("Generate a setup key first.")
        if not verify_totp_code(row["totp_secret"], code):
            raise ValueError("Code did not match. Check your authenticator app time.")
        c.execute("UPDATE users SET totp_enabled=1 WHERE id=?", (user_id,))


def disable_totp(user_id: int, password: str):
    init_db()
    with _lock, _conn() as c:
        row = c.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            raise ValueError("Password is incorrect.")
        c.execute("UPDATE users SET totp_enabled=0, totp_secret=NULL WHERE id=?", (user_id,))


# ---------- saved reports scoped to user_id with UUIDv4 public_id ----------

def save_report(user_id: int, title: str, rep: dict) -> dict:
    init_db()
    clean_title = clean_text(title or "Saved plot", 80)
    poly_json = json.dumps(rep["polygon"]) if rep.get("polygon") else None
    summary = {
        "flags": rep.get("flags", [])[:12],
        "evidence": rep.get("evidence", {}),
        "timeline": rep.get("timeline", []),
        "steps": rep.get("steps", []),
        "demo": bool(rep.get("demo")),
    }
    now = time.time()
    pub_id = uuid.uuid4().hex
    with _lock, _conn() as c:
        count = c.execute("SELECT COUNT(*) FROM saved_reports WHERE user_id=?", (user_id,)).fetchone()[0]
        if count >= MAX_SAVED_PER_USER:
            c.execute(
                """DELETE FROM saved_reports WHERE id IN (
                    SELECT id FROM saved_reports WHERE user_id=? ORDER BY created_at ASC LIMIT ?
                )""",
                (user_id, count - MAX_SAVED_PER_USER + 1),
            )
        c.execute(
            """INSERT INTO saved_reports(
                public_id, user_id, title, lat, lon, radius, polygon_json, area_m2, risk, verdict, growth, summary_json, created_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                pub_id,
                user_id,
                clean_title,
                float(rep["lat"]),
                float(rep["lon"]),
                rep.get("radius"),
                poly_json,
                float(rep["area_m2"]),
                int(rep["risk"]),
                str(rep["verdict"]),
                str(rep["growth"]),
                json.dumps(summary),
                now,
            ),
        )
    return {"id": pub_id, "title": clean_title, "created_at": now}


def list_saved_reports(user_id: int) -> list:
    init_db()
    with _conn() as c:
        rows = c.execute(
            """SELECT public_id, title, lat, lon, radius, polygon_json, area_m2, risk, verdict, growth, created_at
               FROM saved_reports WHERE user_id=? ORDER BY created_at DESC LIMIT 100""",
            (user_id,),
        ).fetchall()
    return [
        {
            "id": r["public_id"],
            "title": r["title"],
            "lat": r["lat"],
            "lon": r["lon"],
            "radius": r["radius"],
            "polygon": json.loads(r["polygon_json"]) if r["polygon_json"] else None,
            "area_m2": r["area_m2"],
            "risk": r["risk"],
            "verdict": r["verdict"],
            "growth": r["growth"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


def get_saved_report(sid: str, user_id: int):
    init_db()
    with _conn() as c:
        r = c.execute(
            "SELECT * FROM saved_reports WHERE (public_id=? OR CAST(id AS TEXT)=?) AND user_id=?",
            (str(sid), str(sid), user_id),
        ).fetchone()
    if not r:
        return None
    summary = json.loads(r["summary_json"])
    return {
        "id": r["public_id"],
        "title": r["title"],
        "lat": r["lat"],
        "lon": r["lon"],
        "radius": r["radius"],
        "polygon": json.loads(r["polygon_json"]) if r["polygon_json"] else None,
        "area_m2": r["area_m2"],
        "risk": r["risk"],
        "verdict": r["verdict"],
        "growth": r["growth"],
        "created_at": r["created_at"],
        **summary,
    }


def delete_saved_report(sid: str, user_id: int) -> bool:
    init_db()
    with _lock, _conn() as c:
        cur = c.execute(
            "DELETE FROM saved_reports WHERE (public_id=? OR CAST(id AS TEXT)=?) AND user_id=?",
            (str(sid), str(sid), user_id),
        )
        return cur.rowcount > 0


def export_user_data(user_id: int) -> dict:
    init_db()
    with _conn() as c:
        u = c.execute("SELECT name, email, role, email_verified, totp_enabled, created_at FROM users WHERE id=?", (user_id,)).fetchone()
        labels = (
            [dict(r) for r in c.execute("SELECT public_id, lat, lon, label, created FROM labels WHERE user_id=?", (user_id,)).fetchall()]
            if _table_exists(c, "labels")
            else []
        )
    return {
        "account": dict(u) if u else None,
        "saved_plots": list_saved_reports(user_id),
        "labels": labels,
        "exported_at": time.time(),
    }


def delete_user_account(user_id: int, password: str):
    init_db()
    with _lock, _conn() as c:
        row = c.execute("SELECT password_hash, role FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            raise ValueError("Account not found.")
        if row["role"] != "guest" and not verify_password(password, row["password_hash"]):
            raise ValueError("Password is incorrect.")
        if _table_exists(c, "labels"):
            c.execute("DELETE FROM labels WHERE user_id=?", (user_id,))
        c.execute("DELETE FROM users WHERE id=?", (user_id,))


def admin_overview() -> dict:
    init_db()
    with _conn() as c:
        users_count = c.execute("SELECT COUNT(*) FROM users WHERE role<>'guest'").fetchone()[0]
        guests_count = c.execute("SELECT COUNT(*) FROM users WHERE role='guest'").fetchone()[0]
        saved_count = c.execute("SELECT COUNT(*) FROM saved_reports").fetchone()[0]
        labels_count = c.execute("SELECT COUNT(*) FROM labels").fetchone()[0] if _table_exists(c, "labels") else 0
        recent_users = [
            dict(r)
            for r in c.execute(
                "SELECT id, name, email, role, created_at, last_login_at FROM users ORDER BY id DESC LIMIT 20"
            ).fetchall()
        ]
        recent_logs = [
            dict(r)
            for r in c.execute(
                "SELECT id, user_id, action, detail, ip, created_at FROM audit_logs ORDER BY id DESC LIMIT 30"
            ).fetchall()
        ]
    return {
        "users": users_count,
        "guests": guests_count,
        "saved_reports": saved_count,
        "labels": labels_count,
        "recent_users": recent_users,
        "recent_logs": recent_logs,
    }


def _table_exists(c, name: str) -> bool:
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())
