import os, secrets, string, time, re, hmac, hashlib, threading, collections
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlparse

from fastapi import FastAPI, Request, Form, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse, PlainTextResponse
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from sqlalchemy import create_engine, text, Column, Integer, String, Boolean, DateTime, UniqueConstraint
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker, declarative_base, Session

def _load_local_env():
    # Production (Render) uses real env vars. Local dev loads .env.local/.env if present.
    for name in (".env.local", ".env"):
        path = os.path.join(os.path.dirname(__file__), name)
        if not os.path.exists(path):
            continue
        for raw in open(path, "r", encoding="utf-8", errors="ignore"):
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v

_load_local_env()

APP_NAME = os.getenv("APP_NAME", "Lucifer Panel")
OWNER_ID = os.getenv("OWNER_ID") or secrets.token_hex(8)
APP_VERSION = os.getenv("APP_VERSION", "1.0")
ADMIN_USER = os.getenv("ADMIN_USER", "zorvex")
ADMIN_PASS = os.getenv("ADMIN_PASS", "zorvex123")
ADMIN_PASS_HASH = os.getenv("ADMIN_PASS_HASH", "").strip()
SECRET_KEY = os.getenv("SECRET_KEY") or secrets.token_hex(32)
SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "1" if os.getenv("RENDER") else "0") == "1"
SESSION_MAX_AGE = int(os.getenv("SESSION_MAX_AGE_SECONDS", "7200"))
LOGIN_MAX_FAILS = int(os.getenv("LOGIN_MAX_FAILS", "5"))
LOGIN_WINDOW_SECONDS = int(os.getenv("LOGIN_WINDOW_SECONDS", "900"))
LOGIN_LOCK_SECONDS = int(os.getenv("LOGIN_LOCK_SECONDS", "900"))
ADMIN_ALLOWED_IPS = {x.strip() for x in os.getenv("ADMIN_ALLOWED_IPS", "").split(",") if x.strip()}
TRUST_PROXY_HEADERS = os.getenv("TRUST_PROXY_HEADERS", "1" if os.getenv("RENDER") else "0") == "1"
DB_URL = os.getenv("DATABASE_URL", "sqlite:///./data.db")
if DB_URL.startswith("postgres://"):
    DB_URL = DB_URL.replace("postgres://", "postgresql://", 1)
# Render gives postgres://; SQLAlchemy expects postgresql://

_connect_args = {"check_same_thread": False} if DB_URL.startswith("sqlite") else {}
if DB_URL.startswith("postgresql") and "sslmode=" not in DB_URL and os.getenv("DB_SSL", "1") != "0":
    _connect_args["sslmode"] = "require"

_engine_kwargs = dict(connect_args=_connect_args, pool_pre_ping=True)
if DB_URL.startswith("postgresql"):
    _engine_kwargs.update(pool_recycle=300, pool_size=5, max_overflow=5)
engine = create_engine(DB_URL, **_engine_kwargs)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base = declarative_base()

class AppConfig(Base):
    __tablename__ = "app_config"
    id = Column(Integer, primary_key=True, default=1)
    owner_id = Column(String, default="")
    app_name = Column(String, default="")
    app_version = Column(String, default="1.0")
    update_version_code = Column(Integer, nullable=True)
    update_version_name = Column(String, default="")
    update_apk_url = Column(String, default="")
    update_message = Column(String, default="")
    update_force = Column(Boolean, default=False)
    maintenance = Column(Boolean, default=False)
    maintenance_message = Column(String, default="")
    notice = Column(String, default="")
    notice_at = Column(DateTime, nullable=True)

class LicenseKey(Base):
    __tablename__ = "keys"
    id = Column(Integer, primary_key=True)
    key = Column(String, unique=True, index=True)
    note = Column(String, default="")
    duration_days = Column(Integer, default=30)  # 0 = lifetime
    duration_minutes = Column(Integer, nullable=True)  # set = exact validity (overrides days)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    activated_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    hwid = Column(String, default="", index=True)
    banned = Column(Boolean, default=False)
    uses = Column(Integer, default=0)

class SessionRow(Base):
    __tablename__ = "sessions"
    id = Column(Integer, primary_key=True)
    sessionid = Column(String, unique=True, index=True)
    hwid = Column(String, default="")
    key = Column(String, default="")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

class AuditLog(Base):
    __tablename__ = "audit_logs"
    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    action = Column(String, default="", index=True)
    actor = Column(String, default="")
    ip = Column(String, default="")
    detail = Column(String, default="")

class LoginAttempt(Base):
    __tablename__ = "login_attempts"
    __table_args__ = (UniqueConstraint("ip", "username", name="uq_login_ip_user"),)
    id = Column(Integer, primary_key=True)
    ip = Column(String(64), index=True)
    username = Column(String(128), index=True)
    failures = Column(Integer, default=0)
    window_start = Column(Integer, default=0)
    locked_until = Column(Integer, default=0)

Base.metadata.create_all(engine)

def _migrate():
    with engine.begin() as conn:
        def _cols(table):
            if engine.dialect.name == "sqlite":
                rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
                return {r[1] for r in rows}
            rows = conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name=:t"), {"t": table}).fetchall()
            return {r[0] for r in rows}

        cols = _cols("keys")
        if "note" not in cols:
            conn.execute(text("ALTER TABLE keys ADD COLUMN note VARCHAR DEFAULT ''"))
        if "duration_minutes" not in cols:
            conn.execute(text("ALTER TABLE keys ADD COLUMN duration_minutes INTEGER"))

        acol = _cols("app_config")
        add = [
            ("update_version_code", "INTEGER"),
            ("update_version_name", "VARCHAR DEFAULT ''"),
            ("update_apk_url", "VARCHAR DEFAULT ''"),
            ("update_message", "VARCHAR DEFAULT ''"),
            ("update_force", "BOOLEAN DEFAULT FALSE"),
            ("maintenance", "BOOLEAN DEFAULT FALSE"),
            ("maintenance_message", "VARCHAR DEFAULT ''"),
            ("notice", "VARCHAR DEFAULT ''"),
            ("notice_at", "TIMESTAMP"),
        ]
        for name, typ in add:
            if name not in acol:
                conn.execute(text(f"ALTER TABLE app_config ADD COLUMN {name} {typ}"))

