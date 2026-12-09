# Zorvex KeyAuth Server (Render)

## Kya hai
- APK ke liye **KeyAuth 1.3 compatible** license server (`/api/1.3/?type=init...` + `type=license...`)
- **Admin panel**: key generate, ban/unban, HWID reset, extend, export
- **HWID lock** + expiry (`timeleft` seconds) — APK ka `KeyAuthLoginManager` isko hi expect karta hai
- Render pe free web service pe deploy ho jayega (SQLite default; Render disk na ho to redeploy pe data reset ho sakta hai — neeche note).

## Render pe host (fast)
1. Is `server/` folder ko GitHub repo me push karo.
2. Render dashboard → **New +** → **Blueprint** (ya Web Service).
   - Build: `pip install -r requirements.txt`
   - Start: `uvicorn app:app --host 0.0.0.0 --port $PORT`
3. Env vars set karo:
   - `ADMIN_USER` = apna admin username
   - `ADMIN_PASS` = strong password
   - `APP_NAME` = `Zorvex Panel` (ya jo APK me rakhoge, EXACT same)
   - `OWNER_ID` = koi secret id (EXACT same APK me)
   - `APP_VERSION` = `1.0`
   - `SECRET_KEY` = random long string

## Deploy ke baad
- `https://YOUR-APP.onrender.com/admin` open karo, login karo.
- Dashboard me **API BASE / OWNER ID / APP NAME / VERSION** copy karo.
- Key generate karo.

## APK me kya dalna hai (important)
APK ke `KeyAuthLoginManager` me ye 4 cheezein match honi chahiye:
- `API_URL` = `https://YOUR-APP.onrender.com/api/1.3/`  (trailing slash + 1.3/)
- `OWNER_ID` = dashboard wala
- `APP_NAME` = dashboard wala
- `VERSION` = `1.0`

Build command (repo root `~/ashu_og_208`):
```bash
python3 rebrand_build.py \
  --owner-id "OWNER_ID_YAHAN" \
  --app-name "APP_NAME_YAHAN" \
  --app-version "1.0" \
  --api-url "https://YOUR-APP.onrender.com/api/1.3/" \
  --update-api "https://api.github.com/repos/USER/REPO/contents/update.json" \
  --update-json "https://raw.githubusercontent.com/USER/REPO/main/update.json" \
  --telegram "https://t.me/YourChannel" \
  --out "$HOME/AshuBhai_OG_2.0.8_Zorvex_FINAL.apk"
```

## Data persistence note
- Free Render web service ka filesystem ephemeral hai (redeploy/restart pe local file ja sakti hai).
- Stable keys ke liye: Render Postgres (free 30-day limit) ka `DATABASE_URL` env set karo, ya paid disk/DB use karo. Code `DATABASE_URL` ko auto use karta hai.
