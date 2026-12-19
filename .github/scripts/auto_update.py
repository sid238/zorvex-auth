#!/usr/bin/env python3
"""
Lucifer build pipeline — AshuBhai OG (new base) -> Lucifer APK.

Input: base/base.apk (+ base/meta.json) committed in repo, or --source-apk.
Flow:
  decode -> manifest/package/icon rebrand (com.carlos.fakelag -> com.lucifer)
  -> strings rebrand -> smali patches (BuildConfig / RemoteLicenseClient /
     brand text / hardcoded package strings) -> inject LuciferGate hook
  -> build -> inject lucifer_gate.dex as classes4.dex -> zipalign -> sign
  -> verify -> gh release -> update releases/update.json -> server update-config.

Env (sab optional, defaults CI ya Termux):
  BASE_APK META_JSON APKTOOL_JAR APKSIGNER ZIPALIGN AAPT
  KS_PATH KS_PASS KS_ALIAS  (KS_PATH = path keystore; CI me KEYSTORE_BASE64 se banti hai)
  BRAND_DIR GATE_DEX WORK_DIR RELEASES_DIR
  GH_REPO SERVER_URL ADMIN_USER ADMIN_PASS
  NEW_PKG OUR_API OWNER_ID TELEGRAM FLOOR_VC
"""
import argparse, json, os, re, shutil, subprocess, sys, time, urllib.request, urllib.parse, urllib.error, http.cookiejar, zipfile
from pathlib import Path

HOME = Path('/data/data/com.termux/files/home')
REPO_ROOT = Path(__file__).resolve().parents[2]
E = os.environ.get

APKTOOL = Path(E('APKTOOL_JAR', str(HOME / '.local/share/apktool/apktool.jar')))
APKSIGNER = E('APKSIGNER', str(HOME / 'android-sdk/build-tools/36.0.0/apksigner'))
ZIPALIGN = E('ZIPALIGN', str(HOME / 'android-sdk/build-tools/36.0.0/zipalign'))
AAPT = E('AAPT', str(HOME / 'android-sdk/build-tools/36.0.0/aapt'))
KS = Path(E('KS_PATH', str(HOME / 'lucifer.keystore')))
KS_PASS = E('KS_PASS', '')
KEY_ALIAS = E('KS_ALIAS', 'Lucifer')

BASE_APK = Path(E('BASE_APK', str(REPO_ROOT / 'base' / 'base.apk')))
META_JSON = Path(E('META_JSON', str(REPO_ROOT / 'base' / 'meta.json')))
BRAND = Path(E('BRAND_DIR', str(REPO_ROOT / '.github' / 'scripts' / 'brand')))
GATE_DEX = Path(E('GATE_DEX', str(BRAND / 'lucifer_gate.dex')))
WORK = Path(E('WORK_DIR', str(REPO_ROOT / '_work')))
RELEASES = Path(E('RELEASES_DIR', str(REPO_ROOT / 'releases')))
UPDATE_JSON = REPO_ROOT / 'releases' / 'update.json'

NEW_PKG = E('NEW_PKG', 'com.lucifer')
OUR_API = E('OUR_API', 'https://zorvex-auth-latest.onrender.com/api/1.3/')
OWNER_ID = E('OWNER_ID', 'ZRVX-6A2B216E63B06B66')
TELEGRAM = E('TELEGRAM', 'https://t.me/lucifer_pnl')
GH_REPO = E('GH_REPO', 'sid238/zorvex-auth')
SERVER_URL = E('SERVER_URL', 'https://zorvex-auth-latest.onrender.com').rstrip('/')
ADMIN_USER = E('ADMIN_USER', '')
ADMIN_PASS = E('ADMIN_PASS', '')
FLOOR_VC = int(E('FLOOR_VC', '2304') or 2304)

APP_NAME = 'Lucifer Panel'
GATE_CLASS = 'Lcom/mxtias/lorexxits/LuciferGate;'
HOOK_LINE = '    invoke-static {p0}, Lcom/mxtias/lorexxits/LuciferGate;->check(Landroid/app/Activity;)V\n'

