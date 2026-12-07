"""End-to-end security and functional tests for LandScan (no external test deps required)."""
import asyncio
import base64
import http.cookies
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TMP_DB = os.path.join(tempfile.gettempdir(), "landscan_unittest.db")
for ext in ("", "-wal", "-shm"):
    if os.path.exists(TMP_DB + ext):
        os.remove(TMP_DB + ext)

os.environ["LANDSCAN_DB"] = TMP_DB
os.environ["LABELS_DB"] = TMP_DB
os.environ["LANDSCAN_ADMIN_EMAIL"] = "owner@landscan.test"
os.environ["LANDSCAN_DEMO_MODE"] = "1"
os.environ["LANDSCAN_DEV_RESET_PREVIEW"] = "1"

import app as app_mod  # noqa: E402
import security  # noqa: E402


class AsgiClient:
    def __init__(self, asgi_app, ip="10.1.0.1"):
        self.app = asgi_app
        self.cookies = {}
        self.ip = ip

    async def req(self, method, path, data=None, headers=None, https=False):
        query = b""
        if "?" in path:
            p, q = path.split("?", 1)
            path, query = p, q.encode("utf-8")
        hdrs = [(b"host", b"testserver")]
        if https:
            hdrs.append((b"x-forwarded-proto", b"https"))
        if self.cookies:
            c_str = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
            hdrs.append((b"cookie", c_str.encode("utf-8")))
        body = b""
        if isinstance(data, (dict, list)):
            body = json.dumps(data).encode("utf-8")
            hdrs.append((b"content-type", b"application/json"))
        elif isinstance(data, bytes):
            body = data
        req_hdrs = {k.lower(): v for k, v in (headers or {}).items()}
        if method in ("POST", "PUT", "DELETE", "PATCH") and "x-csrf-token" not in req_hdrs:
            if "landscan_csrf" in self.cookies:
                req_hdrs["x-csrf-token"] = self.cookies["landscan_csrf"]
        for k, v in req_hdrs.items():
            if v is not None:
                hdrs.append((k.encode("utf-8"), v.encode("utf-8")))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "https" if https else "http",
            "path": path,
            "raw_path": path.encode("utf-8"),
            "query_string": query,
            "headers": hdrs,
            "client": (self.ip, 51000),
            "server": ("testserver", 443 if https else 80),
        }
        sent = False

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        status = 500
        resp_headers = {}
        chunks = []

        async def send(msg):
            nonlocal status
            if msg["type"] == "http.response.start":
                status = msg["status"]
                for hk, hv in msg.get("headers", []):
                    k = hk.decode("latin1").lower()
                    v = hv.decode("latin1")
                    if k == "set-cookie":
                        c = http.cookies.SimpleCookie()
                        c.load(v)
                        for ck, morsel in c.items():
                            if morsel["max-age"] == "0" or morsel.value == "":
                                self.cookies.pop(ck, None)
                            else:
                                self.cookies[ck] = morsel.value
                    resp_headers[k] = v
            elif msg["type"] == "http.response.body":
                chunks.append(msg.get("body", b""))

        await self.app(scope, receive, send)
        return status, resp_headers, b"".join(chunks)