_migrate()

app = FastAPI(title=APP_NAME, docs_url=None, redoc_url=None, openapi_url=None)
templates = Jinja2Templates(directory="templates")

def _is_admin(request: Request) -> bool:
    ts = request.session.get("ts")
    if not request.session.get("admin") or not isinstance(ts, (int, float)):
        return False
    age = int(time.time()) - int(ts)
    if age > SESSION_MAX_AGE:
        request.session.clear()
        return False
    # re-check IP pin (best effort)
    pinned = request.session.get("ip")
    ip = client_ip(request)
    if pinned and pinned != ip:
        request.session.clear()
        return False
    return True

def admin_required(request: Request):
    if not _is_admin(request):
        return RedirectResponse("/admin/login", status_code=302)
    if ADMIN_ALLOWED_IPS and client_ip(request) not in ADMIN_ALLOWED_IPS:
        return PlainTextResponse("Forbidden", status_code=403)
    return None

def _login_blocked(ip: str, username: str, d: Session) -> int:
    # DB-backed + in-memory. Returns remaining seconds if blocked.
    now_ts = int(time.time())
    key = f"login:{ip}:{username.lower()[:64]}"
    if RL.is_blocked(key):
        return 60
    row = d.query(LoginAttempt).filter_by(ip=ip[:64], username=username.lower()[:128]).first()
    if row and row.locked_until and row.locked_until > now_ts:
        return max(1, row.locked_until - now_ts)
    return 0

def _record_login_failure(ip: str, username: str, d: Session):
    now_ts = int(time.time())
    key = f"login:{ip}:{username.lower()[:64]}"
    RL.note_failure(key, LOGIN_MAX_FAILS, LOGIN_WINDOW_SECONDS)
    row = d.query(LoginAttempt).filter_by(ip=ip[:64], username=username.lower()[:128]).first()
    if not row:
        row = LoginAttempt(ip=ip[:64], username=username.lower()[:128], failures=0, window_start=now_ts, locked_until=0)
        d.add(row)
    if now_ts - int(row.window_start or 0) > LOGIN_WINDOW_SECONDS:
        row.failures = 0
        row.window_start = now_ts
        row.locked_until = 0
    row.failures = int(row.failures or 0) + 1
    if row.failures >= LOGIN_MAX_FAILS:
        row.locked_until = now_ts + LOGIN_LOCK_SECONDS
        row.failures = 0
        row.window_start = now_ts
    d.commit()

def _clear_login_failures(ip: str, username: str, d: Session):
    key = f"login:{ip}:{username.lower()[:64]}"
    RL.reset(key)
    row = d.query(LoginAttempt).filter_by(ip=ip[:64], username=username.lower()[:128]).first()
    if row:
        row.failures = 0
        row.locked_until = 0
        row.window_start = int(time.time())
        d.commit()

def _rate_limit(request: Request, bucket: str, limit: int, window: int):
    ip = client_ip(request)
    if not RL.allow(f"{bucket}:{ip}", limit, window):
        raise HTTPException(status_code=429, detail="Too many requests. Try again later.")

def _safe_next(next_url: str) -> str:
    if not next_url:
        return "/admin"
    if next_url.startswith("/") and not next_url.startswith("//"):
        return next_url
    return "/admin"

@app.middleware("http")
async def security_middleware(request: Request, call_next):
    path = request.url.path
    ip = client_ip(request)

    if path.startswith("/admin") and ADMIN_ALLOWED_IPS and ip not in ADMIN_ALLOWED_IPS:
        return PlainTextResponse("Forbidden", status_code=403)

    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        raw_len = request.headers.get("content-length", "")
        if raw_len.isdigit() and int(raw_len) > 1_000_000:
            return PlainTextResponse("Payload too large", status_code=413)

        if path.startswith("/admin"):
            # CSRF/origin guard
            site = (request.headers.get("sec-fetch-site") or "").lower()
            if site == "cross-site" and not TRUST_PROXY_HEADERS:
                return PlainTextResponse("Cross-site request blocked", status_code=403)
            origin = request.headers.get("origin")
            if origin:
                # Resolve effective host (trust proxy headers if configured)
                host = request.headers.get("host", "")
                if TRUST_PROXY_HEADERS:
                    xfhost = request.headers.get("x-forwarded-host", "")
                    if xfhost:
                        host = xfhost.split(",")[0].strip()
                try:
                    origin_host = urlparse(origin).netloc.lower()
                except Exception:
                    origin_host = ""
                # Normalize: strip default ports, lowercase
                def _norm(h: str) -> str:
                    h = h.lower().strip()
                    if h.endswith(":443") or h.endswith(":80"):
                        h = h.rsplit(":", 1)[0]
                    return h
                if origin == "null" or not origin_host:
                    pass  # null origin = direct/sandboxed request, skip origin check
                elif _norm(origin_host) != _norm(host):
                    return PlainTextResponse("Origin mismatch", status_code=403)

            if path != "/admin/login":
                if not _is_admin(request):
                    return RedirectResponse("/admin/login", status_code=302)
                if not RL.allow(f"adminpost:{ip}", 120, 60):
                    return PlainTextResponse("Too many requests", status_code=429, headers={"Retry-After": "60"})

    # central auth gate for admin pages
    if path.startswith("/admin") and path != "/admin/login" and request.method == "GET":
        if not _is_admin(request):
            return RedirectResponse("/admin/login", status_code=302)

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; connect-src 'self'; font-src 'self'; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    )
    if path.startswith("/admin"):
        response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    if path.startswith("/admin") or path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
    if request.url.scheme == "https" or (request.headers.get("x-forwarded-proto") or "").lower() == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response