# smali-only text replacements (order: longer/more specific pehle)
SMALI_PAIRS = [
    ('"android.resource://com.mxtias.lorexxits/"', '"android.resource://' + NEW_PKG + '/"'),
    ('"com.mxtias.lorexxits"', '"' + NEW_PKG + '"'),
    ('"com.carlos.fakelag"', '"' + NEW_PKG + '"'),
    ('https://keyauth.win/api/1.3/', OUR_API),
    ('"vip panel"', '"' + APP_NAME + '"'),
    ('"8Z9qRQ2zph"', f'"{OWNER_ID}"'),
    ('"https://ashutech.store"', f'"{TELEGRAM}"'),
    ('"ashubhai_og_auth"', '"lucifer_auth"'),
    ('"ashubhai_vpn"', '"lucifer_vpn"'),
    ('"ashubhai_bg.jpg"', '"lucifer_bg.jpg"'),
]
BRAND_PAIRS = [
    ('ASHUBHAI OG  //  VIP ACCESS', 'LUCIFER  //  VIP ACCESS'),
    ('ASHUBHAI OG  \u2022  VIP EDITION', 'LUCIFER  \u2022  VIP EDITION'),
    ('ASHUBHAI-XXXX-XXXX', 'LUCIFER-XXXX-XXXX'),
    ('ASHUBHAI OG VIP', 'LUCIFER VIP'),
    ('AshuBhai OG VIP', 'LUCIFER VIP'),
    ('ASHUBHAI OG', 'LUCIFER'),
    ('AshuBhai OG', 'Lucifer'),
    ('AshuBhai_OG', 'Lucifer'),
    ('ASHUBHAI', 'LUCIFER'),
    ('AshuBhai', 'Lucifer'),
]
FORBIDDEN = [b'keyauth.win', b'8Z9qRQ2zph', b'vip panel', b'AshuBhai', b'ASHUBHAI',
             b'com.carlos.fakelag', b'com.mxtias.lorexxits/api']
# poore APK (arsc/assets/smali strings) me lowercase scan — koi Ashu trace na bache
FORBIDDEN_ANY = [b'ashubhai', b'ashuappcontroller', b'ashuapplication', b'ashukeyauththread',
                 b'ashudragsound', b'keyauth.win', b'8z9qrq2zph', b'com.carlos.fakelag']

# internal class/thread names rename (visible in crash logs/threads) -> Lucifer
CLASS_RENAMES = [
    ('AshuAppController', 'LvAppController'),
    ('AshuApplication', 'LvApplication'),
    ('AshuKeyAuthThread', 'LvKeyAuthThread'),
    ('AshuDragSound', 'LvDragSound'),
]

# AshuBhai crystal-blue theme -> Lucifer crimson/gold warm-dark theme
PALETTE = {
    '00e5ff': 'ff2b4a', '38bdf8': 'f5a524', '7dd3fc': 'ffc27a', 'bae6fd': 'ffd9c7',
    '0e7490': '8a1f33', '6366f1': 'e07a1f', '75a7ff': 'ffc15e', 'fb7185': 'ff7a4a',
    '040711': '0a0608', '03050c': '070405', '091024': '170b10', '0b1224': '1b1016',
    '1e293b': '2b1820', '0e1730': '200f15', '16213e': '2b141c', '94a3b8': 'b5a8a0',
    'f8fafc': 'fff8f2', 'cbd5e1': 'e5d5ca', '9fa5ae': 'b5a8a0', 'f2f3f5': 'f7efe9',
    'd5d8dd': 'e0d0c6', '0b1328': '160b12', 'c5a8ff': 'ff2b4a', '7550a8': '8a1f33',
    'f6faff': 'fff6f0', '0b1220': '1a0e13',
}
# CrystalVisuals clinit rgb() triples (RED, RED_LIGHT, RED_SOFT, RED_DARK, BLUE, BLUE_PALE, SKY_PALE, TOP_PALE)
CV_COLORS = {
    'RED': 'ff2b4a', 'RED_LIGHT': 'f5a524', 'RED_SOFT': 'ffd9c7', 'RED_DARK': '8a1f33',
    'BLUE': 'e07a1f', 'BLUE_PALE': 'b5a8a0', 'SKY_PALE': '0a0608', 'TOP_PALE': '170b10',
}
LOCALE_DIR_RX = re.compile(r'^values-(?:[a-z]{2,3}(?:-r[A-Z]{2})?|b\+[a-z]{2,3}(?:\+[A-Za-z]{4})?)$')

