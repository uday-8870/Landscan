"""FastAPI server for LandScan. Run: uvicorn app:app --reload"""
import base64
import hashlib
import json
import logging
import os
import secrets
import threading
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from typing import List, Optional
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

import auth
import ee_data
import hyderabad
import logic
import model
import pdf
from ee_batch import feature_from_raw
from security import (
    LIMITER,
    clean_text,
    client_ip,
    parse_shapefile_zip,
    safe_next,
    sign_token,
    verify_signed_token,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("landscan")

app = FastAPI(title="LandScan", docs_url=None, redoc_url=None, openapi_url=None)
HERE = os.path.dirname(__file__)
SESSION_COOKIE = "landscan_session"
CSRF_COOKIE = "landscan_csrf"
MAX_UPLOAD_BYTES = 5 * 1024 * 1024

auth.promote_admin_from_env()

allowed_origins = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "").split(",") if o.strip()]
if allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type", "X-CSRF-Token"],
    )


class TTL:
    """Thread safe LRU cache with expiry to avoid repeat Earth Engine round trips."""

    def __init__(self, size=256, ttl=3600):
        self.d, self.size, self.ttl, self.lock = OrderedDict(), size, ttl, threading.Lock()

    def get(self, k):
        with self.lock:
            v = self.d.get(k)
            if not v or time.time() - v[0] > self.ttl:
                self.d.pop(k, None)
                return None
            self.d.move_to_end(k)
            return v[1]

    def put(self, k, val):
        with self.lock:
            self.d[k] = (time.time(), val)
            self.d.move_to_end(k)
            while len(self.d) > self.size:
                self.d.popitem(last=False)


RAW, THUMBS = TTL(256, 3600), TTL(64, 3600)


def _is_https(request: Request) -> bool:
    return request.headers.get("x-forwarded-proto", "").lower() == "https" or request.url.scheme == "https"


def _set_csrf_cookie(resp: Response, request: Request, val: str = None) -> str:
    token = val or sign_token(secrets.token_urlsafe(24))
    resp.set_cookie(
        key=CSRF_COOKIE,
        value=token,
        max_age=auth.SESSION_DAYS * 86400,
        httponly=False,
        samesite="lax",
        secure=_is_https(request),
        path="/",
    )
    return token


# ---------- middleware: security headers + CSRF protection ----------

@app.middleware("http")
async def security_middleware(request: Request, call_next):
    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        sec_fetch = request.headers.get("sec-fetch-site", "").lower()
        if sec_fetch == "cross-site":
            return JSONResponse({"detail": "Cross site requests are not allowed."}, status_code=403)
        origin = request.headers.get("origin")
        host = request.headers.get("host", "")
        if origin and host:
            if urlparse(origin).netloc.lower() != host.lower():
                return JSONResponse({"detail": "Request origin does not match this site."}, status_code=403)

        has_session = bool(request.cookies.get(SESSION_COOKIE))
        csrf_cookie = request.cookies.get(CSRF_COOKIE)
        csrf_header = request.headers.get("x-csrf-token", "")
        if has_session or csrf_cookie:
            if not csrf_cookie or not csrf_header or not secrets.compare_digest(csrf_cookie, csrf_header):
                return JSONResponse({"detail": "Missing or invalid CSRF token. Refresh the page and try again."}, status_code=403)
            if not verify_signed_token(csrf_cookie):
                return JSONResponse({"detail": "Invalid CSRF token."}, status_code=403)

    resp = await call_next(request)
    if _is_https(request):
        resp.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains; preload"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(self)"
    resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "font-src 'self'; "
        "img-src 'self' data: blob: https://server.arcgisonline.com https://tile.openstreetmap.org https://*.tile.openstreetmap.org; "
        "connect-src 'self' https://nominatim.openstreetmap.org; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    )
    path = request.url.path
    if path.startswith("/api/") or path in ("/app", "/admin", "/login", "/signup", "/forgot-password", "/reset-password"):
        resp.headers["Cache-Control"] = "no-store"
    elif path.startswith("/static/") and path.endswith((".css", ".js")):
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"

    # Ensure browser HTML pages receive a fresh double-submit CSRF cookie if absent
    if request.method == "GET" and path in ("/", "/login", "/signup", "/forgot-password", "/reset-password", "/app", "/admin"):
        if not request.cookies.get(CSRF_COOKIE) or not verify_signed_token(request.cookies.get(CSRF_COOKIE, "")):
            _set_csrf_cookie(resp, request)
    return resp


