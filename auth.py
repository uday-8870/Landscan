"""User accounts, server side sessions, saved plot history, and audit logging."""
import json
import os
import secrets
import sqlite3
import threading
import time

from security import (
    clean_text,
    hash_password,
    normalize_email,
    sign_token,
    token_hash,
    validate_password,
    verify_password,
    verify_signed_token,
)

HERE = os.path.dirname(__file__)
SESSION_DAYS = 7
MAX_FAILED_LOGINS = 5
LOCKOUT_SECONDS = 300
MAX_SAVED_PER_USER = 100

_lock = threading.Lock()


def db_path() -> str:
    return os.environ.get("LANDSCAN_DB") or os.environ.get("LABELS_DB") or os.path.join(HERE, "landscan.db")


def _conn():
    c = sqlite3.connect(db_path(), timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    return c


def init_db():
    """Create auth, session, saved report, and audit tables if missing."""
    with _lock, _conn() as c:
        c.execute(
            """CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                failed_attempts INTEGER NOT NULL DEFAULT 0,
                locked_until REAL NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                last_login_at REAL
            )"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS sessions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                user_agent TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS saved_reports(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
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


init_db()


def promote_admin_from_env():
    """Promote an existing account matching LANDSCAN_ADMIN_EMAIL to admin."""
    target = os.environ.get("LANDSCAN_ADMIN_EMAIL", "").strip().lower()
    if not target:
        return
    with _lock, _conn() as c:
        c.execute("UPDATE users SET role='admin' WHERE email=?", (target,))


def log_event(action: str, detail: str = "", user_id=None, ip: str = ""):
    init_db()
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO audit_logs(user_id, action, detail, ip, created_at) VALUES(?,?,?,?,?)",
            (user_id, clean_text(action, 60), clean_text(detail, 240, allow_empty=True), clean_text(ip, 64, allow_empty=True), time.time()),
        )


def _public_user(row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "email": row["email"],
        "role": row["role"],
        "created_at": row["created_at"],
    }


def create_user(name: str, email: str, password: str) -> dict:
    """Create a standard user account. Role is always forced to user."""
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
            raise ValueError("An account with this email already exists.")
        cur = c.execute(
            "INSERT INTO users(name, email, password_hash, role, created_at) VALUES(?,?,?,?,?)",
            (clean_name, clean_email, pw_hash, role, now),
        )
        row = c.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone()
    return _public_user(row)


def create_guest_user() -> dict:
    """Create an isolated temporary guest account with standard non admin privileges."""
    init_db()
    uid = secrets.token_hex(6)
    now = time.time()
    pw_hash = hash_password(secrets.token_urlsafe(24))
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO users(name, email, password_hash, role, created_at) VALUES(?,?,?,?,?)",
            ("Guest visitor", f"guest_{uid}@guest.landscan.local", pw_hash, "guest", now),
        )
        row = c.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone()
    return _public_user(row)


def authenticate_user(email: str, password: str) -> dict:
    """Authenticate by email and password with brute force lockout."""
    init_db()
    clean_email = normalize_email(email)
    if not isinstance(password, str) or not password:
        raise ValueError("Incorrect email or password.")
    now = time.time()
    err_msg = None
    fresh = None
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM users WHERE email=?", (clean_email,)).fetchone()
        if not row or row["role"] == "guest":
            # Perform dummy scrypt check to equalize timing.
            verify_password(password, hash_password("DummyTimingCheck123"))
            err_msg = "Incorrect email or password."
        elif row["locked_until"] and row["locked_until"] > now:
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
                "Too many failed attempts. Account paused for 5 minutes."
                if locked_until
                else "Incorrect email or password."
            )
        else:
            c.execute(
                "UPDATE users SET failed_attempts=0, locked_until=0, last_login_at=? WHERE id=?",
                (now, row["id"]),
            )
            fresh = c.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone()
    if err_msg:
        raise ValueError(err_msg)
    return _public_user(fresh)


def create_session(user_id: int, user_agent: str = "") -> str:
    """Create a server tracked session and return the signed cookie value."""
    init_db()
    raw = secrets.token_urlsafe(32)
    th = token_hash(raw)
    now = time.time()
    exp = now + SESSION_DAYS * 86400
    ua = clean_text(user_agent or "", 180, allow_empty=True)
    with _lock, _conn() as c:
        c.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        c.execute(
            "INSERT INTO sessions(user_id, token_hash, user_agent, created_at, expires_at) VALUES(?,?,?,?,?)",
            (user_id, th, ua, now, exp),
        )
    return sign_token(raw)


def get_session_user(cookie_val: str):
    """Validate cookie signature and active DB session. Return user dict or None."""
    raw = verify_signed_token(cookie_val)
    if not raw:
        return None
    init_db()
    th = token_hash(raw)
    now = time.time()
    with _conn() as c:
        row = c.execute(
            """SELECT u.id, u.name, u.email, u.role, u.created_at, s.expires_at
               FROM sessions s
               JOIN users u ON u.id = s.user_id
               WHERE s.token_hash=?""",
            (th,),
        ).fetchone()
    if not row or row["expires_at"] < now:
        return None
    return {
        "id": row["id"],
        "name": row["name"],
        "email": row["email"],
        "role": row["role"],
        "created_at": row["created_at"],
    }


def revoke_session(cookie_val: str):
    raw = verify_signed_token(cookie_val)
    if not raw:
        return
    init_db()
    with _lock, _conn() as c:
        c.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(raw),))


# ---------- saved reports scoped to user_id ----------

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
    with _lock, _conn() as c:
        count = c.execute("SELECT COUNT(*) FROM saved_reports WHERE user_id=?", (user_id,)).fetchone()[0]
        if count >= MAX_SAVED_PER_USER:
            c.execute(
                """DELETE FROM saved_reports WHERE id IN (
                    SELECT id FROM saved_reports WHERE user_id=? ORDER BY created_at ASC LIMIT ?
                )""",
                (user_id, count - MAX_SAVED_PER_USER + 1),
            )
        cur = c.execute(
            """INSERT INTO saved_reports(
                user_id, title, lat, lon, radius, polygon_json, area_m2, risk, verdict, growth, summary_json, created_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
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
        sid = cur.lastrowid
    return {"id": sid, "title": clean_title, "created_at": now}


def list_saved_reports(user_id: int) -> list:
    init_db()
    with _conn() as c:
        rows = c.execute(
            """SELECT id, title, lat, lon, radius, polygon_json, area_m2, risk, verdict, growth, created_at
               FROM saved_reports WHERE user_id=? ORDER BY created_at DESC LIMIT 100""",
            (user_id,),
        ).fetchall()
    out = []
    for r in rows:
        out.append({
            "id": r["id"],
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
        })
    return out


def get_saved_report(sid: int, user_id: int):
    init_db()
    with _conn() as c:
        r = c.execute(
            "SELECT * FROM saved_reports WHERE id=? AND user_id=?",
            (sid, user_id),
        ).fetchone()
    if not r:
        return None
    summary = json.loads(r["summary_json"])
    return {
        "id": r["id"],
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


def delete_saved_report(sid: int, user_id: int) -> bool:
    init_db()
    with _lock, _conn() as c:
        cur = c.execute("DELETE FROM saved_reports WHERE id=? AND user_id=?", (sid, user_id))
        return cur.rowcount > 0


# ---------- admin queries ----------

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