SPLASH_LAYOUT = '''<?xml version="1.0" encoding="utf-8"?>
<FrameLayout android:id="@id/splashRoot" android:background="@drawable/splash_bg_glow" android:layout_width="fill_parent" android:layout_height="fill_parent"
  xmlns:android="http://schemas.android.com/apk/res/android">
    <ImageView android:layout_gravity="center" android:background="@drawable/crystal_logo_frame" android:padding="14.0dp" android:layout_width="132.0dp" android:layout_height="132.0dp" android:src="@drawable/crystal_splash_logo" android:scaleType="fitCenter" android:contentDescription="@string/app_name" android:translationY="-78.0dp" android:outlineProvider="background" android:clipToOutline="true" />
    <TextView android:textSize="34.0sp" android:textStyle="bold" android:textColor="#33ff2b4a" android:gravity="center" android:layout_gravity="center" android:id="@id/splashTitleGlow" android:layout_width="wrap_content" android:layout_height="wrap_content" android:layout_marginTop="116.0dp" android:text="@string/splash_title" android:includeFontPadding="false" android:shadowColor="#88ff2b4a" android:shadowDx="0.0" android:shadowDy="0.0" android:shadowRadius="34.0" android:alpha="0.0" android:translationY="4.0dp" android:scaleX="0.94" android:scaleY="0.94" android:importantForAccessibility="no" android:fontFamily="sans-serif-medium" android:letterSpacing="0.14" />
    <TextView android:textSize="34.0sp" android:textStyle="bold" android:textColor="#fffff5f0" android:gravity="center" android:layout_gravity="center" android:id="@id/splashTitle" android:layout_width="wrap_content" android:layout_height="wrap_content" android:layout_marginTop="116.0dp" android:text="@string/splash_title" android:includeFontPadding="false" android:shadowColor="#66f5a524" android:shadowDx="0.0" android:shadowDy="0.0" android:shadowRadius="22.0" android:alpha="0.0" android:translationY="4.0dp" android:scaleX="0.94" android:scaleY="0.94" android:fontFamily="sans-serif-medium" android:letterSpacing="0.14" />
    <TextView android:textSize="11.0sp" android:textStyle="bold" android:textColor="#fff5a524" android:layout_gravity="center|bottom" android:id="@id/splashVersion" android:layout_width="wrap_content" android:layout_height="wrap_content" android:layout_marginBottom="44.0dp" android:text="@string/splash_version" android:includeFontPadding="false" android:alpha="0.0" android:translationY="6.0dp" android:fontFamily="sans-serif-medium" android:letterSpacing="0.22" />
</FrameLayout>
'''

SPLASH_BG = '''<?xml version="1.0" encoding="utf-8"?>
<layer-list
  xmlns:android="http://schemas.android.com/apk/res/android">
    <item>
        <shape android:shape="rectangle">
            <gradient android:startColor="#ff0a0608" android:endColor="#ff170b10" android:angle="270.0" />
        </shape>
    </item>
    <item>
        <shape android:shape="rectangle">
            <gradient android:startColor="#55ff2b4a" android:endColor="#00ff2b4a" android:angle="0.0" android:type="radial" android:centerX="0.18" android:centerY="0.15" android:gradientRadius="360.0dp" />
        </shape>
    </item>
    <item>
        <shape android:shape="rectangle">
            <gradient android:startColor="#33f5a524" android:endColor="#00f5a524" android:angle="0.0" android:type="radial" android:centerX="0.88" android:centerY="0.86" android:gradientRadius="330.0dp" />
        </shape>
    </item>
</layer-list>
'''

LOGO_FRAME = '''<?xml version="1.0" encoding="utf-8"?>
<shape android:shape="rectangle"
  xmlns:android="http://schemas.android.com/apk/res/android">
    <solid android:color="#cc160b12" />
    <corners android:radius="36.0dp" />
    <stroke android:width="2.0dp" android:color="#99f5a524" />
</shape>
'''