# ---------- schemas ----------

class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SignupIn(StrictModel):
    name: str = Field(..., min_length=2, max_length=60)
    email: str = Field(..., min_length=5, max_length=254)
    password: str = Field(..., min_length=10, max_length=128)


class LoginIn(StrictModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=128)
    totp_code: Optional[str] = Field(None, max_length=10)
    next: Optional[str] = None


class ForgotIn(StrictModel):
    email: str = Field(..., min_length=5, max_length=254)


class ResetIn(StrictModel):
    token: str = Field(..., min_length=16, max_length=128)
    password: str = Field(..., min_length=10, max_length=128)


class ChangePwIn(StrictModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=10, max_length=128)


class TotpCodeIn(StrictModel):
    code: str = Field(..., min_length=6, max_length=10)


class PasswordConfirmIn(StrictModel):
    password: str = Field("", max_length=128)


class PlotIn(StrictModel):
    lat: Optional[float] = Field(None, ge=-90, le=90)
    lon: Optional[float] = Field(None, ge=-180, le=180)
    radius: float = Field(100, ge=20, le=1000)
    polygon: Optional[List[List[float]]] = None


class SavePlotIn(StrictModel):
    title: str = Field(..., min_length=1, max_length=80)
    rid: str = Field(..., min_length=6, max_length=32)


class LabelIn(StrictModel):
    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)
    label: str = Field(..., min_length=2, max_length=40)


class LabelUpdate(StrictModel):
    label: str = Field(..., min_length=2, max_length=40)


class BoundaryIn(StrictModel):
    filename: str = Field(..., min_length=1, max_length=160)
    content: Optional[str] = Field(None, max_length=MAX_UPLOAD_BYTES)
    content_b64: Optional[str] = Field(None, max_length=7 * 1024 * 1024)


# ---------- auth & rate helpers ----------

def rate_check(bucket: str, key: str, limit: int, window_sec: int, backoff: bool = False):
    ok, retry = LIMITER.check(bucket, key, limit, window_sec, backoff=backoff)
    if not ok:
        raise HTTPException(
            status_code=429,
            detail=f"Too many requests. Please wait {retry} seconds and try again.",
            headers={"Retry-After": str(retry)},
        )


def optional_user(request: Request):
    cookie = request.cookies.get(SESSION_COOKIE)
    if not cookie:
        return None
    return auth.get_session_user(cookie)


def require_user(request: Request):
    user = optional_user(request)
    if not user:
        raise HTTPException(401, "Please sign in to continue.")
    return user


def require_admin(user=Depends(require_user)):
    if user["role"] != "admin":
        raise HTTPException(403, "Admin access is required for this action.")
    return user


def _set_session_cookie(resp: Response, request: Request, cookie_val: str):
    resp.set_cookie(
        key=SESSION_COOKIE,
        value=cookie_val,
        max_age=auth.SESSION_DAYS * 86400,
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
        path="/",
    )
    _set_csrf_cookie(resp, request)


# ---------- plot & report helpers ----------

def spec_of(p: PlotIn):
    try:
        return ee_data.norm_spec(p.lat, p.lon, p.radius, p.polygon)
    except (ValueError, TypeError, IndexError) as e:
        raise HTTPException(422, str(e))


def rid_of(spec, owner_id: int):
    payload = f"{owner_id}:{ee_data.spec_key(spec)}"
    return hashlib.sha1(payload.encode()).hexdigest()[:16]