# SessionMiddleware must be outermost so request.session is available in the guard above.
app.add_middleware(
    SessionMiddleware,
    secret_key=SECRET_KEY,
    same_site="lax",
    https_only=SESSION_COOKIE_SECURE,
    max_age=SESSION_MAX_AGE,
)

def db():
    d = SessionLocal()
    try:
        yield d
    finally:
        d.close()

def now():
    return datetime.now(timezone.utc)

def _naive_utc(dt):
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(timezone.utc).replace(tzinfo=None)

def _aware_utc(dt):
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)

def client_ip(request: Request) -> str:
    if TRUST_PROXY_HEADERS:
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            return xff.split(",")[0].strip()[:64] or "unknown"
    return (request.client.host if request.client else "unknown")[:64]

def hash_password(password: str, iterations: int = 260000) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${dk.hex()}"

def verify_password(password: str, stored: str) -> bool:
    if not stored:
        return False
    if stored.startswith("pbkdf2_sha256$"):
        try:
            _, it_raw, salt, digest = stored.split("$", 3)
            iterations = int(it_raw)
            calc = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), iterations).hex()
            return hmac.compare_digest(calc, digest)
        except Exception:
            return False
    return hmac.compare_digest(password, stored)

def verify_admin_password(password: str) -> bool:
    return verify_password(password, ADMIN_PASS_HASH or ADMIN_PASS)

class RateLimiter:
    def __init__(self):
        self.events = {}
        self.blocked = {}
        self.lock = threading.Lock()

    def _prune(self, now_value):
        if len(self.events) < 5000:
            return
        stale = [k for k, q in self.events.items() if not q or q[-1] <= now_value - 3600]
        for k in stale:
            self.events.pop(k, None)
        stale_b = [k for k, until in self.blocked.items() if until <= now_value]
        for k in stale_b:
            self.blocked.pop(k, None)

    def allow(self, key: str, limit: int, window: int) -> bool:
        now_value = time.monotonic()
        with self.lock:
            self._prune(now_value)
            q = self.events.setdefault(key, collections.deque())
            while q and q[0] <= now_value - window:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now_value)
            return True

    def note_failure(self, key: str, limit: int, window: int):
        now_value = time.monotonic()
        with self.lock:
            q = self.events.setdefault(key, collections.deque())
            while q and q[0] <= now_value - window:
                q.popleft()
            q.append(now_value)
            if len(q) >= limit:
                self.blocked[key] = now_value + window

    def is_blocked(self, key: str) -> bool:
        now_value = time.monotonic()
        with self.lock:
            until = self.blocked.get(key, 0)
            if until <= now_value:
                self.blocked.pop(key, None)
                return False
            return True

    def reset(self, key: str):
        with self.lock:
            self.events.pop(key, None)
            self.blocked.pop(key, None)

RL = RateLimiter()

def audit(d: Session, action: str, request: Request, detail: str = ""):
    try:
        d.add(AuditLog(
            action=action[:64],
            actor=ADMIN_USER[:64],
            ip=client_ip(request),
            detail=(detail or "")[:500],
        ))
        d.commit()
    except Exception:
        d.rollback()

def ensure_config(d: Session):
    c = d.get(AppConfig, 1)
    if not c:
        c = AppConfig(id=1, owner_id=OWNER_ID, app_name=APP_NAME, app_version=APP_VERSION)
        d.add(c); d.commit(); d.refresh(c)
    else:
        # Keep config in sync with env vars (for rebranding)
        changed = False
        if c.app_name != APP_NAME:
            c.app_name = APP_NAME; changed = True
        if c.owner_id != OWNER_ID and OWNER_ID:
            c.owner_id = OWNER_ID; changed = True
        if c.app_version != APP_VERSION:
            c.app_version = APP_VERSION; changed = True
        if changed:
            d.commit()
    return c

KEY_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{3,63}$')


def gen_key(prefix="ZRVX", days=30):
    rand = ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(16))
    return f"{prefix}-{rand[:4]}-{rand[4:8]}-{rand[8:12]}-{rand[12:16]}"


def normalize_custom_key(raw: str) -> str:
    key = (raw or "").strip()
    if not key:
        return ""
    if not KEY_RE.match(key):
        raise ValueError("Custom key must be 4-64 chars: letters, numbers, dash, underscore, dot")
    return key


# ---- Pricing plans (admin selects a plan -> key with that exact validity) ----
PLANS = [
    {"id": "hour",  "name": "Quick",   "price": 11, "minutes": 60,    "tag": "1 hour",  "badge": "",        "perks": ["1 device bind", "Instant activation"]},
    {"id": "day",   "name": "Day",     "price": 19, "minutes": 1440,  "tag": "1 day",   "badge": "",        "perks": ["1 device bind", "Full feature access"]},
    {"id": "trio",  "name": "3-Day",   "price": 29, "minutes": 4320,  "tag": "3 days",  "badge": "",        "perks": ["1 device bind", "HWID reset on request"]},
    {"id": "week",  "name": "Weekly",  "price": 49, "minutes": 10080, "tag": "7 days",  "badge": "Popular", "perks": ["1 device bind", "Priority support"]},
    {"id": "month", "name": "Monthly", "price": 99, "minutes": 40320, "tag": "28 days", "badge": "Best value","perks": ["1 device bind", "Priority support"]},
]
PLAN_MAP = {p["id"]: p for p in PLANS}