def build_test_shapefile_zip(traversal=False) -> bytes:
    """Create a minimal valid Polygon ESRI Shapefile inside a ZIP archive."""
    # Polygon record: shape_type=5, bbox(4*8), num_parts=1, num_points=4, part[0]=0, 4 xy pairs
    pts = [(78.48, 17.38), (78.482, 17.38), (78.482, 17.382), (78.48, 17.38)]
    rec_body = struct.pack("<I4d2iI", 5, 78.48, 17.38, 78.482, 17.382, 1, 4, 0)
    for x, y in pts:
        rec_body += struct.pack("<dd", x, y)
    rec_hdr = struct.pack(">II", 1, len(rec_body) // 2)
    total_len_words = (100 + len(rec_hdr) + len(rec_body)) // 2
    shp_hdr = struct.pack(">IIIIIII", 9994, 0, 0, 0, 0, 0, total_len_words) + struct.pack("<II8d", 1000, 5, 78.48, 17.38, 78.482, 17.382, 0, 0, 0, 0)
    shp = shp_hdr + rec_hdr + rec_body

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("../evil.shp" if traversal else "parcel.shp", shp)
    return buf.getvalue()


class LandScanSecurityTests(unittest.TestCase):
    def test_all_security_and_auth_flows(self):
        async def run():
            anon = AsgiClient(app_mod.app, ip="10.2.0.1")

            # 1. Public pages, security.txt, headers, and strict CSP (no unsafe-inline scripts)
            for p in ("/", "/login", "/signup", "/forgot-password", "/reset-password", "/privacy", "/terms", "/.well-known/security.txt", "/health"):
                st, h, body = await anon.req("GET", p, https=True)
                self.assertEqual(st, 200, f"GET {p} returned {st}")
                self.assertEqual(h.get("x-content-type-options"), "nosniff")
                self.assertEqual(h.get("x-frame-options"), "DENY")
                self.assertEqual(h.get("cross-origin-opener-policy"), "same-origin")
                self.assertEqual(h.get("permissions-policy"), "camera=(), microphone=(), geolocation=(self)")
                self.assertIn("strict-transport-security", h)
                csp = h.get("content-security-policy", "")
                self.assertIn("script-src 'self'", csp)
                self.assertNotIn("unsafe-inline", csp.split("style-src")[0])
                if p.endswith(("/", "/login", "/signup", "/privacy")):
                    self.assertNotIn(b"unpkg.com", body)
                    self.assertNotIn(b"fonts.googleapis.com", body)

            # Static CSS/JS must send no-cache so browsers never serve stale layout styles after deploys
            st_css, h_css, _ = await anon.req("GET", "/static/theme.css?v=2")
            self.assertEqual(st_css, 200)
            self.assertIn("no-cache", h_css.get("cache-control", ""))

            # 2. Protected routes and unauthenticated API access
            for p in ("/app", "/admin"):
                st, h, _ = await anon.req("GET", p)
                self.assertEqual(st, 302)
                self.assertIn("/login", h.get("location", ""))
            for p in ("/api/labels", "/api/saved", "/api/admin/overview", "/api/account/export"):
                st, _, _ = await anon.req("GET", p)
                self.assertEqual(st, 401)

            # 3. Password policy: <10 chars and common password rejected; signup role rejected
            st, _, _ = await anon.req("POST", "/api/auth/signup", {"name": "Short", "email": "s@test.com", "password": "short"})
            self.assertEqual(st, 422)
            st, _, _ = await anon.req("POST", "/api/auth/signup", {"name": "Common", "email": "c@test.com", "password": "password123"})
            self.assertEqual(st, 400)
            st, _, _ = await anon.req("POST", "/api/auth/signup", {
                "name": "AdminTry", "email": "ad@test.com", "password": "long passphrase 123", "role": "admin"
            })
            self.assertEqual(st, 422)

            # 4. Signup with Argon2id + CSRF enforcement
            ua = AsgiClient(app_mod.app, ip="10.2.0.2")
            await ua.req("GET", "/signup")
            st, _, body = await ua.req("POST", "/api/auth/signup", {
                "name": "Alice Surveyor", "email": "alice@test.com", "password": "copper bench river 42"
            })
            self.assertEqual(st, 201, body)
            self.assertEqual(json.loads(body)["user"]["role"], "user")

            # Missing CSRF header with session cookie must fail 403
            st, _, _ = await ua.req("POST", "/api/report", {"lat": 17.385, "lon": 78.486, "radius": 100}, headers={"x-csrf-token": ""})
            self.assertEqual(st, 403)

            # 5. Normal user blocked from /admin & /api/reindex
            st, _, _ = await ua.req("GET", "/admin")
            self.assertEqual(st, 403)
            st, _, _ = await ua.req("POST", "/api/reindex")
            self.assertEqual(st, 403)

            # 6. User A creates report, saves with UUIDv4 ID, downloads XSS-escaped PDF, adds label
            st, _, body = await ua.req("POST", "/api/report", {"lat": 17.385, "lon": 78.486, "radius": 100})
            self.assertEqual(st, 200)
            rid_a = json.loads(body)["rid"]

            st, _, body = await ua.req("POST", "/api/saved", {"title": "Parcel A", "rid": rid_a})
            self.assertEqual(st, 200)
            sid_a = json.loads(body)["id"]
            self.assertEqual(len(sid_a), 32)  # UUID4 hex

            st, _, pdf_bytes = await ua.req("GET", f"/api/report.pdf?rid={rid_a}&label=%3Cscript%3Ealert(1)%3C/script%3E")
            self.assertEqual(st, 200)
            self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

            st, _, body = await ua.req("POST", "/api/label", {"lat": 17.385, "lon": 78.486, "label": "clean"})
            self.assertEqual(st, 200)
            lid_a = json.loads(body)["id"]
            self.assertEqual(len(lid_a), 32)

            # 7. IDOR protection against User B
            ub = AsgiClient(app_mod.app, ip="10.2.0.3")
            await ub.req("GET", "/signup")
            st, _, _ = await ub.req("POST", "/api/auth/signup", {
                "name": "Bob Viewer", "email": "bob@test.com", "password": "amber stone hill 99"
            })
            self.assertEqual(st, 201)
            self.assertEqual((await ub.req("GET", f"/api/saved/{sid_a}"))[0], 404)
            self.assertEqual((await ub.req("DELETE", f"/api/saved/{sid_a}"))[0], 404)
            self.assertEqual((await ub.req("PUT", f"/api/label/{lid_a}", {"label": "lake_bed"}))[0], 403)
            self.assertEqual((await ub.req("DELETE", f"/api/label/{lid_a}"))[0], 403)
            self.assertEqual((await ub.req("GET", f"/api/report.pdf?rid={rid_a}"))[0], 403)

            # 8. Upload validation: bad ext, XXE KML, path traversal ZIP rejected; valid ZIP shapefile & GeoJSON accepted
            self.assertEqual((await ua.req("POST", "/api/boundary/parse", {"filename": "x.png", "content": "fake"}))[0], 400)
            self.assertEqual((await ua.req("POST", "/api/boundary/parse", {
                "filename": "xxe.kml", "content": "<!DOCTYPE foo [<!ENTITY x '1'>]><kml><coordinates>78,17 78.1,17 78.1,17.1</coordinates></kml>"
            }))[0], 400)
            trav_zip = base64.b64encode(build_test_shapefile_zip(traversal=True)).decode("ascii")
            self.assertEqual((await ua.req("POST", "/api/boundary/parse", {"filename": "bad.zip", "content_b64": trav_zip}))[0], 400)
            good_zip = base64.b64encode(build_test_shapefile_zip(traversal=False)).decode("ascii")
            st, _, body = await ua.req("POST", "/api/boundary/parse", {"filename": "parcel.zip", "content_b64": good_zip})
            self.assertEqual(st, 200, body)
            self.assertGreaterEqual(len(json.loads(body)["polygon"]), 4)

            # 9. Session rotation on login & invalidation on logout
            old_sess = ua.cookies["landscan_session"]
            st, _, _ = await ua.req("POST", "/api/auth/login", {"email": "alice@test.com", "password": "copper bench river 42"})
            self.assertEqual(st, 200)
            new_sess = ua.cookies["landscan_session"]
            self.assertNotEqual(old_sess, new_sess)

            # Old session is invalidated
            ua.cookies["landscan_session"] = old_sess
            self.assertEqual((await ua.req("GET", "/api/auth/me"))[0], 401)
            ua.cookies["landscan_session"] = new_sess

            # 10. TOTP 2FA setup -> enable -> login challenge
            st, _, body = await ua.req("POST", "/api/auth/2fa/setup")
            self.assertEqual(st, 200)
            totp_sec = json.loads(body)["secret"]
            import time
            code = security._totp_at(totp_sec, int(time.time() // 30))
            self.assertEqual((await ua.req("POST", "/api/auth/2fa/enable", {"code": code}))[0], 200)

            u2 = AsgiClient(app_mod.app, ip="10.2.0.4")
            await u2.req("GET", "/login")
            st, _, body = await u2.req("POST", "/api/auth/login", {"email": "alice@test.com", "password": "copper bench river 42"})
            self.assertEqual(st, 403)
            self.assertTrue(json.loads(body).get("totp_required"))
            st, _, _ = await u2.req("POST", "/api/auth/login", {"email": "alice@test.com", "password": "copper bench river 42", "totp_code": code})
            self.assertEqual(st, 200)

            # 11. Forgot password -> reset -> single use + invalidates sessions
            fg = AsgiClient(app_mod.app, ip="10.2.0.5")
            await fg.req("GET", "/forgot-password")
            st, _, body = await fg.req("POST", "/api/auth/forgot", {"email": "alice@test.com"})
            self.assertEqual(st, 200)
            reset_tok = json.loads(body)["dev_reset_url"].split("token=")[1]
            st, _, _ = await fg.req("POST", "/api/auth/reset", {"token": reset_tok, "password": "new stone valley 88"})
            self.assertEqual(st, 200)
            # Reusing same reset token fails
            self.assertEqual((await fg.req("POST", "/api/auth/reset", {"token": reset_tok, "password": "another stone 99"}))[0], 400)
            # Old session u2 is invalidated after password reset
            self.assertEqual((await u2.req("GET", "/api/auth/me"))[0], 401)

            # 12. Account export & delete
            st, _, body = await ub.req("GET", "/api/account/export")
            self.assertEqual(st, 200)
            self.assertIn("saved_plots", json.loads(body))
            self.assertEqual((await ub.req("DELETE", "/api/account", {"password": "amber stone hill 99"}))[0], 200)
            self.assertEqual((await ub.req("GET", "/api/auth/me"))[0], 401)

            # 13. Rate limit + brute force lockout
            br = AsgiClient(app_mod.app, ip="10.2.0.6")
            await br.req("GET", "/login")
            for _ in range(5):
                st, _, _ = await br.req("POST", "/api/auth/login", {"email": "alice@test.com", "password": "wrong password 00"})
                self.assertEqual(st, 401)
            st, _, body = await br.req("POST", "/api/auth/login", {"email": "alice@test.com", "password": "new stone valley 88"})
            self.assertEqual(st, 401)
            self.assertIn(b"Too many failed attempts", body)

        asyncio.run(run())

    def test_hyderabad_local_archive_and_pdf(self):
        import ee_data
        import hyderabad
        import logic
        import pdf

        # Outside HMDA returns None
        self.assertIsNone(hyderabad.check({"lat": 12.9716, "lon": 77.5946, "radius": 100}))

        # Inside Durgam Cheruvu (Hyderabad) hits local archive cleanly
        spec = ee_data.norm_spec(17.4301, 78.3895, 100, None)
        hyd = hyderabad._check_local_archive(spec, spec["lat"], spec["lon"])
        self.assertIsNotNone(hyd)
        self.assertTrue(hyd["in_hmda"])
        self.assertTrue(hyd["available"])
        self.assertGreater(len(hyd["lakes"]), 0)
        self.assertEqual(hyd["lakes"][0]["dist_m"], 0.0)
        self.assertEqual(hyd["jurisdiction"], "GHMC")

        raw = ee_data.fetch(spec)
        rep = logic.build(raw)
        hyderabad.apply(rep, hyd)
        self.assertGreaterEqual(rep["risk"], 40)
        self.assertTrue(any("Durgam" in f["title"] or "water body" in f["title"] for f in rep["flags"]))
        pdf_bytes = pdf.make(rep, "Hyderabad Lake Parcel")
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))


if __name__ == "__main__":
    unittest.main()