def get_raw(spec, owner_id: int):
    rid = rid_of(spec, owner_id)
    hit = RAW.get(rid)
    if hit is None:
        hit = {"spec": spec, "raw": ee_data.fetch(spec), "owner_id": owner_id}
        RAW.put(rid, hit)
    return rid, hit


def make_report(spec, owner_id: int):
    rid, hit = get_raw(spec, owner_id)
    raw = hit["raw"]
    rep = logic.build(raw)
    rep = model.apply(rep, model.predict(feature_from_raw(raw)))
    rep = hyderabad.apply(rep, hyderabad.check(spec))
    rep["rid"] = rid
    return rep


def safe(fn, *a):
    try:
        return fn(*a)
    except HTTPException:
        raise
    except Exception:
        log.exception("Internal server error")
        raise HTTPException(500, "Something went wrong while running this check. Please try again.")


# ---------- public & page routes ----------

@app.api_route("/health", methods=["GET", "HEAD"])
def health():
    return {"status": "ok", "ee_ready": ee_data.ee_ready()}


@app.get("/.well-known/security.txt")
def security_txt():
    return PlainTextResponse(
        "Contact: https://github.com/uday-8870/Landscan/security\n"
        "Preferred-Languages: en\n"
        "Canonical: https://landscan.onrender.com/.well-known/security.txt\n"
    )


@app.api_route("/", methods=["GET", "HEAD"])
def landing():
    return FileResponse(os.path.join(HERE, "static", "landing.html"))


@app.get("/login")
def login_page(request: Request, next: str = "/app"):
    if optional_user(request):
        return RedirectResponse(safe_next(next, "/app"), status_code=302)
    return FileResponse(os.path.join(HERE, "static", "login.html"))


@app.get("/signup")
def signup_page(request: Request):
    if optional_user(request):
        return RedirectResponse("/app", status_code=302)
    return FileResponse(os.path.join(HERE, "static", "signup.html"))


@app.get("/forgot-password")
@app.get("/reset-password")
def reset_page():
    return FileResponse(os.path.join(HERE, "static", "reset.html"))


@app.get("/verify-email")
def verify_email_page(token: str = ""):
    ok = auth.consume_email_verification(token)
    msg = "Your email address is verified." if ok else "This verification link is invalid or expired."
    link = "/app" if ok else "/login"
    btn_txt = "Open workspace" if ok else "Go to sign in"
    html = (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Email verification, LandScan</title>"
        "<link rel='stylesheet' href='/static/theme.css'></head>"
        "<body class='paper-bg' style='min-height:100vh;display:grid;place-items:center;padding:20px'>"
        "<div class='folio-panel survey-frame' style='max-width:420px;padding:28px;text-align:left'>"
        "<span class='reg-tl'></span><span class='reg-tr'></span><span class='reg-bl'></span><span class='reg-br'></span>"
        "<div class='mono-label'>Account verification</div>"
        f"<h1 class='serif' style='margin:8px 0;font-size:30px'>{msg}</h1>"
        f"<a class='btn btn-primary' href='{link}' style='margin-top:12px'>{btn_txt}</a>"
        "</div></body></html>"
    )
    return HTMLResponse(html, status_code=200 if ok else 400)


@app.get("/privacy")
@app.get("/terms")
def legal_page():
    return FileResponse(os.path.join(HERE, "static", "legal.html"))


@app.get("/app")
def workspace_page(request: Request):
    if not optional_user(request):
        return RedirectResponse("/login?next=/app", status_code=302)
    return FileResponse(os.path.join(HERE, "static", "index.html"))