def is_lifetime(k) -> bool:
    if k.duration_minutes is not None:
        return int(k.duration_minutes) == 0
    return int(k.duration_days or 0) == 0


def duration_minutes_of(k) -> int:
    if k.duration_minutes is not None:
        return int(k.duration_minutes)
    return int(k.duration_days or 0) * 1440


def fmt_duration(minutes: int) -> str:
    minutes = int(minutes or 0)
    if minutes == 0:
        return "Lifetime"
    if minutes % 1440 == 0:
        d = minutes // 1440
        return f"{d} day" + ("s" if d != 1 else "")
    if minutes % 60 == 0:
        h = minutes // 60
        return f"{h} hour" + ("s" if h != 1 else "")
    return f"{minutes} min"


def fmt_left(seconds: int) -> str:
    seconds = max(0, int(seconds or 0))
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d > 0:
        return f"{d}d {h}h"
    if h > 0:
        return f"{h}h {m}m"
    if m > 0:
        return f"{m}m"
    return "expired"


def split_duration(minutes: int):
    minutes = int(minutes or 0)
    if minutes and minutes % 1440 == 0:
        return minutes // 1440, "days"
    if minutes and minutes % 60 == 0:
        return minutes // 60, "hours"
    return minutes, "minutes"


def key_status(k: LicenseKey):
    if k.banned:
        return "banned"
    exp = k.expires_at
    if exp is None:
        return "unused" if not k.activated_at else "active"
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if now() > exp:
        return "expired"
    return "active" if k.activated_at else "unused"

def timeleft_seconds(k: LicenseKey):
    if is_lifetime(k):
        return 315360000  # 10 years
    exp = k.expires_at
    if not exp:
        return duration_minutes_of(k) * 60
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    left = int((exp - now()).total_seconds())
    return max(0, left)

def require_admin(request: Request):
    if not request.session.get("admin"):
        raise HTTPException(status_code=302, headers={"Location": "/admin/login"})

@app.get("/", response_class=HTMLResponse)
def home(request: Request, d: Session = Depends(db)):
    c = ensure_config(d)
    total = d.query(LicenseKey).count()
    active = d.query(LicenseKey).filter(LicenseKey.banned == False).count()
    return templates.TemplateResponse("home.html", {"request": request, "app_name": c.app_name, "owner_id": c.owner_id, "total": total, "active": active, "maintenance": bool(c.maintenance), "maintenance_message": c.maintenance_message or ""})

@app.get("/health")
def health(d: Session = Depends(db)):
    try:
        d.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    payload = {
        "ok": db_ok,
        "app": APP_NAME,
        "db": "ok" if db_ok else "error",
        "db_kind": "postgresql" if DB_URL.startswith("postgresql") else "sqlite",
        "ts": int(time.time()),
    }
    try:
        c = ensure_config(d)
        payload["maintenance"] = bool(c.maintenance)
    except Exception:
        pass
    return JSONResponse(payload, status_code=200 if db_ok else 503)

# Update manifest for APK (GitHubUpdater-compatible).
# Override with env vars when you publish a new build.
UPDATE_VERSION_CODE = int(os.getenv("UPDATE_VERSION_CODE", "29"))
UPDATE_VERSION_NAME = os.getenv("UPDATE_VERSION_NAME", "2.0.8")
UPDATE_APK_URL = os.getenv(
    "UPDATE_APK_URL",
    "https://github.com/sid238/zorvex-auth/releases/download/v2.0.8/Zorvex_2.0.8.apk",
)
UPDATE_MESSAGE = os.getenv("UPDATE_MESSAGE", "Zorvex panel update available.")

def _update_payload(d: Session):
    c = ensure_config(d)
    vc = c.update_version_code if c.update_version_code is not None else UPDATE_VERSION_CODE
    vn = c.update_version_name or UPDATE_VERSION_NAME
    url = c.update_apk_url or UPDATE_APK_URL
    msg = c.update_message or UPDATE_MESSAGE
    force = bool(c.update_force)
    return {
        "versionCode": int(vc),
        "versionName": vn,
        "url": url,
        "message": msg,
        "force": force,
        "inAppDownload": True,
    }

@app.get("/update.json")
def update_manifest(d: Session = Depends(db)):
    return JSONResponse(_update_payload(d))

@app.get("/update-api.json")
def update_api_manifest(d: Session = Depends(db)):
    return JSONResponse(_update_payload(d))

@app.get("/downloads/latest.apk")
def download_latest(d: Session = Depends(db)):
    c = ensure_config(d)
    return RedirectResponse(c.update_apk_url or UPDATE_APK_URL, status_code=302)

@app.post("/admin/update-config")
def admin_update_config(
    request: Request,
    version_code: int = Form(...),
    version_name: str = Form(...),
    apk_url: str = Form(...),
    message: str = Form(""),
    force: bool = Form(False),
    d: Session = Depends(db),
):
    redir = admin_required(request)
    if redir: return redir
    c = ensure_config(d)
    c.update_version_code = max(0, int(version_code))
    c.update_version_name = (version_name or "")[:32]
    c.update_apk_url = (apk_url or "")[:512]
    c.update_message = (message or "")[:240]
    c.update_force = bool(force)
    d.commit()
    audit(d, "update_config", request, f"v{version_code} {c.update_apk_url[:80]}")
    return JSONResponse({"success": True, "versionCode": c.update_version_code, "url": c.update_apk_url})

