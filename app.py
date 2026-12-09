import os, secrets, string, time, re
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import FastAPI, Request, Form, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from sqlalchemy import create_engine, text, Column, Integer, String, Boolean, DateTime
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

APP_NAME = os.getenv("APP_NAME", "Zorvex Panel")
OWNER_ID = os.getenv("OWNER_ID") or secrets.token_hex(8)
APP_VERSION = os.getenv("APP_VERSION", "1.0")
ADMIN_USER = os.getenv("ADMIN_USER", "zorvex")
ADMIN_PASS = os.getenv("ADMIN_PASS", "zorvex123")
SECRET_KEY = os.getenv("SECRET_KEY") or secrets.token_hex(32)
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

class LicenseKey(Base):
    __tablename__ = "keys"
    id = Column(Integer, primary_key=True)
    key = Column(String, unique=True, index=True)
    note = Column(String, default="")
    duration_days = Column(Integer, default=30)  # 0 = lifetime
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

Base.metadata.create_all(engine)

def _migrate():
    with engine.begin() as conn:
        cols = set()
        if engine.dialect.name == "sqlite":
            rows = conn.execute(text("PRAGMA table_info(keys)")).fetchall()
            cols = {r[1] for r in rows}
        else:
            rows = conn.execute(text("SELECT column_name FROM information_schema.columns WHERE table_name='keys'")).fetchall()
            cols = {r[0] for r in rows}
        if "note" not in cols:
            conn.execute(text("ALTER TABLE keys ADD COLUMN note VARCHAR DEFAULT ''"))

_migrate()

app = FastAPI(title=APP_NAME)
app.add_middleware(SessionMiddleware, secret_key=SECRET_KEY)
templates = Jinja2Templates(directory="templates")

def db():
    d = SessionLocal()
    try:
        yield d
    finally:
        d.close()

def now():
    return datetime.now(timezone.utc)

def ensure_config(d: Session):
    c = d.get(AppConfig, 1)
    if not c:
        c = AppConfig(id=1, owner_id=OWNER_ID, app_name=APP_NAME, app_version=APP_VERSION)
        d.add(c); d.commit(); d.refresh(c)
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
    if k.duration_days == 0:
        return 315360000  # 10 years
    exp = k.expires_at
    if not exp:
        return k.duration_days * 86400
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
    return templates.TemplateResponse("home.html", {"request": request, "app_name": c.app_name, "owner_id": c.owner_id, "total": total, "active": active})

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

def _update_payload():
    return {
        "versionCode": UPDATE_VERSION_CODE,
        "versionName": UPDATE_VERSION_NAME,
        "url": UPDATE_APK_URL,
        "message": UPDATE_MESSAGE,
        "force": False,
        "inAppDownload": True,
    }

@app.get("/update.json")
def update_manifest():
    return JSONResponse(_update_payload())

@app.get("/update-api.json")
def update_api_manifest():
    return JSONResponse(_update_payload())

@app.get("/downloads/latest.apk")
def download_latest():
    return RedirectResponse(UPDATE_APK_URL, status_code=302)

