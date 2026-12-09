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

## Data persistence (Neon Postgres — recommended)
- Free Render web service ka filesystem ephemeral hai (redeploy/restart pe local `data.db` ja sakti hai).
- Is repo me `DATABASE_URL` support hai. Render dashboard → Environment → `DATABASE_URL` me Neon ka **pooled** connection string paste karo:
  `postgresql://USER:PASSWORD@ep-xxxx-pooler.us-west-2.aws.neon.tech/DB?sslmode=require`
- Neon free tier: ~0.5 GB, 30-day expiry nahi, data restart/redeploy pe safe.
- Render free Postgres bhi chalega, lekin free DB 30 din me expire hoti hai — long-term ke liye Neon better.
- Local dev me `.env.local` ya `.env` se `DATABASE_URL` auto load hota hai (gitignored).
- Health check: `GET /health` ab `{"ok":true,"db":"ok","db_kind":"postgresql"}` return karta hai.

## Admin panel
- Mobile responsive dashboard (keys mobile pe card layout me).
- **Custom key** option: dashboard ke "Create keys" form me apni key daal sakte ho; duplicate key reject hoti hai.
- Random keys: quantity + prefix + days.
- Server restart ke baad data safe rehta hai (Neon/Postgres).