# -------- KeyAuth-compatible API --------
@app.get("/api/1.3/")
def keyauth_api(request: Request, d: Session = Depends(db)):
    ip = client_ip(request)
    if not RL.allow(f"api:{ip}", 240, 60):
        return JSONResponse({"success": False, "message": "Too many requests. Try again later."}, status_code=429, headers={"Retry-After": "60"})

    c = ensure_config(d)
    t = (request.query_params.get("type") or "").lower()[:16]
    name = (request.query_params.get("name") or "")[:128]
    ownerid = (request.query_params.get("ownerid") or "")[:128]
    ver = (request.query_params.get("ver") or "")[:32]

    # constant-time identity check, reject empty/mismatched credentials
    if not ownerid or not hmac.compare_digest(ownerid, c.owner_id or ""):
        return JSONResponse({"success": False, "message": "Invalid application"})
    if not name or not hmac.compare_digest(name, c.app_name or ""):
        return JSONResponse({"success": False, "message": "Invalid application"})
    if ver and c.app_version and not hmac.compare_digest(ver, c.app_version):
        return JSONResponse({"success": False, "message": "Invalid application version"})

    if t == "notice":
        vc = c.update_version_code if c.update_version_code is not None else UPDATE_VERSION_CODE
        return JSONResponse({
            "success": True,
            "maintenance": bool(c.maintenance),
            "maintenance_message": c.maintenance_message or "",
            "notice": c.notice or "",
            "notice_at": int(_aware_utc(c.notice_at).timestamp()) if c.notice_at else 0,
            "versionCode": int(vc),
            "versionName": c.update_version_name or UPDATE_VERSION_NAME,
            "apkUrl": c.update_apk_url or UPDATE_APK_URL,
            "message": c.update_message or UPDATE_MESSAGE,
            "force": bool(c.update_force),
        })

    if t == "init":
        if not RL.allow(f"init:{ip}", 30, 600):
            return JSONResponse({"success": False, "message": "Too many sessions. Try again later."}, status_code=429, headers={"Retry-After": "60"})
        sid = secrets.token_hex(32)
        d.add(SessionRow(sessionid=sid))
        try:
            cutoff = _naive_utc(now() - timedelta(hours=24))
            d.query(SessionRow).filter(SessionRow.created_at < cutoff).delete(synchronize_session=False)
        except Exception:
            pass
        d.commit()
        total = d.query(LicenseKey).count()
        return JSONResponse({
            "success": True,
            "sessionid": sid,
            "appinfo": {"name": c.app_name, "version": c.app_version, "numUsers": str(total), "numKeys": str(total)},
            "notice": c.notice or "",
            "maintenance": bool(c.maintenance),
            "maintenance_message": c.maintenance_message or "",
        })

    if t == "license":
        if RL.is_blocked(f"licfail:{ip}"):
            return JSONResponse({"success": False, "message": "Too many failed attempts. Try again later."}, status_code=429, headers={"Retry-After": "900"})
        if not RL.allow(f"lic:{ip}", 60, 60):
            return JSONResponse({"success": False, "message": "Too many requests. Try again later."}, status_code=429, headers={"Retry-After": "60"})
        if c.maintenance:
            return JSONResponse({"success": False, "message": c.maintenance_message or "Server is under maintenance. Please try again later."})

        key = (request.query_params.get("key") or "").strip()
        hwid = (request.query_params.get("hwid") or "").strip()
        sessionid = (request.query_params.get("sessionid") or "").strip()
        if not key or len(key) > 128 or not sessionid or len(sessionid) > 128:
            return JSONResponse({"success": False, "message": "Invalid request"})
        if not hwid or len(hwid) < 6 or len(hwid) > 128:
            RL.note_failure(f"licfail:{ip}", 10, 900)
            return JSONResponse({"success": False, "message": "HWID required"})

        srow = d.query(SessionRow).filter_by(sessionid=sessionid).first()
        if not srow:
            RL.note_failure(f"licfail:{ip}", 10, 900)
            return JSONResponse({"success": False, "message": "Invalid session"})
        created = _aware_utc(srow.created_at)
        if created and now() - created > timedelta(hours=24):
            d.delete(srow); d.commit()
            RL.note_failure(f"licfail:{ip}", 10, 900)
            return JSONResponse({"success": False, "message": "Session expired"})

        k = d.query(LicenseKey).filter_by(key=key).with_for_update().first()
        if not k:
            RL.note_failure(f"licfail:{ip}", 10, 900)
            return JSONResponse({"success": False, "message": "Invalid or expired key"})
        if k.banned:
            RL.note_failure(f"licfail:{ip}", 10, 900)
            return JSONResponse({"success": False, "message": "Invalid or expired key"})
        exp = _aware_utc(k.expires_at)
        if exp and now() > exp:
            RL.note_failure(f"licfail:{ip}", 10, 900)
            return JSONResponse({"success": False, "message": "Invalid or expired key"})

        # HWID lock: bound key must match exactly; empty HWID is not a bypass.
        if k.hwid:
            if not hmac.compare_digest(k.hwid, hwid):
                RL.note_failure(f"licfail:{ip}", 10, 900)
                return JSONResponse({"success": False, "message": "HWID mismatch. Ask admin for reset."})
        else:
            k.hwid = hwid

        if not k.activated_at:
            k.activated_at = now()
            k.expires_at = None if is_lifetime(k) else now() + timedelta(minutes=duration_minutes_of(k))
        k.uses = (k.uses or 0) + 1
        srow.hwid = hwid
        srow.key = key
        try:
            d.commit()
        except Exception:
            d.rollback()
            return JSONResponse({"success": False, "message": "Try again"})
        RL.reset(f"licfail:{ip}")
        left = timeleft_seconds(k)
        return JSONResponse({
            "success": True,
            "message": "Logged in",
            "info": {
                "username": "user",
                "subscriptions": [{"subscription": "default", "expiry": str(int(k.expires_at.timestamp())) if k.expires_at else "never", "timeleft": left}],
                "ip": ip,
                "hwid": k.hwid,
                "createdate": str(int(k.created_at.timestamp())) if k.created_at else "",
                "lastlogin": str(int(now().timestamp())),
            },
        })

    return JSONResponse({"success": False, "message": "Invalid request"})