@app.get("/admin")
def admin_page(request: Request):
    user = optional_user(request)
    if not user:
        return RedirectResponse("/login?next=/admin", status_code=302)
    if user["role"] != "admin":
        html = (
            "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Access restricted, LandScan</title>"
            "<link rel='stylesheet' href='/static/theme.css'></head>"
            "<body class='paper-bg' style='min-height:100vh;display:grid;place-items:center;padding:20px'>"
            "<div class='folio-panel' style='max-width:420px;padding:28px'>"
            "<div class='mono-label'>Restricted</div>"
            "<h1 class='serif' style='margin:8px 0;font-size:28px'>Admin access required</h1>"
            "<p class='mut' style='margin:0 0 18px'>This ledger is restricted to workspace administrators.</p>"
            "<a class='btn btn-primary' href='/app'>Back to workspace</a>"
            "</div></body></html>"
        )
        return HTMLResponse(html, status_code=403)
    return FileResponse(os.path.join(HERE, "static", "admin.html"))


# ---------- auth & account API ----------

@app.get("/api/auth/csrf")
def api_csrf(request: Request):
    tok = request.cookies.get(CSRF_COOKIE)
    if not tok or not verify_signed_token(tok):
        tok = sign_token(secrets.token_urlsafe(24))
    resp = JSONResponse({"csrf_token": tok})
    _set_csrf_cookie(resp, request, tok)
    return resp


@app.post("/api/auth/signup")
def api_signup(body: SignupIn, request: Request):
    ip = client_ip(request)
    rate_check("signup", ip, 8, 600, backoff=True)
    try:
        user = auth.create_user(body.name, body.email, body.password)
    except ValueError as e:
        raise HTTPException(400, str(e))

    v_tok = auth.create_email_verification(user["id"])
    base_url = str(request.base_url).rstrip("/")
    verify_link = f"{base_url}/verify-email?token={v_tok}"
    sent = auth.send_email(
        user["email"],
        "Verify your LandScan account",
        f"Confirm your email address by opening:\n{verify_link}\n\nThis link expires in 24 hours.",
    )
    if not sent:
        log.info("Email verification link prepared for user_id=%s", user["id"])

    old_cookie = request.cookies.get(SESSION_COOKIE)
    cookie_val = auth.create_session(user["id"], request.headers.get("user-agent", ""), old_cookie=old_cookie)
    auth.log_event("signup", "Created account", user_id=user["id"], ip=ip)
    payload = {"user": user, "next": "/app", "verification_sent": sent}
    if not sent and os.environ.get("LANDSCAN_DEV_RESET_PREVIEW", "") == "1":
        payload["dev_verify_url"] = f"/verify-email?token={v_tok}"
    resp = JSONResponse(payload, status_code=201)
    _set_session_cookie(resp, request, cookie_val)
    return resp


@app.post("/api/auth/login")
def api_login(body: LoginIn, request: Request):
    ip = client_ip(request)
    rate_check("login_ip", ip, 15, 600, backoff=True)
    rate_check("login_acct", body.email.strip().lower()[:120], 10, 600, backoff=True)
    try:
        user = auth.authenticate_user(body.email, body.password, totp_code=body.totp_code)
    except PermissionError:
        return JSONResponse({"detail": "Enter your 6 digit authenticator code.", "totp_required": True}, status_code=403)
    except ValueError as e:
        auth.log_event("login_failed", "Failed sign in attempt", ip=ip)
        raise HTTPException(401, str(e))

    old_cookie = request.cookies.get(SESSION_COOKIE)
    cookie_val = auth.create_session(user["id"], request.headers.get("user-agent", ""), old_cookie=old_cookie)
    auth.log_event("login", "Signed in", user_id=user["id"], ip=ip)
    target = safe_next(body.next, "/app")
    if target == "/admin" and user["role"] != "admin":
        target = "/app"
    resp = JSONResponse({"user": user, "next": target})
    _set_session_cookie(resp, request, cookie_val)
    return resp


@app.post("/api/auth/guest")
def api_guest(request: Request):
    ip = client_ip(request)
    rate_check("guest", ip, 10, 600, backoff=True)
    user = auth.create_guest_user()
    old_cookie = request.cookies.get(SESSION_COOKIE)
    cookie_val = auth.create_session(user["id"], request.headers.get("user-agent", ""), old_cookie=old_cookie)
    auth.log_event("guest_login", "Started guest workspace", user_id=user["id"], ip=ip)
    resp = JSONResponse({"user": user, "next": "/app"})
    _set_session_cookie(resp, request, cookie_val)
    return resp