def _resolve_tool(pref, name):
    """Termux pe android-sdk ke zipalign/aapt x86 binaries run nahi karte -> PATH wala native use karo."""
    p = Path(pref)
    if p.exists():
        try:
            subprocess.run([str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return str(p)
        except OSError:
            pass
    w = shutil.which(name)
    return w or str(p)


APKSIGNER = _resolve_tool(APKSIGNER, 'apksigner')
ZIPALIGN = _resolve_tool(ZIPALIGN, 'zipalign')
AAPT = _resolve_tool(AAPT, 'aapt')


def log(*a):
    print('[auto]', *a, flush=True)


def sh(*a, check=True):
    p = subprocess.run([str(x) for x in a], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if check and p.returncode != 0:
        log('CMD FAILED:', ' '.join(map(str, a)))
        print(p.stdout[-3000:])
        sys.exit(p.returncode)
    return p


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={'User-Agent': 'lucifer-updater', 'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def live_version_code():
    try:
        return int(json.loads(http_get(f'{SERVER_URL}/update.json').decode()).get('versionCode', 0))
    except Exception as e:
        log('live version read fail', e)
        return 0


def smali_files(work):
    for sd in work.glob('smali*'):
        if sd.is_dir():
            yield from sd.rglob('*.smali')


def replace_smali(work, pairs):
    changed = 0
    for p in smali_files(work):
        try:
            s = p.read_text(errors='ignore')
        except Exception:
            continue
        o = s
        for a, b in pairs:
            if a in s:
                s = s.replace(a, b)
        if s != o:
            p.write_text(s)
            changed += 1
    return changed


def patch_manifest(work):
    m = work / 'AndroidManifest.xml'
    s = m.read_text()
    mo = re.search(r'package="([^"]+)"', s)
    old_pkg = mo.group(1) if mo else 'com.carlos.fakelag'
    s = re.sub(r'package="[^"]+"', f'package="{NEW_PKG}"', s, count=1)
    if old_pkg != NEW_PKG:
        s = s.replace(old_pkg, NEW_PKG)
    def fix_app(mt):
        tag = mt.group(0)
        tag = re.sub(r'android:icon="[^"]*"', 'android:icon="@drawable/lv_team"', tag, count=1)
        if 'android:roundIcon="' in tag:
            tag = re.sub(r'android:roundIcon="[^"]*"', 'android:roundIcon="@drawable/lv_team"', tag, count=1)
        return tag
    s = re.sub(r'<application\b[^>]*>', fix_app, s, count=1, flags=re.S)
    m.write_text(s)
    return old_pkg


def patch_strings(work, vname):
    for sp in (work / 'res' / 'values').glob('strings.xml'):
        t = sp.read_text()
        t = re.sub(r'(<string name="app_name">)[^<]*(</string>)', r'\1Lucifer\2', t)
        t = re.sub(r'(<string name="splash_title">)[^<]*(</string>)', r'\1LUCIFER\2', t)
        t = re.sub(r'(<string name="splash_version">)[^<]*(</string>)',
                   lambda m: m.group(1) + 'VIP EDITION \u2022 V' + vname + m.group(2), t)
        sp.write_text(t)


def patch_buildconfig(work, vc, vname):
    hits = 0
    for p in work.rglob('BuildConfig.smali'):
        s = p.read_text(errors='ignore')
        s = re.sub(r'(APPLICATION_ID:Ljava/lang/String;\s*=\s*")[^"]*(")', rf'\g<1>{NEW_PKG}\g<2>', s)
        s = re.sub(r'(KEY_SYSTEM_BASE_URL:Ljava/lang/String;\s*=\s*")[^"]*(")', rf'\g<1>{OUR_API}\g<2>', s)
        s = re.sub(r'(VERSION_CODE:I\s*=\s*)[^\n]+', rf'\g<1>0x{vc:x}', s)
        s = re.sub(r'(VERSION_NAME:Ljava/lang/String;\s*=\s*")[^"]*(")', rf'\g<1>{vname}\g<2>', s)
        p.write_text(s)
        hits += 1
    return hits


def set_version(work, vc, vname):
    y = work / 'apktool.yml'
    s = y.read_text()
    s = re.sub(r'versionCode:\s*\d+', f'versionCode: {vc}', s, count=1)
    s = re.sub(r'versionName:\s*.*', f'versionName: {vname}', s, count=1)
    y.write_text(s)


def inject_hook(work):
    hits = 0
    for p in work.rglob('LoginActivity.smali'):
        s = p.read_text(errors='ignore')
        if GATE_CLASS in s:
            hits += 1
            continue
        lines = s.splitlines(keepends=True)
        out = []
        done = False
        in_oncreate = False
        for ln in lines:
            out.append(ln)
            if ln.startswith('.method') and 'onCreate(' in ln and 'Bundle' in ln:
                in_oncreate = True
            elif in_oncreate and not done and 'invoke-super' in ln and 'onCreate' in ln:
                out.append(HOOK_LINE)
                done = True
            elif in_oncreate and ln.startswith('.end method'):
                in_oncreate = False
        if done:
            p.write_text(''.join(out))
            hits += 1
        else:
            log('WARN onCreate hook point not found in', p)
    return hits


def fix_bare_refs(work):
    """apktool decode kabhi kabhi attr/res refs ko bare naam me likh deta hai (colorAccent,
    colorControlNormal) — aapt2 unhe literal maan ke link fail karta hai. Prefix wapas lagao."""
    types = {}
    pub = work / 'res' / 'values' / 'public.xml'
    if pub.exists():
        for m in re.finditer(r'<public type="([^"]+)" name="([^"]+)"', pub.read_text(errors='ignore')):
            types.setdefault(m.group(2), set()).add(m.group(1))
    ATTR_RX = re.compile(r'(android:(?:color|tint|fillColor|strokeColor|textColor))="([A-Za-z_][A-Za-z0-9_.]*)"')
    SRC_RX = re.compile(r'(android:(?:src|drawable|background|foreground))="([A-Za-z_][A-Za-z0-9_.]*)"')
    fixed = 0
    for p in (work / 'res').rglob('*.xml'):
        try:
            s = p.read_text()
        except Exception:
            continue
        o = s
        def r_color(m):
            attr, name = m.group(1), m.group(2)
            ts = types.get(name)
            if ts and 'color' in ts:
                return f'{attr}="@color/{name}"'
            return f'{attr}="?android:attr/{name}"'
        s = ATTR_RX.sub(r_color, s)
        def r_src(m):
            attr, name = m.group(1), m.group(2)
            ts = types.get(name)
            if ts:
                t = 'drawable' if 'drawable' in ts else sorted(ts)[0]
                return f'{attr}="@{t}/{name}"'
            return m.group(0)
        s = SRC_RX.sub(r_src, s)
        if s != o:
            p.write_text(s)
            fixed += 1
    log('bare ref fixes in', fixed, 'file(s)')


def install_brand(work):
    for dn in ('lv_team.png', 'floating_icon.png'):
        src = BRAND / dn
        if not src.exists():
            log('WARN brand missing', src)
            continue
        for ddir in work.glob('res/drawable*'):
            if ddir.is_dir() and dn == 'lv_team.png':
                shutil.copyfile(src, ddir / dn)
    # splash/auth/wallpaper art -> Lucifer
    for srcn, dest in (('splash_logo.png', 'res/drawable/crystal_splash_logo.png'),
                       ('login_logo.jpg', 'res/drawable/brand_dragon.jpg'),
                       ('wallpaper.jpg', 'assets/lucifer_bg.jpg')):
        sp = BRAND / srcn
        if sp.exists():
            dp = work / dest
            dp.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(sp, dp)
        else:
            log('WARN brand art missing', sp)
    old_bg = work / 'assets' / 'ashubhai_bg.jpg'
    if old_bg.exists():
        old_bg.unlink()


def strip_locales(work):
    """Only English: saari values-<lang> locale dirs hatao (values-en included)."""
    n = 0
    for d in (work / 'res').iterdir():
        if d.is_dir() and LOCALE_DIR_RX.match(d.name):
            shutil.rmtree(d)
            n += 1
    log('locale dirs removed', n)


def rename_internals(work):
    n = 0
    for p in smali_files(work):
        s = p.read_text(errors='ignore')
        o = s
        for a, b in CLASS_RENAMES:
            if a in s:
                s = s.replace(a, b)
        if s != o:
            p.write_text(s)
            n += 1
    m = work / 'AndroidManifest.xml'
    s = m.read_text()
    for a, b in CLASS_RENAMES:
        s = s.replace(a, b)
    m.write_text(s)
    log('internal renames in', n, 'file(s)')


def strip_vibrate(work):
    """VIBRATE permission + saare vibrate call sites hatao (app open pe vibration off)."""
    m = work / 'AndroidManifest.xml'
    s = m.read_text()
    s = re.sub(r'\s*<uses-permission android:name="android\.permission\.VIBRATE"[^>]*/>', '', s)
    m.write_text(s)
    n = 0
    for p in smali_files(work):
        s = p.read_text(errors='ignore')
        if 'Landroid/os/Vibrator;->vibrate' not in s:
            continue
        out = [ln for ln in s.splitlines(keepends=True) if 'Landroid/os/Vibrator;->vibrate' not in ln]
        p.write_text(''.join(out))
        n += 1
    log('vibrate calls removed in', n, 'file(s)')


def strip_language_picker(work):
    """Login screen ka language picker (Spanish/Indonesian) no-op kar do — sirf English."""
    n = 0
    for p in work.rglob('LoginActivityKt.smali'):
        s = p.read_text(errors='ignore')
        m = re.search(r'(\.method [^\n]*LanguageSelectionScreen\([^\n]*\n)(.*?)(\.end method)', s, re.S)
        if m:
            s = s[:m.start()] + m.group(1) + '    .locals 0\n\n    return-void\n' + m.group(3) + s[m.end():]
            p.write_text(s)
            n += 1
    log('language picker disabled in', n, 'file(s)')


def patch_palette(work):
    """Crystal-blue Ashu theme -> Lucifer crimson/gold theme (smali + res)."""
    changed = 0
    targets = list(smali_files(work)) + list((work / 'res').rglob('*.xml'))
    for p in targets:
        if p.name.startswith('R$'):
            continue
        try:
            s = p.read_text(errors='ignore')
        except Exception:
            continue
        o = s
        for old, new in PALETTE.items():
            if p.suffix == '.smali':
                # 0xAARRGGBB (resource ids 0x7f... safe)
                s = re.sub(r'0x(?!7f)([0-9a-fA-F]{2})' + old,
                           lambda m, new=new: '0x' + m.group(1) + new, s, flags=re.I)
            # "#AARRGGBB" / "#RRGGBB"
            s = re.sub(r'#([0-9a-fA-F]{2})?' + old,
                       lambda m, new=new: '#' + (m.group(1) or '') + new, s, flags=re.I)
        if s != o:
            p.write_text(s)
            changed += 1
    for p in work.rglob('CrystalVisuals.smali'):
        s = p.read_text(errors='ignore')
        for field, hx in CV_COLORS.items():
            r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
            pat = re.compile(
                r'(const/16 v0, 0x[0-9a-f]+)(\s+const/16 v1, 0x[0-9a-f]+)(\s+const/16 v2, 0x[0-9a-f]+)'
                r'(\s+invoke-static \{v0, v1, v2\}, Landroid/graphics/Color;->rgb\(III\)I\s+move-result v3\s+'
                r'sput v3, Lcom/mxtias/lorexxits/CrystalVisuals;->' + field + r':I)')
            def repl(m):
                blk = m.group(0)
                blk = re.sub(r'const/16 v0, 0x[0-9a-f]+', f'const/16 v0, 0x{r:x}', blk, count=1)
                blk = re.sub(r'const/16 v1, 0x[0-9a-f]+', f'const/16 v1, 0x{g:x}', blk, count=1)
                blk = re.sub(r'const/16 v2, 0x[0-9a-f]+', f'const/16 v2, 0x{b:x}', blk, count=1)
                return blk
            s = pat.sub(repl, s, count=1)
        p.write_text(s)
    log('palette patched in', changed, 'file(s)')


def patch_splash(work):
    (work / 'res' / 'layout' / 'activity_splash.xml').write_text(SPLASH_LAYOUT)
    (work / 'res' / 'drawable' / 'splash_bg_glow.xml').write_text(SPLASH_BG)
    (work / 'res' / 'drawable' / 'crystal_logo_frame.xml').write_text(LOGO_FRAME)
    log('splash redesigned')


def inject_gate_dex(apk):
    if not GATE_DEX.exists():
        raise SystemExit(f'gate dex missing: {GATE_DEX}')
    with zipfile.ZipFile(apk, 'a', zipfile.ZIP_DEFLATED) as z:
        names = z.namelist()
        if 'classes4.dex' in names:
            raise SystemExit('classes4.dex already exists in apk')
        z.write(GATE_DEX, 'classes4.dex')
    log('gate dex injected as classes4.dex')


def verify_apk(apk, vc):
    log('verify', apk.name)
    sh(APKSIGNER, 'verify', '--print-certs', apk)
    badging = sh(AAPT, 'dump', 'badging', apk).stdout
    if f"package: name='{NEW_PKG}'" not in badging:
        raise SystemExit('VERIFY FAIL: package != ' + NEW_PKG + '\n' + badging[:400])
    if f"versionCode='{vc}'" not in badging:
        raise SystemExit(f'VERIFY FAIL: versionCode != {vc}\n' + badging[:400])
    if "label='Lucifer'" not in badging:
        raise SystemExit('VERIFY FAIL: label != Lucifer\n' + badging[:400])
    with zipfile.ZipFile(apk) as z:
        blob = b''.join(z.read(n) for n in z.namelist() if re.match(r'classes\d*\.dex$', n))
        if 'classes4.dex' not in z.namelist():
            raise SystemExit('VERIFY FAIL: classes4.dex missing')
    found = [t.decode() for t in FORBIDDEN if t in blob]
    if found:
        raise SystemExit('VERIFY FAIL: forbidden branding in dex: ' + ', '.join(found))
    if b'zorvex-auth-latest.onrender.com' not in blob:
        raise SystemExit('VERIFY FAIL: our API host missing in dex')
    if b'LuciferGate' not in blob:
        raise SystemExit('VERIFY FAIL: LuciferGate missing in dex')
    # poora APK scan (arsc/assets/res strings) — koi Ashu/locale residue na ho
    SKIP_EXT = ('.so', '.png', '.jpg', '.jpeg', '.webp', '.ogg', '.mp3', '.wav', '.ttf', '.otf')
    with zipfile.ZipFile(apk) as z:
        text = b''.join(z.read(n) for n in z.namelist() if not n.lower().endswith(SKIP_EXT)).lower()
    hits = [t.decode() for t in FORBIDDEN_ANY if t in text]
    if hits:
        raise SystemExit('VERIFY FAIL: forbidden strings in apk: ' + ', '.join(hits))
    labels = [ln for ln in badging.splitlines() if ln.startswith('application-label-')]
    if labels:
        raise SystemExit('VERIFY FAIL: localized labels present (only English allowed): ' + '; '.join(labels[:6]))
    perms = sh(AAPT, 'dump', 'permissions', apk).stdout
    if 'android.permission.VIBRATE' in perms:
        raise SystemExit('VERIFY FAIL: VIBRATE permission still present')
    log('VERIFY OK')


def server_update(vc, vname, apk_url, message):
    if not (ADMIN_USER and ADMIN_PASS):
        log('WARN ADMIN creds missing -> server update skipped')
        return
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    def post(path, data):
        body = urllib.parse.urlencode(data).encode()
        req = urllib.request.Request(f'{SERVER_URL}{path}', data=body,
                                     headers={'Origin': SERVER_URL, 'Content-Type': 'application/x-www-form-urlencoded'})
        try:
            with op.open(req, timeout=60) as r:
                return r.status, r.read().decode('utf-8', 'ignore')
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode('utf-8', 'ignore')
    st, _ = post('/admin/login', {'username': ADMIN_USER, 'password': ADMIN_PASS})
    log('server login', st)
    st, txt = post('/admin/update-config', {
        'version_code': vc, 'version_name': vname, 'apk_url': apk_url,
        'message': message or f'Lucifer {vname} update available.', 'force': 'false',
    })
    log('server update-config', st, txt[:160])


def write_update_json(vc, vname, url, message):
    try:
        UPDATE_JSON.parent.mkdir(parents=True, exist_ok=True)
        UPDATE_JSON.write_text(json.dumps({
            'versionCode': vc, 'versionName': vname, 'url': url,
            'message': message or f'Lucifer {vname} update available.',
            'force': False, 'inAppDownload': True,
        }, indent=2) + '\n')
        log('update.json written')
    except Exception as e:
        log('WARN update.json write fail', e)


def publish(apk, vc, vname, message):
    tag = f'v{vname}'
    title = f'Lucifer {vname} (build {vc})'
    notes = f'Lucifer {vname} — rebased on new AshuBhai OG base. versionCode {vc}.'
    c = sh('gh', 'release', 'view', tag, '-R', GH_REPO, check=False)
    if c.returncode == 0:
        sh('gh', 'release', 'upload', tag, apk, '-R', GH_REPO, '--clobber')
    else:
        sh('gh', 'release', 'create', tag, apk, '-R', GH_REPO, '-t', title, '-n', notes)
    asset_url = f'https://github.com/{GH_REPO}/releases/download/{tag}/{apk.name}'
    log('asset', asset_url)
    write_update_json(vc, vname, asset_url, message)
    server_update(vc, vname, asset_url, message)
    return asset_url


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--no-publish', action='store_true')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--source-apk')
    ap.add_argument('--source-json-version', type=int, default=None)
    ap.add_argument('--source-json-name', default=None)
    ap.add_argument('--message', default='')
    args = ap.parse_args()

    src_apk = Path(args.source_apk) if args.source_apk else BASE_APK
    if not src_apk.exists():
        raise SystemExit(f'base apk missing: {src_apk}')

    meta = {}
    if META_JSON.exists():
        try:
            meta = json.loads(META_JSON.read_text())
        except Exception as e:
            log('meta read fail', e)
    src_vc = int(args.source_json_version or meta.get('versionCode', 0) or 0)
    src_vname = args.source_json_name or meta.get('versionName') or ''
    msg = args.message or meta.get('message', '') or ''
    log('base', src_apk.name, 'vc', src_vc, src_vname)

    lvc = live_version_code()
    log('live versionCode', lvc)
    if not args.force and src_vc and lvc >= src_vc:
        log('nothing to do (live', lvc, '>= base', src_vc, ') — use --force to rebuild')
        return
    new_vc = max(src_vc, lvc + 1, FLOOR_VC)
    if not src_vname:
        src_vname = '23.0.4'
    log('build versionCode', new_vc, 'versionName', src_vname)

    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    log('decompile', src_apk.name)
    sh('java', '-jar', APKTOOL, 'd', '-f', '-o', WORK, src_apk)

    old_pkg = patch_manifest(WORK)
    log('package', old_pkg, '->', NEW_PKG)
    strip_locales(WORK)
    strip_vibrate(WORK)
    strip_language_picker(WORK)
    rename_internals(WORK)
    patch_strings(WORK, src_vname)
    n1 = replace_smali(WORK, SMALI_PAIRS)
    n2 = replace_smali(WORK, BRAND_PAIRS)
    log('smali patched files: tokens', n1, 'brand', n2)
    log('buildconfig patched', patch_buildconfig(WORK, new_vc, src_vname))
    set_version(WORK, new_vc, src_vname)
    hooks = inject_hook(WORK)
    log('gate hook injected in', hooks, 'file(s)')
    if hooks < 1:
        raise SystemExit('gate hook injection failed')
    patch_palette(WORK)
    patch_splash(WORK)
    fix_bare_refs(WORK)
    install_brand(WORK)

    unsigned = WORK.parent / '_auto_unsigned.apk'
    aligned = WORK.parent / '_auto_aligned.apk'
    if unsigned.exists(): unsigned.unlink()
    if aligned.exists(): aligned.unlink()
    if (WORK / 'build').exists():
        shutil.rmtree(WORK / 'build')
    log('apktool build')
    sh('java', '-jar', APKTOOL, 'b', WORK, '-o', unsigned)
    inject_gate_dex(unsigned)
    sh(ZIPALIGN, '-f', '-p', '4', unsigned, aligned)

    RELEASES.mkdir(parents=True, exist_ok=True)
    out = RELEASES / f'Lucifer_{src_vname}_{new_vc}.apk'
    if out.exists():
        out.unlink()
    if not KS.exists() or not KS_PASS:
        raise SystemExit(f'keystore missing or KS_PASS empty (KS={KS})')
    log('sign')
    sh(APKSIGNER, 'sign', '--ks', KS, '--ks-pass', f'pass:{KS_PASS}',
       '--key-pass', f'pass:{KS_PASS}', '--ks-key-alias', KEY_ALIAS, '--out', out, aligned)

    verify_apk(out, new_vc)
    log('BUILD OK', out, out.stat().st_size)

    if args.dry_run or args.no_publish:
        log('publish skipped. APK at', out)
        return

    publish(out, new_vc, src_vname, msg)
    log('DONE')


if __name__ == '__main__':
    main()