@app.post("/admin/maintenance")
def admin_maintenance(
    request: Request,
    enabled: str = Form("0"),
    message: str = Form(""),
    d: Session = Depends(db),
):
    redir = admin_required(request)
    if redir: return redir
    c = ensure_config(d)
    c.maintenance = str(enabled).strip().lower() in ("1", "true", "on", "yes")
    c.maintenance_message = (message or "").strip()[:240]
    d.commit()
    audit(d, "maintenance", request, ("ON " if c.maintenance else "OFF ") + c.maintenance_message[:120])
    state = "ON" if c.maintenance else "OFF"
    return RedirectResponse(f"/admin?msg=Maintenance+{state}#maintenance", status_code=302)

@app.post("/admin/notice")
def admin_notice(
    request: Request,
    notice: str = Form(""),
    action: str = Form("send"),
    d: Session = Depends(db),
):
    redir = admin_required(request)
    if redir: return redir
    c = ensure_config(d)
    if (action or "").strip().lower() == "clear":
        c.notice = ""
        c.notice_at = None
        audit(d, "notice_clear", request, "")
        return RedirectResponse("/admin?msg=Notice+cleared#notice", status_code=302)
    text = (notice or "").strip()[:500]
    if not text:
        return RedirectResponse("/admin?err=Notice+text+required#notice", status_code=302)
    c.notice = text
    c.notice_at = now()
    d.commit()
    audit(d, "notice_send", request, text[:120])
    return RedirectResponse("/admin?msg=Notice+sent+to+all+users#notice", status_code=302)

# -------- Admin --------
@app.get("/admin/login", response_class=HTMLResponse)
def admin_login_page(request: Request):
    if _is_admin(request):
        return RedirectResponse("/admin", status_code=302)
    return templates.TemplateResponse("login.html", {"request": request, "error": request.query_params.get("err"), "app_name": APP_NAME})

@app.post("/admin/login")
def admin_login(request: Request, username: str = Form(...), password: str = Form(...), d: Session = Depends(db)):
    ip = client_ip(request)
    username = (username or "").strip()[:128]
    password = (password or "")[:256]
    if not RL.allow(f"login:{ip}", 10, 60):
        audit(d, "login_rate_limited", request, "too many requests")
        return templates.TemplateResponse("login.html", {"request": request, "error": "Too many attempts. Try again later.", "app_name": APP_NAME}, status_code=429)
    remaining = _login_blocked(ip, username, d)
    if remaining > 0:
        audit(d, "login_locked", request, f"user={username} wait={remaining}s")
        return templates.TemplateResponse("login.html", {"request": request, "error": "Too many failed attempts. Try again later.", "app_name": APP_NAME}, status_code=429)

    ok_user = hmac.compare_digest(username, ADMIN_USER)
    ok_pass = verify_admin_password(password)
    if ok_user and ok_pass:
        _clear_login_failures(ip, username, d)
        request.session.clear()
        request.session["admin"] = True
        request.session["u"] = ADMIN_USER
        request.session["ts"] = int(time.time())
        request.session["ip"] = ip
        request.session["ua"] = hashlib.sha256((request.headers.get("user-agent","")[:200]).encode()).hexdigest()[:16]
        audit(d, "login_ok", request, f"user={username}")
        return RedirectResponse("/admin", status_code=302)

    _record_login_failure(ip, username, d)
    audit(d, "login_fail", request, f"user={username}")
    return templates.TemplateResponse("login.html", {"request": request, "error": "Wrong username/password", "app_name": APP_NAME}, status_code=401)

@app.get("/admin/logout")
def admin_logout(request: Request, d: Session = Depends(db)):
    if _is_admin(request):
        audit(d, "logout", request, "admin logout")
    request.session.clear()
    return RedirectResponse("/admin/login", status_code=302)

