#!/usr/bin/env python3
"""
Nexus Luma Affiliate Partner Hub — backend.

Python 3.9+ standard library only. No packages to install.

  python3 server.py                       run the server (settings come from .env / environment)
  python3 server.py create-user EMAIL ROLE    add an admin user (prompts for a password)

See README.md for setup and .env.example for every setting.
"""
import base64
import csv
import getpass
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from http import cookies
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))


# ------------------------------------------------------------------ settings
def load_dotenv(path=os.path.join(ROOT, ".env")):
    """Minimal .env loader. Real environment variables always win."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            os.environ.setdefault(k, v)


load_dotenv()
env = os.environ.get

PUBLIC = os.path.join(ROOT, "public")
ADMIN_DIR = os.path.join(ROOT, "admin")
SCHEMA = os.path.join(ROOT, "schema.sql")
DB_PATH = env("DB_PATH", os.path.join(ROOT, "data", "hub.db"))
UPLOAD_DIR = env("UPLOAD_DIR", os.path.join(ROOT, "uploads"))
COOKIE_SECURE = env("COOKIE_SECURE", "0") == "1"
TRUST_PROXY = env("TRUST_PROXY") == "1"
SESSION_HOURS = int(env("SESSION_HOURS", "12"))
MAX_JSON = 32 * 1024
MAX_IMAGE = 5 * 1024 * 1024

ROLES = {"reviewer": 1, "admin": 2, "owner": 3}
STATUSES = {"new": "New", "under_review": "Under Review", "approved": "Approved",
            "rejected": "Rejected", "onboarding": "Onboarding", "active": "Active"}
EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.[A-Za-z]{2,24}$")
UPLOAD_RE = re.compile(r"^/uploads/([a-f0-9]{32}\.(?:png|jpg|webp))$")
IMAGE_TYPES = {b"\x89PNG\r\n\x1a\n": "png", b"\xff\xd8\xff": "jpg"}

SEED_PRODUCTS = [
    dict(id="prd_smartcredit", name="Smart Credit Method", brand="Smart Credit Method™", category="Credit Education",
         price_cents=9700, commission_bps=5000,
         summary="From confused by their credit report to confidently disputing inaccurate items on their own, with ready-to-use letters, video training, and a step-by-step plan.",
         details="A $97, one-time digital system that teaches people to review their credit reports and dispute "
                 "information that's inaccurate, on their own. Includes 20 editable dispute letter templates, the "
                 "step-by-step playbook, \"Show Me How\" video training, a response guide and timeline, a tracking "
                 "spreadsheet, and checklists. Education only: not a credit repair service, and no guaranteed results.",
         image_path="/assets/products/smart-credit-method.webp", learn_more_url="https://smartcreditmethod.com/",
         sort_order=10),
    dict(id="prd_rentready_digital", name="RentReady Digital Book", brand="RentReady Education",
         category="Real Estate Education", price_cents=3999, commission_bps=3800,
         summary="From unsure where to start to rental-application ready: readers learn what landlords look for, how to strengthen their credit, and the steps toward owning a home.",
         details="Teaches readers how to understand and improve their credit, get ready to apply for a home, learn "
                 "what landlords look for, and take steps toward buying a home. Delivered digitally.",
         sort_order=20),
    dict(id="prd_rentready_bundle", name="RentReady Physical + Digital Bundle", brand="RentReady Education",
         category="Real Estate Education", price_cents=7999, commission_bps=3800,
         summary="The same rent-ready transformation in print and digital, for readers who want the book on their shelf and on their phone.",
         details="The physical RentReady book together with the digital edition. It covers credit, rental "
                 "applications, what landlords look for, and steps toward homeownership.",
         sort_order=30),
]


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def money(cents):
    return f"${cents / 100:,.2f}"


def pct(bps):
    return f"{bps / 100:g}%"


def gross_cents(price_cents, bps):
    return (price_cents * bps + 5000) // 10000  # round half up to the cent


# ------------------------------------------------------------------ database
@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    with db() as c:
        c.execute("PRAGMA journal_mode = WAL")
        with open(SCHEMA, encoding="utf-8") as f:
            c.executescript(f.read())
        if c.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
            ts = now_iso()
            for p in SEED_PRODUCTS:
                row = dict(dict(brand="", summary="", details="", image_path="", learn_more_url="", onboarding_url="",
                                affiliate_platform="ClickBank", active=1, commission_verified=0), **p)
                c.execute("""INSERT INTO products (id,name,brand,category,price_cents,commission_bps,commission_verified,
                             summary,details,image_path,learn_more_url,onboarding_url,affiliate_platform,active,sort_order,
                             created_at,updated_at) VALUES (:id,:name,:brand,:category,:price_cents,:commission_bps,
                             :commission_verified,:summary,:details,:image_path,:learn_more_url,:onboarding_url,
                             :affiliate_platform,:active,:sort_order,:ts,:ts)""", dict(row, ts=ts))
        # Bootstrap the first owner from the environment, only while no users exist.
        if c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            e, p = env("BOOTSTRAP_OWNER_EMAIL", ""), env("BOOTSTRAP_OWNER_PASSWORD", "")
            if e and p:
                if len(p) < 12:
                    print("BOOTSTRAP_OWNER_PASSWORD must be at least 12 characters; owner not created.")
                else:
                    c.execute("INSERT INTO users (email,name,role,password_hash,created_at) VALUES (?,?,?,?,?)",
                              (e.lower(), "Owner", "owner", hash_password(p), now_iso()))
                    print(f"Created owner account {e}")
        c.execute("DELETE FROM sessions WHERE expires_at < ?", (now_iso(),))
    for p in (DB_PATH, UPLOAD_DIR):
        try:
            os.chmod(p, 0o600 if os.path.isfile(p) else 0o700)
        except OSError:
            pass


# ------------------------------------------------------------------ auth
def hash_password(pw):
    salt = os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt$16384$8$1${salt.hex()}${h.hex()}"


def check_password(pw, stored):
    try:
        algo, n, r, p, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p), dklen=len(h) // 2)
        return algo == "scrypt" and hmac.compare_digest(calc.hex(), h)
    except Exception:
        return False


_DUMMY_HASH = hash_password(secrets.token_hex(8))  # equalises timing for unknown emails


def token_hash(t):
    return hashlib.sha256(t.encode()).hexdigest()


# ------------------------------------------------------------------ email
def email_missing(kind):
    need = ["SMTP_HOST", "SMTP_FROM"] + (["NOTIFY_EMAIL"] if kind == "new_application_notice" else [])
    return [k for k in need if not env(k)]


def _one_line(s):
    return re.sub(r"[\r\n]+", " ", s)[:200]


def send_email(kind, to_addr, subject, body, application_id=None):
    """Send via SMTP and record the attempt. Returns (status, detail)."""
    missing = email_missing(kind)
    if missing:
        status, detail = "not_configured", "Missing: " + ", ".join(missing)
    else:
        try:
            msg = EmailMessage()
            msg["From"] = env("SMTP_FROM")
            msg["To"] = _one_line(to_addr)
            msg["Subject"] = _one_line(subject)
            if env("NOTIFY_EMAIL") and kind == "onboarding":
                msg["Reply-To"] = env("NOTIFY_EMAIL")
            msg.set_content(body)
            host, port = env("SMTP_HOST"), int(env("SMTP_PORT", "587"))
            ctx = ssl.create_default_context()
            if port == 465:
                s = smtplib.SMTP_SSL(host, port, timeout=20, context=ctx)
            else:
                s = smtplib.SMTP(host, port, timeout=20)
                s.starttls(context=ctx)
            with s:
                if env("SMTP_USER"):
                    s.login(env("SMTP_USER"), env("SMTP_PASSWORD", ""))
                s.send_message(msg)
            status, detail = "sent", ""
        except Exception as e:  # noqa: BLE001 — record any SMTP failure
            status, detail = "failed", f"{type(e).__name__}: {e}"[:300]
    with db() as c:
        c.execute("INSERT INTO email_log (at,kind,to_addr,application_id,status,detail) VALUES (?,?,?,?,?,?)",
                  (now_iso(), kind, to_addr, application_id, status, detail))
    return status, detail


def notify_new_application(app_id, app, product):
    body = (f"New affiliate application #{app_id}\n\n"
            f"Name:    {app['full_name']}\nEmail:   {app['email']}\n"
            f"Profile: {app['profile_url'] or '(not provided)'}\n"
            f"Product: {product['name']} ({product['id']})\n"
            f"Terms at application: {money(product['price_cents'])}, {pct(product['commission_bps'])} commission\n\n"
            f"Review it in the admin dashboard: {env('PUBLIC_BASE_URL', '').rstrip('/')}/admin\n\n"
            "Reminder: an application is not a ClickBank registration and not a sale.\n")
    send_email("new_application_notice", env("NOTIFY_EMAIL", ""),
               f"New affiliate application: {app['full_name']} — {product['name']}", body, app_id)


def onboarding_body(app, product):
    first = app["full_name"].split()[0] if app["full_name"].split() else "there"
    platform = product["affiliate_platform"] or "the affiliate platform"
    steps = (f"1. Follow the onboarding instructions for {product['name']}:\n   {product['onboarding_url']}\n"
             if product["onboarding_url"] else
             f"1. We'll send the onboarding instructions for {product['name']} in a follow-up email.\n")
    return (f"Hi {first},\n\n"
            f"Good news: your application to promote {product['name']} with Nexus Luma has been approved.\n\n"
            f"Next steps\n{steps}"
            f"2. Sign in to (or create) your {platform} affiliate account and create your personal tracking link.\n"
            "3. Reply to this email with your affiliate account nickname so we can confirm your setup.\n\n"
            "Important\n"
            f"- This approval is for the Nexus Luma partner program. It is not a {platform} registration.\n"
            f"- Commissions are paid only on qualifying sales tracked by {platform}, under its terms and schedule.\n"
            f"- The commission rate for this product is {pct(product['commission_bps'])}"
            f"{'' if product['commission_verified'] else ' (proposed; we will confirm it before launch)'}.\n"
            "- Always disclose that you earn a commission, and never promise results or income.\n\n"
            "Welcome aboard,\nNexus Luma LLC\n")


# ------------------------------------------------------------------ Google Sheets sync
def sheets_missing():
    missing = [k for k in ("SHEETS_WEBHOOK_URL", "SHEETS_WEBHOOK_SECRET") if not env(k)]
    url = env("SHEETS_WEBHOOK_URL", "")
    if url and not url.startswith("https://script.google.com/") and env("SHEETS_DEV_ALLOW_ANY_URL") != "1":
        missing.append("SHEETS_WEBHOOK_URL (must be your Apps Script web-app URL)")
    return missing


def application_sheet_payload(r):
    """One sheet row, built from the stored application (terms as they were when the person applied)."""
    return {
        "application_id": r["id"], "submitted_at": r["created_at"], "status": STATUSES.get(r["status"], "New"),
        "full_name": r["full_name"], "email": r["email"], "profile_url": r["profile_url"],
        "product_name": r["product_name_snapshot"], "product_id": r["product_id"],
        "price": r["price_cents_snapshot"] / 100, "commission_rate": r["commission_bps_snapshot"] / 10000,
        "per_sale": gross_cents(r["price_cents_snapshot"], r["commission_bps_snapshot"]) / 100,
        "consent_at": r["consent_at"], "updated_at": r["updated_at"], "source": "Website form",
    }


def sheets_post(action, body, application_id=None):
    """POST to the Apps Script web app and log the outcome. Returns (status, detail)."""
    missing = sheets_missing()
    if missing:
        status, detail = "not_configured", "Missing: " + ", ".join(missing)
    else:
        try:
            data = json.dumps(dict(body, action=action, secret=env("SHEETS_WEBHOOK_SECRET"))).encode()
            req = urllib.request.Request(env("SHEETS_WEBHOOK_URL"), data=data, method="POST",
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=25) as resp:  # Apps Script answers via a redirect; urllib follows it
                raw = resp.read().decode("utf-8", "replace")
            try:
                out = json.loads(raw or "{}")
            except ValueError:
                out = {"ok": False, "error": "Reply wasn't JSON. Check the web app is deployed with access set to 'Anyone'."}
            if out.get("ok"):
                status, detail = "synced", f"row {out.get('row', '?')}"
            else:
                status, detail = "failed", str(out.get("error", "unexpected reply"))[:300]
        except Exception as e:  # noqa: BLE001 — network/HTTP failures are logged, never raised
            status, detail = "failed", f"{type(e).__name__}: {e}"[:300]
    with db() as c:
        c.execute("INSERT INTO sheet_sync_log (at,action,application_id,status,detail) VALUES (?,?,?,?,?)",
                  (now_iso(), action, application_id, status, detail))
    return status, detail


def sync_application_to_sheet(app_id):
    with db() as c:
        r = c.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
    return sheets_post("new_application", {"application": application_sheet_payload(r)}, app_id) if r else None


def sync_status_to_sheet(app_id, status_key, ts):
    return sheets_post("status_update", {"application_id": app_id, "status": STATUSES[status_key], "updated_at": ts}, app_id)


def in_background(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


# ------------------------------------------------------------------ validation
def clean(v, maxlen):
    if not isinstance(v, str):
        return ""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", v).strip()[:maxlen]


def valid_url(u, https_only=False):
    if not u:
        return True
    p = urlparse(u)
    return p.scheme in (("https",) if https_only else ("http", "https")) and bool(p.netloc) and "." in p.netloc


def parse_price(v):
    try:
        cents = round(float(str(v).replace("$", "").replace(",", "")) * 100)
    except (TypeError, ValueError):
        return None
    return cents if 1 <= cents <= 10_000_000 else None


def parse_pct(v):
    try:
        bps = round(float(str(v).replace("%", "")) * 100)
    except (TypeError, ValueError):
        return None
    return bps if 1 <= bps <= 9000 else None


def product_from_input(d, partial=False):
    """Validate admin product input. Returns (fields, errors)."""
    out, err = {}, {}

    def has(k):
        return k in d or not partial

    if has("name"):
        out["name"] = clean(d.get("name"), 120)
        if len(out["name"]) < 2: err["name"] = "Name is required."
    if has("brand"):
        out["brand"] = clean(d.get("brand"), 80)
    if has("category"):
        out["category"] = clean(d.get("category"), 60)
        if len(out["category"]) < 2: err["category"] = "Category is required."
    if has("price"):
        out["price_cents"] = parse_price(d.get("price"))
        if out["price_cents"] is None: err["price"] = "Enter a price between $0.01 and $100,000."
    if has("commission_pct"):
        out["commission_bps"] = parse_pct(d.get("commission_pct"))
        if out["commission_bps"] is None: err["commission_pct"] = "Enter a commission between 0.01% and 90%."
    if has("commission_verified"):
        out["commission_verified"] = 1 if d.get("commission_verified") is True else 0
    if has("summary"):
        out["summary"] = clean(d.get("summary"), 300)
    if has("details"):
        out["details"] = clean(d.get("details"), 3000)
    for k in ("learn_more_url", "onboarding_url"):
        if has(k):
            out[k] = clean(d.get(k), 500)
            if not valid_url(out[k], https_only=True): err[k] = "Use a full https:// link, or leave it empty."
    if has("affiliate_platform"):
        out["affiliate_platform"] = clean(d.get("affiliate_platform"), 60) or "ClickBank"
    if has("active"):
        out["active"] = 1 if d.get("active") is True else 0
    if has("sort_order"):
        try:
            out["sort_order"] = max(0, min(100000, int(d.get("sort_order", 100))))
        except (TypeError, ValueError):
            err["sort_order"] = "Sort order must be a whole number."
    return out, err


def public_product(r):
    return {"id": r["id"], "name": r["name"], "brand": r["brand"], "category": r["category"],
            "price_cents": r["price_cents"], "commission_bps": r["commission_bps"],
            "commission_verified": bool(r["commission_verified"]),
            "gross_cents": gross_cents(r["price_cents"], r["commission_bps"]),
            "summary": r["summary"], "details": r["details"], "image_url": r["image_path"],
            "learn_more_url": r["learn_more_url"], "affiliate_platform": r["affiliate_platform"]}


# ------------------------------------------------------------------ rate limiting
_hits, _hits_lock = {}, threading.Lock()


def rate_limited(key, limit, window):
    t = time.time()
    with _hits_lock:
        recent = [x for x in _hits.get(key, []) if t - x < window]
        limited = len(recent) >= limit
        if not limited:
            recent.append(t)
        _hits[key] = recent
        if len(_hits) > 20000:
            for k in list(_hits)[:10000]:
                _hits.pop(k, None)
        return limited


def csv_safe(v):
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


# ------------------------------------------------------------------ HTTP
class Handler(SimpleHTTPRequestHandler):
    server_version = "NexusLumaHub"
    sys_version = ""

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=PUBLIC, **kw)

    # ---------- plumbing
    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if COOKIE_SECURE:
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        super().end_headers()

    def ip(self):
        if TRUST_PROXY and self.headers.get("X-Forwarded-For"):
            return self.headers["X-Forwarded-For"].split(",")[0].strip()
        return self.client_address[0]

    def json_out(self, code, payload, headers=None):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def file_out(self, path, ctype, cache="no-store", extra=None):
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, to):
        self.send_response(302)
        self.send_header("Location", to)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def body_bytes(self, limit):
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if n <= 0 or n > limit:
            return None
        return self.rfile.read(n)

    def json_in(self):
        if "application/json" not in self.headers.get("Content-Type", ""):
            return None
        raw = self.body_bytes(MAX_JSON)
        if raw is None:
            return None
        try:
            d = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return d if isinstance(d, dict) else None

    def path_only(self):
        return urlparse(self.path).path

    # ---------- sessions & roles
    def session_token(self):
        c = cookies.SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            return None
        m = c.get("nl_session")
        return m.value if m else None

    def current_user(self):
        t = self.session_token()
        if not t:
            return None
        with db() as c:
            r = c.execute("""SELECT u.id, u.email, u.name, u.role FROM sessions s JOIN users u ON u.id = s.user_id
                             WHERE s.token_hash = ? AND s.expires_at > ? AND u.active = 1""",
                          (token_hash(t), now_iso())).fetchone()
        return dict(r) if r else None

    def same_origin_write(self):
        """CSRF defence for cookie-authenticated writes: custom header + Origin check (+ SameSite=Strict cookie)."""
        if self.headers.get("X-Requested-With") != "nl-admin":
            return False
        origin = self.headers.get("Origin")
        if origin:
            o = urlparse(origin)
            if o.netloc != self.headers.get("Host", ""):
                return False
        return True

    def require(self, min_role, write=False):
        user = self.current_user()
        if not user:
            self.json_out(401, {"error": "Please sign in."})
            return None
        if write and not self.same_origin_write():
            self.json_out(403, {"error": "Request blocked."})
            return None
        if ROLES[user["role"]] < ROLES[min_role]:
            self.json_out(403, {"error": f"Your role ({user['role']}) can't do this."})
            return None
        return user

    # ---------- routing
    def do_GET(self):
        p = self.path_only()
        if p == "/api/products":
            return self.api_products()
        if p in ("/admin/login", "/admin/login/"):
            if self.current_user():
                return self.redirect("/admin")
            return self.file_out(os.path.join(ADMIN_DIR, "login.html"), "text/html; charset=utf-8")
        if p in ("/admin", "/admin/"):
            if not self.current_user():
                return self.redirect("/admin/login")
            return self.file_out(os.path.join(ADMIN_DIR, "index.html"), "text/html; charset=utf-8")
        if p == "/api/admin/me":
            u = self.require("reviewer")
            if u:
                self.json_out(200, {"user": u, "roles": list(ROLES), "statuses": STATUSES, "config": config_status()})
            return
        if p == "/api/admin/applications":
            u = self.require("reviewer")
            return u and self.api_list_applications()
        if p == "/api/admin/products":
            u = self.require("reviewer")
            return u and self.api_admin_products()
        if p == "/api/admin/users":
            u = self.require("owner")
            return u and self.api_list_users()
        if p == "/api/admin/export.csv":
            u = self.require("admin")
            return u and self.api_export()
        m = UPLOAD_RE.match(p)
        if m:
            f = os.path.join(UPLOAD_DIR, m.group(1))
            if os.path.isfile(f):
                ext = m.group(1).rsplit(".", 1)[1]
                ctype = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}[ext]
                return self.file_out(f, ctype, "public, max-age=86400", {"Content-Security-Policy": "default-src 'none'"})
            return self.json_out(404, {"error": "Not found."})
        if p.startswith(("/api/", "/admin", "/uploads")):
            return self.json_out(404, {"error": "Not found."})
        return super().do_GET()

    def do_HEAD(self):
        if self.path_only().startswith(("/api/", "/admin", "/uploads")):
            self.send_response(405)
            self.end_headers()
            return
        super().do_HEAD()

    def do_POST(self):
        p = self.path_only()
        if p == "/api/applications":
            return self.api_apply()
        if p == "/api/admin/login":
            return self.api_login()
        if p == "/api/admin/logout":
            return self.api_logout()
        m = re.fullmatch(r"/api/admin/applications/(\d+)/onboarding-email", p)
        if m:
            u = self.require("admin", write=True)
            return u and self.api_send_onboarding(int(m.group(1)), u)
        if p == "/api/admin/products":
            u = self.require("admin", write=True)
            return u and self.api_create_product()
        m = re.fullmatch(r"/api/admin/products/(prd_[a-z0-9_]{3,40})/image", p)
        if m:
            u = self.require("admin", write=True)
            return u and self.api_upload_image(m.group(1))
        if p == "/api/admin/users":
            u = self.require("owner", write=True)
            return u and self.api_create_user()
        self.json_out(404, {"error": "Not found."})

    def do_PATCH(self):
        p = self.path_only()
        m = re.fullmatch(r"/api/admin/applications/(\d+)", p)
        if m:
            u = self.require("reviewer", write=True)
            return u and self.api_update_application(int(m.group(1)), u)
        m = re.fullmatch(r"/api/admin/products/(prd_[a-z0-9_]{3,40})", p)
        if m:
            u = self.require("admin", write=True)
            return u and self.api_update_product(m.group(1))
        m = re.fullmatch(r"/api/admin/users/(\d+)", p)
        if m:
            u = self.require("owner", write=True)
            return u and self.api_update_user(int(m.group(1)), u)
        self.json_out(404, {"error": "Not found."})

    def list_directory(self, path):
        self.send_error(404)
        return None

    # ---------- public API
    def api_products(self):
        with db() as c:
            rows = c.execute("SELECT * FROM products WHERE active = 1 ORDER BY sort_order, name").fetchall()
        self.json_out(200, {
            "products": [public_product(r) for r in rows],
            "site": {"privacy_url": env("PRIVACY_URL", ""), "terms_url": env("TERMS_URL", ""),
                     "contact_email": env("PUBLIC_CONTACT_EMAIL", "")}})

    def api_apply(self):
        d = self.json_in()
        if d is None:
            return self.json_out(400, {"error": "Invalid request."})
        if clean(d.get("nl_hp_field"), 200):  # honeypot: invisible to people
            return self.json_out(400, {"error": "Submission rejected."})
        if not isinstance(d.get("elapsed_ms"), (int, float)) or d["elapsed_ms"] < 2500:
            return self.json_out(400, {"error": "That was quick! Please review your details and submit again."})
        if rate_limited("apply:" + self.ip(), 5, 3600):
            return self.json_out(429, {"error": "Too many applications from this connection. Please try again later."})
        app = {"full_name": clean(d.get("full_name"), 100), "email": clean(d.get("email"), 254).lower(),
               "profile_url": clean(d.get("profile_url"), 300), "product_id": clean(d.get("product_id"), 50)}
        err = {}
        if len(app["full_name"]) < 2:
            err["full_name"] = "Please enter your full name."
        if not EMAIL_RE.match(app["email"]):
            err["email"] = "Please enter a valid email address."
        if not valid_url(app["profile_url"]):
            err["profile_url"] = "Please enter a full link starting with https://, or leave it empty."
        if d.get("consent") is not True:
            err["consent"] = "Please agree so we can review your application."
        with db() as c:
            prod = c.execute("SELECT * FROM products WHERE id = ? AND active = 1", (app["product_id"],)).fetchone()
            if not prod:
                err["product_id"] = "Please choose a product."
            if err:
                return self.json_out(422, {"error": "Please check the highlighted fields.", "fields": err})
            dup = c.execute("""SELECT id FROM applications WHERE email = ? AND product_id = ?
                               AND status != 'rejected' LIMIT 1""", (app["email"], prod["id"])).fetchone()
            if dup:
                return self.json_out(200, {"ok": True, "duplicate": True, "product_name": prod["name"]})
            ts = now_iso()
            cur = c.execute("""INSERT INTO applications (created_at,updated_at,full_name,email,profile_url,product_id,
                               product_name_snapshot,price_cents_snapshot,commission_bps_snapshot,consent_at,status)
                               VALUES (?,?,?,?,?,?,?,?,?,?,'new')""",
                            (ts, ts, app["full_name"], app["email"], app["profile_url"], prod["id"], prod["name"],
                             prod["price_cents"], prod["commission_bps"], ts))
            app_id = cur.lastrowid
            c.execute("INSERT INTO application_events (application_id,at,from_status,to_status) VALUES (?,?,NULL,'new')",
                      (app_id, ts))
        # Saved and committed. Notify in the background so the applicant isn't kept waiting on SMTP.
        threading.Thread(target=notify_new_application, args=(app_id, app, dict(prod)), daemon=True).start()
        in_background(sync_application_to_sheet, app_id)
        self.json_out(201, {"ok": True, "product_name": prod["name"]})

    # ---------- auth API
    def api_login(self):
        if not self.same_origin_write():
            return self.json_out(403, {"error": "Request blocked."})
        d = self.json_in() or {}
        email = clean(d.get("email"), 254).lower()
        pw = d.get("password") if isinstance(d.get("password"), str) else ""
        if rate_limited("login-ip:" + self.ip(), 20, 900) or rate_limited("login-user:" + email, 8, 900):
            return self.json_out(429, {"error": "Too many sign-in attempts. Try again in 15 minutes."})
        with db() as c:
            u = c.execute("SELECT * FROM users WHERE email = ? AND active = 1", (email,)).fetchone()
            ok = check_password(pw, u["password_hash"] if u else _DUMMY_HASH) and u is not None
            if not ok:
                return self.json_out(401, {"error": "Email or password is incorrect."})
            token = secrets.token_urlsafe(32)
            exp = (datetime.now(timezone.utc) + timedelta(hours=SESSION_HOURS)).replace(microsecond=0).isoformat()
            c.execute("INSERT INTO sessions (token_hash,user_id,created_at,expires_at) VALUES (?,?,?,?)",
                      (token_hash(token), u["id"], now_iso(), exp))
            c.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now_iso(), u["id"]))
        cookie = (f"nl_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_HOURS * 3600}"
                  + ("; Secure" if COOKIE_SECURE else ""))
        self.json_out(200, {"ok": True}, {"Set-Cookie": cookie})

    def api_logout(self):
        t = self.session_token()
        if t:
            with db() as c:
                c.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(t),))
        self.json_out(200, {"ok": True},
                      {"Set-Cookie": "nl_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
                                     + ("; Secure" if COOKIE_SECURE else "")})

    # ---------- applications API
    def api_list_applications(self):
        with db() as c:
            rows = [dict(r) for r in c.execute(
                """SELECT a.*, p.name AS product_name, p.onboarding_url <> '' AS has_onboarding_url
                   FROM applications a JOIN products p ON p.id = a.product_id ORDER BY a.id DESC""")]
            events, emails = {}, {}
            for e in c.execute("""SELECT e.*, u.email AS actor FROM application_events e
                                  LEFT JOIN users u ON u.id = e.actor_user_id ORDER BY e.id"""):
                events.setdefault(e["application_id"], []).append(dict(e))
            for e in c.execute("SELECT * FROM email_log WHERE application_id IS NOT NULL ORDER BY id"):
                emails.setdefault(e["application_id"], []).append(dict(e))
            syncs = {}
            for e in c.execute("SELECT * FROM sheet_sync_log WHERE application_id IS NOT NULL ORDER BY id"):
                syncs.setdefault(e["application_id"], []).append(dict(e))
        for r in rows:
            r["history"], r["emails"], r["sheet_syncs"] = events.get(r["id"], []), emails.get(r["id"], []), syncs.get(r["id"], [])
        self.json_out(200, {"applications": rows})

    def api_update_application(self, app_id, user):
        d = self.json_in()
        if d is None:
            return self.json_out(400, {"error": "Invalid request."})
        status, notes = d.get("status"), d.get("admin_notes")
        if status is not None and status not in STATUSES:
            return self.json_out(422, {"error": "Unknown status."})
        ts = now_iso()
        changed = False
        with db() as c:
            row = c.execute("SELECT status FROM applications WHERE id = ?", (app_id,)).fetchone()
            if not row:
                return self.json_out(404, {"error": "Application not found."})
            if status is not None and status != row["status"]:
                changed = True
                c.execute("UPDATE applications SET status = ?, updated_at = ? WHERE id = ?", (status, ts, app_id))
                c.execute("""INSERT INTO application_events (application_id,at,actor_user_id,from_status,to_status)
                             VALUES (?,?,?,?,?)""", (app_id, ts, user["id"], row["status"], status))
            if notes is not None:
                c.execute("UPDATE applications SET admin_notes = ?, updated_at = ? WHERE id = ?",
                          (clean(notes, 4000), ts, app_id))
        if changed:
            in_background(sync_status_to_sheet, app_id, status, ts)
        self.json_out(200, {"ok": True})

    def api_send_onboarding(self, app_id, user):
        with db() as c:
            a = c.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
            if not a:
                return self.json_out(404, {"error": "Application not found."})
            if a["status"] not in ("approved", "onboarding"):
                return self.json_out(409, {"error": "Approve the application before sending onboarding."})
            prod = c.execute("SELECT * FROM products WHERE id = ?", (a["product_id"],)).fetchone()
        missing = email_missing("onboarding")
        if missing:
            send_email("onboarding", a["email"], "", "", app_id)  # records the not_configured attempt
            return self.json_out(503, {"error": "Email isn't configured. Missing: " + ", ".join(missing), "missing": missing})
        status, detail = send_email("onboarding", a["email"], f"You're approved to promote {prod['name']}",
                                    onboarding_body(a, prod), app_id)
        if status != "sent":
            return self.json_out(502, {"error": "Email failed: " + detail})
        ts = now_iso()
        with db() as c:
            c.execute("UPDATE applications SET onboarding_sent_at = ?, updated_at = ? WHERE id = ?", (ts, ts, app_id))
            if a["status"] == "approved":
                c.execute("UPDATE applications SET status = 'onboarding' WHERE id = ?", (app_id,))
                c.execute("""INSERT INTO application_events (application_id,at,actor_user_id,from_status,to_status,note)
                             VALUES (?,?,?,'approved','onboarding','Onboarding email sent')""", (app_id, ts, user["id"]))
        if a["status"] == "approved":
            in_background(sync_status_to_sheet, app_id, "onboarding", ts)
        self.json_out(200, {"ok": True})

    def api_export(self):
        cols = ["id", "created_at", "status", "full_name", "email", "profile_url", "product_id",
                "product_name_snapshot", "price_cents_snapshot", "commission_bps_snapshot", "admin_notes"]
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(cols)
        with db() as c:
            for r in c.execute("SELECT * FROM applications ORDER BY id"):
                w.writerow([csv_safe(r[k]) for k in cols])
        body = buf.getvalue().encode("utf-8-sig")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="nexus-luma-applications.csv"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---------- products API
    def api_admin_products(self):
        with db() as c:
            rows = c.execute("""SELECT p.*, (SELECT COUNT(*) FROM applications a WHERE a.product_id = p.id) AS application_count
                                FROM products p ORDER BY p.sort_order, p.name""").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["gross_cents"] = gross_cents(r["price_cents"], r["commission_bps"])
            out.append(d)
        self.json_out(200, {"products": out})

    def api_create_product(self):
        d = self.json_in()
        if d is None:
            return self.json_out(400, {"error": "Invalid request."})
        fields, err = product_from_input(d)
        if err:
            return self.json_out(422, {"error": "Please check the highlighted fields.", "fields": err})
        pid = "prd_" + secrets.token_hex(6)
        ts = now_iso()
        fields.update(id=pid, created_at=ts, updated_at=ts, image_path="")
        cols = ", ".join(fields)
        with db() as c:
            c.execute(f"INSERT INTO products ({cols}) VALUES ({', '.join(':' + k for k in fields)})", fields)
        self.json_out(201, {"ok": True, "id": pid})

    def api_update_product(self, pid):
        d = self.json_in()
        if d is None:
            return self.json_out(400, {"error": "Invalid request."})
        fields, err = product_from_input(d, partial=True)
        if err:
            return self.json_out(422, {"error": "Please check the highlighted fields.", "fields": err})
        if not fields:
            return self.json_out(400, {"error": "Nothing to update."})
        fields["updated_at"] = now_iso()
        sets = ", ".join(f"{k} = :{k}" for k in fields)  # keys come from product_from_input's fixed whitelist
        with db() as c:
            cur = c.execute(f"UPDATE products SET {sets} WHERE id = :pid", dict(fields, pid=pid))
            if cur.rowcount == 0:
                return self.json_out(404, {"error": "Product not found."})
        self.json_out(200, {"ok": True})

    def api_upload_image(self, pid):
        raw = self.body_bytes(MAX_IMAGE)
        if raw is None:
            return self.json_out(413, {"error": "Image must be under 5 MB."})
        ext = next((e for sig, e in IMAGE_TYPES.items() if raw.startswith(sig)), None)
        if not ext and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            ext = "webp"
        if not ext:
            return self.json_out(415, {"error": "Use a PNG, JPG, or WebP image."})
        name = secrets.token_hex(16) + "." + ext
        with db() as c:
            old = c.execute("SELECT image_path FROM products WHERE id = ?", (pid,)).fetchone()
            if not old:
                return self.json_out(404, {"error": "Product not found."})
            with open(os.path.join(UPLOAD_DIR, name), "wb") as f:
                f.write(raw)
            c.execute("UPDATE products SET image_path = ?, updated_at = ? WHERE id = ?", ("/uploads/" + name, now_iso(), pid))
        m = UPLOAD_RE.match(old["image_path"] or "")
        if m:  # remove the replaced upload
            try:
                os.remove(os.path.join(UPLOAD_DIR, m.group(1)))
            except OSError:
                pass
        self.json_out(200, {"ok": True, "image_url": "/uploads/" + name})

    # ---------- users API (owner only)
    def api_list_users(self):
        with db() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT id, email, name, role, active, created_at, last_login_at FROM users ORDER BY id")]
        self.json_out(200, {"users": rows})

    def api_create_user(self):
        d = self.json_in() or {}
        email, name, role = clean(d.get("email"), 254).lower(), clean(d.get("name"), 80), d.get("role")
        pw = d.get("password") if isinstance(d.get("password"), str) else ""
        err = {}
        if not EMAIL_RE.match(email): err["email"] = "Enter a valid email."
        if role not in ROLES: err["role"] = "Choose a role."
        if len(pw) < 12: err["password"] = "Use at least 12 characters."
        if err:
            return self.json_out(422, {"error": "Please check the highlighted fields.", "fields": err})
        try:
            with db() as c:
                c.execute("INSERT INTO users (email,name,role,password_hash,created_at) VALUES (?,?,?,?,?)",
                          (email, name, role, hash_password(pw), now_iso()))
        except sqlite3.IntegrityError:
            return self.json_out(409, {"error": "A user with that email already exists."})
        self.json_out(201, {"ok": True})

    def api_update_user(self, uid, me):
        d = self.json_in() or {}
        if uid == me["id"] and (d.get("active") is False or d.get("role") not in (None, "owner")):
            return self.json_out(409, {"error": "You can't demote or deactivate your own account."})
        sets, vals = [], []
        if "role" in d:
            if d["role"] not in ROLES:
                return self.json_out(422, {"error": "Unknown role."})
            sets.append("role = ?"); vals.append(d["role"])
        if "active" in d:
            sets.append("active = ?"); vals.append(1 if d["active"] is True else 0)
        if "password" in d:
            if not isinstance(d["password"], str) or len(d["password"]) < 12:
                return self.json_out(422, {"error": "Use at least 12 characters."})
            sets.append("password_hash = ?"); vals.append(hash_password(d["password"]))
        if not sets:
            return self.json_out(400, {"error": "Nothing to update."})
        with db() as c:
            cur = c.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = ?", (*vals, uid))
            if cur.rowcount == 0:
                return self.json_out(404, {"error": "User not found."})
            if "active" in d or "password" in d or "role" in d:
                c.execute("DELETE FROM sessions WHERE user_id = ?", (uid,))  # force re-login with new rights
        self.json_out(200, {"ok": True})


def config_status():
    return {
        "email_notifications": {"configured": not email_missing("new_application_notice"),
                                "missing": email_missing("new_application_notice")},
        "onboarding_emails": {"configured": not email_missing("onboarding"), "missing": email_missing("onboarding")},
        "privacy_url_set": bool(env("PRIVACY_URL")),
        "cookie_secure": COOKIE_SECURE,
        "public_base_url_set": bool(env("PUBLIC_BASE_URL")),
        "google_sheets": {"configured": not sheets_missing(), "missing": sheets_missing()},
    }


# ------------------------------------------------------------------ CLI
def cli_create_user(email, role):
    if role not in ROLES:
        sys.exit(f"Role must be one of: {', '.join(ROLES)}")
    pw = getpass.getpass("Password (12+ characters): ")
    if len(pw) < 12 or pw != getpass.getpass("Repeat password: "):
        sys.exit("Passwords must match and be at least 12 characters.")
    init_db()
    with db() as c:
        c.execute("INSERT INTO users (email,name,role,password_hash,created_at) VALUES (?,?,?,?,?)",
                  (email.lower(), "", role, hash_password(pw), now_iso()))
    print(f"Created {role} {email}")


def cli_sync_sheet():
    """Push every stored application to the Google Sheet (existing rows are updated, not duplicated)."""
    init_db()
    missing = sheets_missing()
    if missing:
        sys.exit("Google Sheets sync isn't configured. Missing: " + ", ".join(missing))
    with db() as c:
        ids = [r[0] for r in c.execute("SELECT id FROM applications ORDER BY id")]
    ok = 0
    for i in ids:
        status, detail = sync_application_to_sheet(i)
        ok += status == "synced"
        print(f"  #{i}: {status} {detail}")
    print(f"Done: {ok}/{len(ids)} applications synced.")


def cli_export_products():
    """Write public/products.json (what /api/products returns) for static hosting such as Netlify.
    Uploaded product images are copied into public/assets/products/ so the static site can serve them."""
    import shutil
    init_db()
    out_dir = os.path.join(PUBLIC, "assets", "products")
    os.makedirs(out_dir, exist_ok=True)
    with db() as c:
        rows = c.execute("SELECT * FROM products WHERE active = 1 ORDER BY sort_order, name").fetchall()
    products = []
    for r in rows:
        p = public_product(r)
        m = UPLOAD_RE.match(r["image_path"] or "")
        if m:
            ext = m.group(1).rsplit(".", 1)[1]
            name = f"{r['id']}.{ext}"
            shutil.copyfile(os.path.join(UPLOAD_DIR, m.group(1)), os.path.join(out_dir, name))
            p["image_url"] = f"/assets/products/{name}"
        products.append(p)
    payload = {"products": products,
               "site": {"privacy_url": env("PRIVACY_URL", ""), "terms_url": env("TERMS_URL", ""),
                        "contact_email": env("PUBLIC_CONTACT_EMAIL", "")}}
    with open(os.path.join(PUBLIC, "products.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=1, ensure_ascii=False)
    print(f"Wrote public/products.json with {len(products)} products:")
    for p in products:
        print(f"  {p['id']:24} {p['name']}  {money(p['price_cents'])}  {pct(p['commission_bps'])}  image={p['image_url'] or '-'}")


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == "export-products":
        return cli_export_products()
    if len(sys.argv) >= 2 and sys.argv[1] == "sync-sheet":
        return cli_sync_sheet()
    if len(sys.argv) >= 2 and sys.argv[1] == "create-user":
        if len(sys.argv) != 4:
            sys.exit("Usage: python3 server.py create-user EMAIL ROLE   (ROLE: owner, admin, reviewer)")
        return cli_create_user(sys.argv[2], sys.argv[3])
    init_db()
    host, port = env("HOST", "127.0.0.1"), int(env("PORT", "8000"))
    with db() as c:
        users = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    cs = config_status()
    print(f"Nexus Luma Affiliate Hub:  http://{host}:{port}/")
    print(f"Admin dashboard:           http://{host}:{port}/admin")
    if not users:
        print("  ! No admin users yet. Set BOOTSTRAP_OWNER_EMAIL / BOOTSTRAP_OWNER_PASSWORD, "
              "or run: python3 server.py create-user you@example.com owner")
    if not cs["email_notifications"]["configured"]:
        print("  ! Email not configured. Missing: " + ", ".join(cs["email_notifications"]["missing"]))
    if not cs["google_sheets"]["configured"]:
        print("  ! Google Sheets sync not configured. Missing: " + ", ".join(cs["google_sheets"]["missing"]))
    srv = ThreadingHTTPServer((host, port), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