# -------- KeyAuth-compatible API --------
@app.get("/api/1.3/")
def keyauth_api(request: Request, d: Session = Depends(db)):
    c = ensure_config(d)
    t = (request.query_params.get("type") or "").lower()
    name = request.query_params.get("name", "")
    ownerid = request.query_params.get("ownerid", "")
    ver = request.query_params.get("ver", "")

    # basic app check (lenient: allow if ownerid matches configured OR env default not changed? no, strict)
    if ownerid != c.owner_id:
        return JSONResponse({"success": False, "message": "Invalid owner id"})
    if name != c.app_name:
        return JSONResponse({"success": False, "message": "Invalid app name"})
    # version check: allow configured version or "1.0"
    if ver and c.app_version and ver != c.app_version:
        # don't hard fail, many mods use 1.0
        pass

    if t == "init":
        sid = secrets.token_hex(16)
        d.add(SessionRow(sessionid=sid)); d.commit()
        return JSONResponse({"success": True, "sessionid": sid, "appinfo": {"name": c.app_name, "version": c.app_version, "numUsers": str(d.query(LicenseKey).count()), "numKeys": str(d.query(LicenseKey).count())}})

    if t == "license":
        key = (request.query_params.get("key") or "").strip()
        hwid = (request.query_params.get("hwid") or "").strip()
        sessionid = (request.query_params.get("sessionid") or "").strip()
        if not sessionid or not d.query(SessionRow).filter_by(sessionid=sessionid).first():
            return JSONResponse({"success": False, "message": "Invalid session"})
        k = d.query(LicenseKey).filter_by(key=key).first()
        if not k:
            return JSONResponse({"success": False, "message": "Key not found"})
        if k.banned:
            return JSONResponse({"success": False, "message": "Key is banned"})
        exp = k.expires_at
        if exp and exp.tzinfo is None: exp = exp.replace(tzinfo=timezone.utc)
        if exp and now() > exp:
            return JSONResponse({"success": False, "message": "Key expired"})
        # HWID lock
        if k.hwid and hwid and k.hwid != hwid:
            return JSONResponse({"success": False, "message": "HWID mismatch. Ask admin for reset."})
        # activate first use
        if not k.activated_at:
            k.activated_at = now()
            if k.duration_days == 0:
                k.expires_at = None
            else:
                k.expires_at = now() + timedelta(days=k.duration_days)
        if hwid and not k.hwid:
            k.hwid = hwid
        k.uses = (k.uses or 0) + 1
        d.commit()
        left = timeleft_seconds(k)
        return JSONResponse({
            "success": True,
            "message": "Logged in",
            "info": {
                "username": "user",
                "subscriptions": [{"subscription": "default", "expiry": str(int((k.expires_at.timestamp()))) if k.expires_at else "never", "timeleft": left}],
                "ip": request.client.host if request.client else "",
                "hwid": k.hwid or hwid,
                "createdate": str(int(k.created_at.timestamp())) if k.created_at else "",
                "lastlogin": str(int(now().timestamp())),
            }
        })

    return JSONResponse({"success": False, "message": f"Invalid type: {t}"})

# -------- Admin --------
@app.get("/admin/login", response_class=HTMLResponse)
def admin_login_page(request: Request):
    return templates.TemplateResponse("login.html", {"request": request, "error": None, "app_name": APP_NAME})

@app.post("/admin/login")
def admin_login(request: Request, username: str = Form(...), password: str = Form(...)):
    if username == ADMIN_USER and password == ADMIN_PASS:
        request.session["admin"] = True
        return RedirectResponse("/admin", status_code=302)
    return templates.TemplateResponse("login.html", {"request": request, "error": "Wrong username/password", "app_name": APP_NAME})

@app.get("/admin/logout")
def admin_logout(request: Request):
    request.session.clear()
    return RedirectResponse("/admin/login", status_code=302)