@app.post("/api/auth/logout")
def api_logout(request: Request):
    cookie = request.cookies.get(SESSION_COOKIE)
    user = optional_user(request)
    if cookie:
        auth.revoke_session(cookie)
    if user:
        auth.log_event("logout", "Signed out", user_id=user["id"], ip=client_ip(request))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@app.get("/api/auth/me")
def api_me(user=Depends(require_user)):
    return {"user": user}


@app.post("/api/auth/forgot")
def api_forgot(body: ForgotIn, request: Request):
    ip = client_ip(request)
    rate_check("forgot_ip", ip, 6, 900, backoff=True)
    rate_check("forgot_acct", body.email.strip().lower()[:120], 4, 900, backoff=True)
    raw_tok, user_info = auth.create_password_reset(body.email)
    dev_url = None
    if raw_tok and user_info:
        base_url = str(request.base_url).rstrip("/")
        reset_link = f"{base_url}/reset-password?token={raw_tok}"
        sent = auth.send_email(
            user_info["email"],
            "Reset your LandScan password",
            f"Reset your password using this single use link:\n{reset_link}\n\nExpires in 30 minutes.",
        )
        auth.log_event("password_reset_requested", "Issued single use reset token", user_id=user_info["id"], ip=ip)
        if not sent and os.environ.get("LANDSCAN_DEV_RESET_PREVIEW", "") == "1":
            dev_url = f"/reset-password?token={raw_tok}"
    out = {"message": "If an account matches that email, reset instructions have been prepared."}
    if dev_url:
        out["dev_reset_url"] = dev_url
    return out