@app.get("/admin", response_class=HTMLResponse)
def admin_dash(request: Request, d: Session = Depends(db)):
    redir = admin_required(request)
    if redir: return redir
    c = ensure_config(d)
    keys = d.query(LicenseKey).order_by(LicenseKey.id.desc()).limit(300).all()
    rows = []
    for k in keys:
        exp = _aware_utc(k.expires_at)
        status = "banned" if k.banned else ("expired" if exp and now() > exp else ("active" if k.activated_at else "unused"))
        left = timeleft_seconds(k) if status in ("active", "unused") else 0
        mins = duration_minutes_of(k)
        dur_num, dur_unit = split_duration(mins)
        if exp:
            expires_str = exp.strftime('%d %b %Y · %H:%M')
        elif is_lifetime(k):
            expires_str = "never"
        else:
            expires_str = "on first use"
        rows.append({
            "id": k.id, "key": k.key, "note": k.note or "", "status": status,
            "hwid": k.hwid or "", "uses": k.uses or 0,
            "created": k.created_at.strftime('%d %b %Y · %H:%M') if k.created_at else "",
            "expires": expires_str,
            "valid": fmt_duration(mins),
            "left": fmt_left(left) if status in ("active", "unused") else "—",
            "minutes": mins, "dur_num": dur_num, "dur_unit": dur_unit,
            "banned": bool(k.banned), "activated": bool(k.activated_at),
        })
    root = str(request.base_url).rstrip("/")
    if TRUST_PROXY_HEADERS:
        proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
        host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc).split(",")[0].strip()
        if proto and host:
            root = f"{proto}://{host}"
    audit_count = d.query(AuditLog).count()
    ctx = {
        "request": request,
        "app_name": c.app_name,
        "owner_id": c.owner_id,
        "app_version": c.app_version,
        "keys": rows,
        "plans": PLANS,
        "admin_user": ADMIN_USER,
        "total": len(rows),
        "api_base": root + "/api/1.3/",
        "root_url": root,
        "msg": request.query_params.get("msg", ""),
        "err": request.query_params.get("err", ""),
        "highlight": request.query_params.get("highlight", ""),
        "db_kind": "postgresql" if DB_URL.startswith("postgresql") else "sqlite",
        "audit_count": audit_count,
        "maintenance": bool(c.maintenance),
        "maintenance_message": c.maintenance_message or "",
        "notice": c.notice or "",
        "notice_at": c.notice_at.strftime('%d %b %Y · %H:%M') if c.notice_at else "",
        "update_vc": int(c.update_version_code or UPDATE_VERSION_CODE),
        "update_vn": c.update_version_name or UPDATE_VERSION_NAME,
        "update_url": c.update_apk_url or UPDATE_APK_URL,
        "update_msg": c.update_message or UPDATE_MESSAGE,
        "update_force": bool(c.update_force),
    }
    return templates.TemplateResponse("admin.html", ctx)

@app.post("/admin/create")
def admin_create(
    request: Request,
    amount: int = Form(1),
    days: int = Form(30),
    prefix: str = Form("ZRVX"),
    note: str = Form(""),
    custom_key: str = Form(""),
    days_custom_view: Optional[int] = Form(None),
    d: Session = Depends(db),
):
    redir = admin_required(request)
    if redir: return redir
    if (custom_key or "").strip() and days_custom_view is not None:
        days = days_custom_view
    days = max(0, min(36500, int(days)))
    note = (note or "").strip()[:240]
    try:
        wanted = normalize_custom_key(custom_key)
    except ValueError as exc:
        return RedirectResponse("/admin?err=" + str(exc).replace(" ", "+"), status_code=302)

    if wanted:
        exists = d.query(LicenseKey).filter_by(key=wanted).first()
        if exists:
            return RedirectResponse("/admin?err=That+custom+key+already+exists", status_code=302)
        k = LicenseKey(key=wanted, duration_days=days, note=note)
        d.add(k)
        try:
            d.commit(); d.refresh(k)
        except IntegrityError:
            d.rollback()
            return RedirectResponse("/admin?err=That+custom+key+already+exists", status_code=302)
        audit(d, "key_create_custom", request, f"key={wanted[:48]} days={days}")
        return RedirectResponse(f"/admin?msg=Custom+key+created&highlight={k.id}", status_code=302)

    amount = max(1, min(100, int(amount)))
    prefix = ''.join(ch for ch in prefix.upper() if ch.isalnum())[:8] or "ZRVX"
    batch = set()
    for _ in range(amount):
        for _try in range(12):
            key = gen_key(prefix, days)
            if key in batch or d.query(LicenseKey).filter_by(key=key).first():
                continue
            batch.add(key)
            d.add(LicenseKey(key=key, duration_days=days, note=note))
            break
    try:
        d.commit()
    except IntegrityError:
        d.rollback()
        return RedirectResponse("/admin?err=Could+not+create+keys", status_code=302)
    created = len(batch)
    audit(d, "key_create_random", request, f"count={created} days={days} prefix={prefix}")
    return RedirectResponse(f"/admin?msg={created}+keys+created", status_code=302)