@app.get("/admin", response_class=HTMLResponse)
def admin_dash(request: Request, d: Session = Depends(db)):
    if not request.session.get("admin"): return RedirectResponse("/admin/login", status_code=302)
    c = ensure_config(d)
    keys = d.query(LicenseKey).order_by(LicenseKey.id.desc()).limit(300).all()
    rows = []
    for k in keys:
        exp = k.expires_at
        if exp and exp.tzinfo is None: exp = exp.replace(tzinfo=timezone.utc)
        status = "banned" if k.banned else ("expired" if exp and now()>exp else ("active" if k.activated_at else "unused"))
        left = timeleft_seconds(k) if status in ("active","unused") else 0
        rows.append({"id":k.id,"key":k.key,"note":k.note,"days":k.duration_days,"status":status,"hwid":k.hwid or "","uses":k.uses or 0,"created":k.created_at.strftime('%Y-%m-%d %H:%M') if k.created_at else "", "expires": exp.strftime('%Y-%m-%d %H:%M') if exp else ("lifetime" if k.duration_days==0 else "on first use"), "left": left//86400})
    root = str(request.base_url).rstrip("/")
    ctx = {
        "request": request,
        "app_name": c.app_name,
        "owner_id": c.owner_id,
        "app_version": c.app_version,
        "keys": rows,
        "admin_user": ADMIN_USER,
        "total": len(rows),
        "api_base": root + "/api/1.3/",
        "root_url": root,
        "msg": request.query_params.get("msg", ""),
        "err": request.query_params.get("err", ""),
        "highlight": request.query_params.get("highlight", ""),
        "db_kind": "postgresql" if DB_URL.startswith("postgresql") else "sqlite",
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
    if not request.session.get("admin"): return RedirectResponse("/admin/login", status_code=302)
    if (custom_key or "").strip() and days_custom_view is not None:
        days = days_custom_view
    days = max(0, min(36500, int(days)))
    note = (note or "").strip()[:240]
    try:
        wanted = normalize_custom_key(custom_key)
    except ValueError as exc:
        return RedirectResponse("/admin?err=" + str(exc).replace(" ", "+"), status_code=302)

    if wanted:
        if d.query(LicenseKey).filter_by(key=wanted).first():
            return RedirectResponse("/admin?err=That+custom+key+already+exists", status_code=302)
        k = LicenseKey(key=wanted, duration_days=days, note=note)
        d.add(k); d.commit(); d.refresh(k)
        return RedirectResponse(f"/admin?msg=Custom+key+created&highlight={k.id}", status_code=302)

    amount = max(1, min(100, int(amount)))
    prefix = ''.join(ch for ch in prefix.upper() if ch.isalnum())[:8] or "ZRVX"
    created = 0
    for _ in range(amount):
        for _try in range(10):
            key = gen_key(prefix, days)
            if not d.query(LicenseKey).filter_by(key=key).first():
                d.add(LicenseKey(key=key, duration_days=days, note=note))
                created += 1
                break
    d.commit()
    return RedirectResponse(f"/admin?msg={created}+keys+created", status_code=302)

@app.post("/admin/reset-hwid/{key_id}")
def admin_reset_hwid(key_id: int, request: Request, d: Session = Depends(db)):
    if not request.session.get("admin"): return RedirectResponse("/admin/login", status_code=302)
    k = d.get(LicenseKey, key_id)
    if k:
        k.hwid = ""
        d.commit()
    return RedirectResponse("/admin", status_code=302)

@app.post("/admin/ban/{key_id}")
def admin_ban(key_id: int, request: Request, d: Session = Depends(db)):
    if not request.session.get("admin"): return RedirectResponse("/admin/login", status_code=302)
    k = d.get(LicenseKey, key_id)
    if k:
        k.banned = not k.banned
        d.commit()
    return RedirectResponse("/admin", status_code=302)

@app.post("/admin/delete/{key_id}")
def admin_delete(key_id: int, request: Request, d: Session = Depends(db)):
    if not request.session.get("admin"): return RedirectResponse("/admin/login", status_code=302)
    k = d.get(LicenseKey, key_id)
    if k:
        d.delete(k); d.commit()
    return RedirectResponse("/admin", status_code=302)

@app.post("/admin/extend/{key_id}")
def admin_extend(key_id: int, request: Request, days: int = Form(30), d: Session = Depends(db)):
    if not request.session.get("admin"): return RedirectResponse("/admin/login", status_code=302)
    k = d.get(LicenseKey, key_id)
    if k:
        base = k.expires_at
        if base and base.tzinfo is None: base = base.replace(tzinfo=timezone.utc)
        if not base or base < now(): base = now()
        k.expires_at = base + timedelta(days=max(1,int(days)))
        k.banned = False
        d.commit()
    return RedirectResponse("/admin", status_code=302)

@app.post("/admin/set-config")
def admin_set_config(request: Request, app_name: str = Form(...), owner_id: str = Form(...), app_version: str = Form("1.0"), d: Session = Depends(db)):
    if not request.session.get("admin"): return RedirectResponse("/admin/login", status_code=302)
    c = ensure_config(d)
    c.app_name = app_name.strip() or c.app_name
    c.owner_id = owner_id.strip() or c.owner_id
    c.app_version = app_version.strip() or c.app_version
    d.commit()
    return RedirectResponse("/admin", status_code=302)

@app.get("/admin/export")
def admin_export(request: Request, d: Session = Depends(db)):
    if not request.session.get("admin"): return RedirectResponse("/admin/login", status_code=302)
    keys = d.query(LicenseKey).all()
    out = []
    for k in keys:
        out.append({"key":k.key,"note":k.note,"days":k.duration_days,"hwid":k.hwid,"banned":k.banned,"activated_at":str(k.activated_at) if k.activated_at else None,"expires_at":str(k.expires_at) if k.expires_at else None})
    return JSONResponse({"owner_id": ensure_config(d).owner_id, "app_name": ensure_config(d).app_name, "keys": out})