@app.post("/api/auth/reset")
def api_reset(body: ResetIn, request: Request):
    ip = client_ip(request)
    rate_check("reset", ip, 8, 900, backoff=True)
    try:
        info = auth.consume_password_reset(body.token, body.password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    auth.send_email(info["email"], "Your LandScan password was changed", "Your password was reset and active sessions were signed out.")
    auth.log_event("password_changed", "Password reset completed", user_id=info["id"], ip=ip)
    return {"ok": True}


@app.post("/api/auth/verify/request")
def api_verify_request(request: Request, user=Depends(require_user)):
    if user["role"] == "guest":
        raise HTTPException(400, "Create an account first.")
    rate_check("verify_req", str(user["id"]), 4, 900)
    v_tok = auth.create_email_verification(user["id"])
    base_url = str(request.base_url).rstrip("/")
    sent = auth.send_email(
        user["email"],
        "Verify your LandScan account",
        f"Confirm your email address:\n{base_url}/verify-email?token={v_tok}\n",
    )
    out = {"sent": sent}
    if not sent and os.environ.get("LANDSCAN_DEV_RESET_PREVIEW", "") == "1":
        out["dev_verify_url"] = f"/verify-email?token={v_tok}"
    return out


@app.post("/api/auth/change-password")
def api_change_password(body: ChangePwIn, request: Request, user=Depends(require_user)):
    if user["role"] == "guest":
        raise HTTPException(403, "Guest accounts cannot set passwords.")
    rate_check("changepw", str(user["id"]), 5, 900, backoff=True)
    try:
        email = auth.change_password(user["id"], body.current_password, body.new_password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    auth.send_email(email, "Your LandScan password was changed", "All active sessions were signed out.")
    cookie_val = auth.create_session(user["id"], request.headers.get("user-agent", ""))
    auth.log_event("password_changed", "Password updated by user", user_id=user["id"], ip=client_ip(request))
    resp = JSONResponse({"ok": True})
    _set_session_cookie(resp, request, cookie_val)
    return resp


@app.post("/api/auth/2fa/setup")
def api_2fa_setup(user=Depends(require_user)):
    if user["role"] == "guest":
        raise HTTPException(403, "Create an account to enable two factor authentication.")
    return auth.setup_totp(user["id"])


@app.post("/api/auth/2fa/enable")
def api_2fa_enable(body: TotpCodeIn, request: Request, user=Depends(require_user)):
    try:
        auth.enable_totp(user["id"], body.code)
    except ValueError as e:
        raise HTTPException(400, str(e))
    auth.log_event("totp_enabled", "Two factor authentication enabled", user_id=user["id"], ip=client_ip(request))
    return {"ok": True}


@app.post("/api/auth/2fa/disable")
def api_2fa_disable(body: PasswordConfirmIn, request: Request, user=Depends(require_user)):
    try:
        auth.disable_totp(user["id"], body.password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    auth.log_event("totp_disabled", "Two factor authentication disabled", user_id=user["id"], ip=client_ip(request))
    return {"ok": True}


@app.get("/api/account/export")
def api_account_export(user=Depends(require_user)):
    data = auth.export_user_data(user["id"])
    return Response(
        json.dumps(data, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="landscan_account_export.json"'},
    )


@app.delete("/api/account")
def api_account_delete(body: PasswordConfirmIn, request: Request, user=Depends(require_user)):
    try:
        auth.delete_user_account(user["id"], body.password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    auth.log_event("account_deleted", "Account deleted by owner", user_id=user["id"], ip=client_ip(request))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


# ---------- boundary upload validation ----------

def _first_geojson_ring(g):
    if not isinstance(g, dict):
        return None
    t = g.get("type")
    if t == "FeatureCollection":
        feats = g.get("features") or []
        if len(feats) > 50:
            raise ValueError("Boundary file contains too many features.")
        for f in feats:
            r = _first_geojson_ring(f)
            if r:
                return r
    elif t == "Feature":
        return _first_geojson_ring(g.get("geometry"))
    elif t == "GeometryCollection":
        for item in (g.get("geometries") or [])[:50]:
            r = _first_geojson_ring(item)
            if r:
                return r
    elif t == "Polygon":
        coords = g.get("coordinates") or []
        if coords and isinstance(coords[0], list):
            return [[p[0], p[1]] for p in coords[0] if isinstance(p, list) and len(p) >= 2]
    elif t == "MultiPolygon":
        coords = g.get("coordinates") or []
        if coords and coords[0] and isinstance(coords[0][0], list):
            return [[p[0], p[1]] for p in coords[0][0] if isinstance(p, list) and len(p) >= 2]
    return None


def _kml_ring(text: str):
    low = text.lower()
    if "<!doctype" in low or "<!entity" in low or "<script" in low:
        raise ValueError("Unsupported XML or script content in KML file.")
    root = ET.fromstring(text)
    for el in root.iter():
        if el.tag.endswith("Polygon"):
            for sub in el.iter():
                if sub.tag.endswith("coordinates") and sub.text:
                    return _parse_kml_coords(sub.text)
    for el in root.iter():
        if el.tag.endswith("coordinates") and el.text:
            return _parse_kml_coords(el.text)
    return None


def _parse_kml_coords(raw_coords: str):
    pts = []
    for chunk in raw_coords.strip().split():
        parts = chunk.split(",")
        if len(parts) >= 2:
            pts.append([float(parts[0]), float(parts[1])])
    return pts


@app.post("/api/boundary/parse")
def parse_boundary(body: BoundaryIn, user=Depends(require_user)):
    rate_check("upload", str(user["id"]), 20, 300)
    filename = body.filename.strip().lower()
    if not filename.endswith((".kml", ".geojson", ".json", ".xml", ".zip")):
        raise HTTPException(400, "Please upload a KML, GeoJSON, or zipped Shapefile.")

    try:
        if filename.endswith(".zip"):
            if not body.content_b64:
                raise ValueError("Missing ZIP archive payload.")
            raw_bytes = base64.b64decode(body.content_b64, validate=True)
            if len(raw_bytes) > MAX_UPLOAD_BYTES:
                raise HTTPException(413, "Boundary file exceeds the 5 MB limit.")
            ring = parse_shapefile_zip(raw_bytes)
        else:
            text = body.content or ""
            if not text:
                raise ValueError("Boundary file is empty.")
            if len(text.encode("utf-8")) > MAX_UPLOAD_BYTES:
                raise HTTPException(413, "Boundary file exceeds the 5 MB limit.")
            if "\x00" in text:
                raise HTTPException(400, "Invalid file content.")
            stripped = text.lstrip()
            if stripped.startswith("{") or stripped.startswith("["):
                ring = _first_geojson_ring(json.loads(text))
            elif stripped.startswith("<"):
                ring = _kml_ring(text)
            else:
                raise ValueError("File content does not match KML or GeoJSON.")

        if not ring or len(ring) < 3:
            raise ValueError("No valid plot polygon found in this file.")
        spec = ee_data.norm_spec(polygon=ring)
        return {"polygon": spec["polygon"]}
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception:
        raise HTTPException(400, "Could not read a valid plot boundary from this file.")


# ---------- reports ----------

@app.get("/api/report")
def report_get(
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    radius: float = Query(100, ge=20, le=1000),
    user=Depends(require_user),
):
    rate_check("report", str(user["id"]), 35, 300)
    spec = spec_of(PlotIn(lat=lat, lon=lon, radius=radius))
    return safe(make_report, spec, user["id"])


@app.post("/api/report")
def report_post(p: PlotIn, user=Depends(require_user)):
    rate_check("report", str(user["id"]), 35, 300)
    spec = spec_of(p)
    return safe(make_report, spec, user["id"])


@app.get("/api/report.pdf")
def report_pdf(
    request: Request,
    rid: Optional[str] = None,
    lat: Optional[float] = Query(None, ge=-90, le=90),
    lon: Optional[float] = Query(None, ge=-180, le=180),
    radius: float = Query(100, ge=20, le=1000),
    label: str = "",
    user=Depends(require_user),
):
    rate_check("pdf", str(user["id"]), 15, 300)
    safe_label = clean_text(label, 80, allow_empty=True)
    hit = RAW.get(rid) if rid else None
    if hit:
        if hit["owner_id"] != user["id"] and user["role"] != "admin":
            raise HTTPException(403, "You do not have access to this report.")
        spec = hit["spec"]
    elif lat is not None and lon is not None:
        spec = spec_of(PlotIn(lat=lat, lon=lon, radius=radius))
    else:
        raise HTTPException(410, "Report expired. Run the plot check again, then download.")

    def build():
        rep = make_report(spec, user["id"])
        key = rid_of(spec, user["id"])
        th = THUMBS.get(key)
        if th is None:
            th = ee_data.thumbs(spec)
            THUMBS.put(key, th)
        return pdf.make(rep, safe_label, th)

    data = safe(build)
    auth.log_event("pdf_export", f"Exported PDF for {spec['lat']:.4f},{spec['lon']:.4f}", user_id=user["id"], ip=client_ip(request))
    return Response(
        data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="landscan_{spec["lat"]:.4f}_{spec["lon"]:.4f}.pdf"'},
    )


# ---------- saved plots per user ----------

@app.get("/api/saved")
def saved_list(user=Depends(require_user)):
    return {"items": auth.list_saved_reports(user["id"])}


@app.post("/api/saved")
def saved_add(body: SavePlotIn, user=Depends(require_user)):
    rate_check("saved", str(user["id"]), 25, 300)
    hit = RAW.get(body.rid)
    if not hit:
        raise HTTPException(410, "Please run the plot check again before saving.")
    if hit["owner_id"] != user["id"] and user["role"] != "admin":
        raise HTTPException(403, "You do not have access to this plot check.")
    rep = make_report(hit["spec"], user["id"])
    return auth.save_report(user["id"], body.title, rep)


@app.get("/api/saved/{sid}")
def saved_get(sid: str, user=Depends(require_user)):
    if not sid or len(sid) > 64:
        raise HTTPException(400, "Invalid plot ID.")
    item = auth.get_saved_report(sid, user["id"])
    if not item:
        raise HTTPException(404, "Saved plot not found.")
    return item


@app.delete("/api/saved/{sid}")
def saved_delete(sid: str, request: Request, user=Depends(require_user)):
    if not sid or len(sid) > 64:
        raise HTTPException(400, "Invalid plot ID.")
    if not auth.delete_saved_report(sid, user["id"]):
        raise HTTPException(404, "Saved plot not found.")
    auth.log_event("saved_deleted", f"Removed saved plot {sid[:16]}", user_id=user["id"], ip=client_ip(request))
    return {"ok": True}


# ---------- labels ----------

@app.get("/api/labels")
def labels(user=Depends(require_user)):
    rows = model.all_rows()
    is_admin = user["role"] == "admin"
    points = [
        {
            "id": r["public_id"],
            "lat": r["lat"],
            "lon": r["lon"],
            "label": r["label"],
            "mine": is_admin or r["user_id"] == user["id"],
        }
        for r in rows
    ]
    return {
        "counts": model.counts(),
        "classes": {k: v[0] for k, v in model.CLASSES.items()},
        "points": points,
        "stale": model.stale_count(),
        "ee": ee_data.ee_ready(),
        "is_admin": is_admin,
        "can_label": user["role"] != "guest",
    }


@app.post("/api/label")
def label_add(b: LabelIn, request: Request, user=Depends(require_user)):
    if user["role"] == "guest":
        raise HTTPException(403, "Create a free account to add labeled training spots.")
    rate_check("label", str(user["id"]), 25, 300)
    try:
        lid = model.add_label(b.lat, b.lon, b.label, user_id=user["id"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    auth.log_event("label_add", f"Added {b.label} label", user_id=user["id"], ip=client_ip(request))
    return {"id": lid, "counts": model.counts()}


@app.put("/api/label/{lid}")
def label_update(lid: str, b: LabelUpdate, user=Depends(require_user)):
    if not lid or len(lid) > 64:
        raise HTTPException(400, "Invalid label ID.")
    if user["role"] == "guest":
        raise HTTPException(403, "Create a free account to edit labeled spots.")
    rate_check("label", str(user["id"]), 25, 300)
    try:
        status = model.update_label(lid, b.label, actor_id=user["id"], is_admin=(user["role"] == "admin"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if status == "not_found":
        raise HTTPException(404, "Label not found.")
    if status == "forbidden":
        raise HTTPException(403, "You can only edit labels you created.")
    return {"counts": model.counts()}


@app.delete("/api/label/{lid}")
def label_delete(lid: str, request: Request, user=Depends(require_user)):
    if not lid or len(lid) > 64:
        raise HTTPException(400, "Invalid label ID.")
    if user["role"] == "guest":
        raise HTTPException(403, "Create a free account to remove labeled spots.")
    rate_check("label", str(user["id"]), 25, 300)
    status = model.delete_label(lid, actor_id=user["id"], is_admin=(user["role"] == "admin"))
    if status == "not_found":
        raise HTTPException(404, "Label not found.")
    if status == "forbidden":
        raise HTTPException(403, "You can only remove labels you created.")
    auth.log_event("label_delete", f"Removed label {lid[:16]}", user_id=user["id"], ip=client_ip(request))
    return {"counts": model.counts()}


@app.get("/api/model-metrics")
def model_metrics(user=Depends(require_user)):
    return model.metrics()


# ---------- admin routes ----------

@app.post("/api/reindex")
def reindex(request: Request, user=Depends(require_admin)):
    res = safe(model.reindex)
    auth.log_event("reindex", f"Reindexed labels: {res}", user_id=user["id"], ip=client_ip(request))
    return res


@app.get("/api/admin/overview")
def api_admin_overview(user=Depends(require_admin)):
    data = auth.admin_overview()
    data["ee_ready"] = ee_data.ee_ready()
    data["stale_labels"] = model.stale_count()
    return data


app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")