@app.post("/admin/plan/{plan_id}")
def admin_plan_create(plan_id: str, request: Request, note: str = Form(""), custom_key: str = Form(""), d: Session = Depends(db)):
    redir = admin_required(request)
    if redir: return redir
    plan = PLAN_MAP.get(plan_id)
    if not plan:
        return RedirectResponse("/admin?err=Unknown+plan", status_code=302)
    minutes = int(plan["minutes"])
    label = f"Plan: {plan['name']} · ₹{plan['price']}"
    note = (note or "").strip()[:200]
    note_full = (label + (" · " + note if note else ""))[:240]
    try:
        wanted = normalize_custom_key(custom_key)
    except ValueError as exc:
        return RedirectResponse("/admin?err=" + str(exc).replace(" ", "+"), status_code=302)
    if wanted:
        if d.query(LicenseKey).filter_by(key=wanted).first():
            return RedirectResponse("/admin?err=That+custom+key+already+exists", status_code=302)
        k = LicenseKey(key=wanted, duration_minutes=minutes, duration_days=minutes // 1440, note=note_full)
        d.add(k)
        try:
            d.commit(); d.refresh(k)
        except IntegrityError:
            d.rollback()
            return RedirectResponse("/admin?err=Could+not+create+key", status_code=302)
        audit(d, "key_plan_create", request, f"plan={plan_id} price={plan['price']} key={wanted[:48]}")
        return RedirectResponse(f"/admin?msg=Generated+{plan['tag']}+key&highlight={k.id}#keys", status_code=302)
    for _try in range(12):
        key = gen_key("LUCIFER", minutes)
        if d.query(LicenseKey).filter_by(key=key).first():
            continue
        k = LicenseKey(key=key, duration_minutes=minutes, duration_days=minutes // 1440, note=note_full)
        d.add(k)
        try:
            d.commit(); d.refresh(k)
        except IntegrityError:
            d.rollback(); continue
        audit(d, "key_plan_create", request, f"plan={plan_id} price={plan['price']} key={key[:48]}")
        return RedirectResponse(f"/admin?msg=Generated+{plan['tag']}+key&highlight={k.id}#keys", status_code=302)
    return RedirectResponse("/admin?err=Could+not+create+key", status_code=302)


@app.post("/admin/edit/{key_id}")
def admin_edit(
    key_id: int,
    request: Request,
    note: str = Form(""),
    dur_num: str = Form("0"),
    dur_unit: str = Form("days"),
    hwid: str = Form(""),
    banned: Optional[str] = Form(None),
    recalc: Optional[str] = Form(None),
    d: Session = Depends(db),
):
    redir = admin_required(request)
    if redir: return redir
    k = d.get(LicenseKey, key_id)
    if not k:
        return RedirectResponse("/admin?err=Key+not+found", status_code=302)
    try:
        num = int(str(dur_num).strip() or "0")
    except ValueError:
        return RedirectResponse("/admin?err=Invalid+validity", status_code=302)
    num = max(0, min(365000, num))
    factor = {"minutes": 1, "hours": 60, "days": 1440}.get((dur_unit or "days").lower(), 1440)
    minutes = num * factor
    k.note = (note or "").strip()[:240]
    k.duration_minutes = minutes
    k.duration_days = minutes // 1440
    k.hwid = (hwid or "").strip()[:128]
    k.banned = banned not in (None, "", "0", "false", "False")
    if recalc:
        if minutes == 0:
            k.expires_at = None
        elif k.activated_at:
            k.expires_at = now() + timedelta(minutes=minutes)
    d.commit()
    audit(d, "key_edit", request, f"id={key_id} minutes={minutes} banned={k.banned}")
    return RedirectResponse(f"/admin?msg=Key+updated&highlight={key_id}#keys", status_code=302)


@app.post("/admin/reset-hwid/{key_id}")
def admin_reset_hwid(key_id: int, request: Request, d: Session = Depends(db)):
    redir = admin_required(request)
    if redir: return redir
    k = d.get(LicenseKey, key_id)
    if k:
        k.hwid = ""
        d.commit()
        audit(d, "key_reset_hwid", request, f"id={key_id}")
    return RedirectResponse("/admin?msg=HWID+reset" if k else "/admin?err=Key+not+found", status_code=302)

@app.post("/admin/ban/{key_id}")
def admin_ban(key_id: int, request: Request, d: Session = Depends(db)):
    redir = admin_required(request)
    if redir: return redir
    k = d.get(LicenseKey, key_id)
    if k:
        k.banned = not k.banned
        d.commit()
        audit(d, "key_ban_toggle", request, f"id={key_id} banned={k.banned}")
    return RedirectResponse("/admin?msg=Key+updated" if k else "/admin?err=Key+not+found", status_code=302)

@app.post("/admin/delete/{key_id}")
def admin_delete(key_id: int, request: Request, d: Session = Depends(db)):
    redir = admin_required(request)
    if redir: return redir
    k = d.get(LicenseKey, key_id)
    if k:
        keyv = k.key[:48]
        d.delete(k); d.commit()
        audit(d, "key_delete", request, f"id={key_id} key={keyv}")
    return RedirectResponse("/admin?msg=Key+deleted" if k else "/admin?err=Key+not+found", status_code=302)

@app.post("/admin/extend/{key_id}")
def admin_extend(key_id: int, request: Request, days: int = Form(30), d: Session = Depends(db)):
    redir = admin_required(request)
    if redir: return redir
    k = d.get(LicenseKey, key_id)
    if k:
        days = max(1, min(36500, int(days)))
        base = _aware_utc(k.expires_at)
        if not base or base < now(): base = now()
        k.expires_at = base + timedelta(days=days)
        k.banned = False
        d.commit()
        audit(d, "key_extend", request, f"id={key_id} days={days}")
    return RedirectResponse("/admin?msg=Key+extended" if k else "/admin?err=Key+not+found", status_code=302)

@app.post("/admin/set-config")
def admin_set_config(request: Request, app_name: str = Form(...), owner_id: str = Form(...), app_version: str = Form("1.0"), d: Session = Depends(db)):
    redir = admin_required(request)
    if redir: return redir
    c = ensure_config(d)
    c.app_name = (app_name or "").strip()[:64] or c.app_name
    c.owner_id = (owner_id or "").strip()[:128] or c.owner_id
    c.app_version = (app_version or "").strip()[:32] or c.app_version
    d.commit()
    audit(d, "config_update", request, "app config updated")
    return RedirectResponse("/admin?msg=Config+saved", status_code=302)

@app.get("/admin/export")
def admin_export(request: Request, d: Session = Depends(db)):
    redir = admin_required(request)
    if redir: return redir
    keys = d.query(LicenseKey).order_by(LicenseKey.id.desc()).all()
    out = []
    for k in keys:
        out.append({"key":k.key,"note":k.note,"days":k.duration_days,"hwid":k.hwid,"banned":k.banned,"activated_at":str(k.activated_at) if k.activated_at else None,"expires_at":str(k.expires_at) if k.expires_at else None})
    audit(d, "export", request, f"keys={len(out)}")
    return JSONResponse({"owner_id": ensure_config(d).owner_id, "app_name": ensure_config(d).app_name, "keys": out})
