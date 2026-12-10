#!/usr/bin/env python3
"""
Lucifer auto-update pipeline (portable: Termux + GitHub Actions).

Upstream (AshuBhai OG) update.json poll -> naya versionCode -> APK download ->
full Lucifer rebrand (package com.lvteam->com.lucifer, label/logo, Zorvex/
Kavach/AshuBhai/ᎶᎢ┆ wipe, API+update URLs humare server pe, owner id/telegram) ->
rebuild -> zipalign -> sign (lucifer.keystore) -> verify gate ->
GitHub release (tag upstream-<srcVc>) + server /admin/update-config POST.

Dedup: agar release `upstream-<srcVc>` pehle se hai to skip (no state file needed).
Baseline: BASELINE_SRC_VC tak ke upstream ko "already done" maanta hai.

Env (sab optional, defaults Termux ke liye):
  APKTOOL_JAR APKSIGNER ZIPALIGN KS_PATH KS_PASS KS_ALIAS
  WORK_DIR RELEASES_DIR BRAND_DIR GH_REPO
  SERVER_URL ADMIN_USER ADMIN_PASS
  BASELINE_SRC_VC FLOOR_VC
  NEW_PKG OUR_API OUR_UPDATE OWNER_ID APP_NAME TELEGRAM
"""
import argparse, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.request, urllib.parse, urllib.error, http.cookiejar, zipfile
from pathlib import Path

HOME = Path('/data/data/com.termux/files/home')
BASE = HOME / 'ashu_og_208'
E = os.environ.get

APKTOOL = Path(E('APKTOOL_JAR', str(HOME / '.local/share/apktool/apktool.jar')))
APKSIGNER = E('APKSIGNER', str(HOME / 'android-sdk/build-tools/36.0.0/apksigner'))
ZIPALIGN = E('ZIPALIGN', 'zipalign')
KS = Path(E('KS_PATH', str(BASE / 'keys/lucifer.keystore')))
KS_PASS = E('KS_PASS', 'luciferpass')
KEY_ALIAS = E('KS_ALIAS', 'Lucifer')

WORK = Path(E('WORK_DIR', str(BASE / 'auto_work')))
BRAND = Path(E('BRAND_DIR', str(BASE / 'brand')))
RELEASES = Path(E('RELEASES_DIR', str(BASE / 'releases')))

SOURCES = [
    'https://raw.githubusercontent.com/ASHU0098482/ashubhaiog-releases/main/update.json',
    'https://api.github.com/repos/ASHU0098482/ashubhaiog-releases/contents/update.json',
]

OUR_API = E('OUR_API', 'https://zorvex-auth-latest.onrender.com/api/1.3/')
OUR_UPDATE = E('OUR_UPDATE', 'https://zorvex-auth-latest.onrender.com/update.json')
OWNER_ID = E('OWNER_ID', 'ZRVX-6A2B216E63B06B66')
APP_NAME = E('APP_NAME', 'Lucifer')
TELEGRAM = E('TELEGRAM', 'https://t.me/lucifer_pnl')
NEW_PKG = E('NEW_PKG', 'com.lucifer')

GH_REPO = E('GH_REPO', 'sid238/zorvex-auth')
SERVER_URL = E('SERVER_URL', 'https://zorvex-auth-latest.onrender.com').rstrip('/')
ADMIN_USER = E('ADMIN_USER', '')
ADMIN_PASS = E('ADMIN_PASS', '')

BASELINE_SRC_VC = int(E('BASELINE_SRC_VC', '28') or 28)
FLOOR_VC = int(E('FLOOR_VC', '30') or 30)

TEXT_EXT = {'.smali', '.xml', '.yml', '.yaml', '.json', '.js', '.html', '.css', '.txt', '.properties'}
BRAND_PAIRS = [
    ('ᎶᎢ┆', ''),
    ('AshuBhaiOG-Updater', 'Lucifer-Updater'),
    ('@AshuBhaiOG', '@lucifer_pnl'),
    ('@LuciferOG', '@lucifer_pnl'),
    ('luciferog', 'lucifer_pnl'),
    ('ASHUBHAI OG', 'LUCIFER'),
    ('AshuBhai OG', 'Lucifer'),
    ('ASHUBHAI', 'LUCIFER'),
    ('AshuBhai', 'Lucifer'),
    ('KAVACH', 'LUCIFER'),
    ('Kavach', 'Lucifer'),
    ('ZORVEX', 'LUCIFER'),
    ('Zorvex', 'Lucifer'),
    ('vip panel', 'Lucifer Panel'),
]
FORBIDDEN = ['keyauth.win', 'Zorvex', 'ZORVEX', 'KAVACH', 'Kavach', 'AshuBhai', 'ASHUBHAI', 'ᎶᎢ┆']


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


def fetch_upstream():
    last = None
    for u in SOURCES:
        try:
            data = json.loads(http_get(u).decode('utf-8', 'ignore'))
            if 'versionCode' in data:
                return data
        except Exception as e:
            last = e
            log('source fail', u, type(e).__name__)
    raise SystemExit(f'upstream fetch failed: {last}')


def live_version_code():
    try:
        return int(json.loads(http_get(f'{SERVER_URL}/update.json').decode()).get('versionCode', 0))
    except Exception as e:
        log('live version read fail', e)
        return 0


def release_exists(src_vc):
    r = sh('gh', 'release', 'view', f'upstream-{src_vc}', '-R', GH_REPO, check=False)
    return r.returncode == 0


def download(url, dest):
    log('download', url)
    for attempt in range(1, 4):
        try:
            raw = http_get(url, timeout=180)
            dest.write_bytes(raw)
            if dest.stat().st_size > 500_000:
                log('downloaded', dest.name, dest.stat().st_size)
                return dest
            raise RuntimeError('too small')
        except Exception as e:
            log('download retry', attempt, type(e).__name__, str(e)[:120])
            time.sleep(3)
    raise SystemExit('download failed')


def text_files(root):
    for p in root.rglob('*'):
        if p.is_file() and p.suffix.lower() in TEXT_EXT:
            yield p


def replace_all(root, pairs):
    for p in text_files(root):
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


def regex_all(root, pattern, repl):
    rx = re.compile(pattern)
    for p in text_files(root):
        try:
            s = p.read_text(errors='ignore')
        except Exception:
            continue
        ns = rx.sub(repl, s)
        if ns != s:
            p.write_text(ns)


def rename_package(work, old_pkg, new_pkg):
    if old_pkg == new_pkg:
        return
    log('rename package', old_pkg, '->', new_pkg)
    for sd in sorted(work.glob('smali*')):
        if not sd.is_dir():
            continue
        old_dir = sd.joinpath(*old_pkg.split('.'))
        new_dir = sd.joinpath(*new_pkg.split('.'))
        if old_dir.exists():
            new_dir.parent.mkdir(parents=True, exist_ok=True)
            if new_dir.exists():
                for item in list(old_dir.iterdir()):
                    dst = new_dir / item.name
                    if dst.exists():
                        shutil.rmtree(dst) if dst.is_dir() else dst.unlink()
                    shutil.move(str(item), str(dst))
                shutil.rmtree(old_dir)
            else:
                shutil.move(str(old_dir), str(new_dir))
    replace_all(work, [(old_pkg.replace('.', '/'), new_pkg.replace('.', '/')), (old_pkg, new_pkg)])


def set_version(work, vc, vname):
    y = work / 'apktool.yml'
    s = y.read_text()
    s = re.sub(r'versionCode:\s*\d+', f'versionCode: {vc}', s, count=1)
    s = re.sub(r'versionName:\s*.*', f'versionName: {vname}', s, count=1)
    y.write_text(s)


def set_manifest(work):
    m = work / 'AndroidManifest.xml'
    s = m.read_text()
    def fix_app(mt):
        tag = mt.group(0)
        tag = re.sub(r'android:label="[^"]*"', 'android:label="Lucifer"', tag, count=1)
        if 'android:label=' not in tag:
            tag = tag.replace('<application', '<application android:label="Lucifer"', 1)
        tag = re.sub(r'android:icon="[^"]*"', 'android:icon="@drawable/lv_team"', tag, count=1)
        tag = re.sub(r'android:roundIcon="[^"]*"', 'android:roundIcon="@drawable/lv_team"', tag, count=1)
        return tag
    m.write_text(re.sub(r'<application\b[^>]*>', fix_app, s, count=1, flags=re.S))
    for sp in (work / 'res' / 'values').glob('strings.xml'):
        t = sp.read_text()
        t = re.sub(r'(<string name="app_name">)[^<]*(</string>)', r'\1Lucifer\2', t)
        sp.write_text(t)


def install_brand(work):
    for dn in ('lv_team.png', 'floating_icon.png'):
        src = BRAND / dn
        if not src.exists():
            log('WARN brand missing', src)
            continue
        for ddir in work.glob('res/drawable*'):
            if ddir.is_dir():
                shutil.copyfile(src, ddir / dn)


def patch_fields(work):
    for p in work.rglob('KeyAuthLoginManager.smali'):
        s = p.read_text(errors='ignore')
        mo = re.search(r'OWNER_ID:Ljava/lang/String;\s*=\s*"([^"]*)"', s)
        old_owner = mo.group(1) if mo else None
        s = re.sub(r'(OWNER_ID:Ljava/lang/String;\s*=\s*")[^"]*(")', rf'\g<1>{OWNER_ID}\g<2>', s)
        s = re.sub(r'(APP_NAME:Ljava/lang/String;\s*=\s*")[^"]*(")', rf'\g<1>{APP_NAME}\g<2>', s)
        s = re.sub(r'(TELEGRAM_CHANNEL:Ljava/lang/String;\s*=\s*")[^"]*(")', rf'\g<1>{TELEGRAM}\g<2>', s)
        s = re.sub(r'(API_URL:Ljava/lang/String;\s*=\s*")[^"]*(")', rf'\g<1>{OUR_API}\g<2>', s)
        p.write_text(s)
        if old_owner and old_owner != OWNER_ID:
            log('owner literal', old_owner, '->', OWNER_ID)
            replace_all(work, [(f'"{old_owner}"', f'"{OWNER_ID}"')])
    for p in work.rglob('GitHubUpdater.smali'):
        s = p.read_text(errors='ignore')
        s = re.sub(r'(UPDATE_API_URL:Ljava/lang/String;\s*=\s*")[^"]*(")', rf'\g<1>{OUR_UPDATE}\g<2>', s)
        s = re.sub(r'(UPDATE_JSON_URL:Ljava/lang/String;\s*=\s*")[^"]*(")', rf'\g<1>{OUR_UPDATE}\g<2>', s)
        p.write_text(s)


def patch_urls(work):
    regex_all(work, r'https?://[^"\s]+?/api/1\.3/', OUR_API)
    regex_all(work, r'https?://api\.github\.com/repos/[^"]+?/contents/update\.json', OUR_UPDATE)
    regex_all(work, r'https?://raw\.githubusercontent\.com/[^"\s]+?/update\.json', OUR_UPDATE)


def verify_apk(apk, vc):
    log('verify', apk.name)
    sh(APKSIGNER, 'verify', '--print-certs', apk)
    badging = sh('aapt', 'dump', 'badging', apk).stdout
    if "package: name='com.lucifer'" not in badging:
        raise SystemExit('VERIFY FAIL: package != com.lucifer\n' + badging[:400])
    if f"versionCode='{vc}'" not in badging:
        raise SystemExit(f'VERIFY FAIL: versionCode != {vc}\n' + badging[:400])
    if "label='Lucifer'" not in badging:
        raise SystemExit('VERIFY FAIL: label != Lucifer\n' + badging[:400])
    with zipfile.ZipFile(apk) as z:
        blob = b''.join(z.read(n) for n in z.namelist() if re.match(r'classes\d*\.dex$', n))
    found = [t for t in FORBIDDEN if t.encode('utf-8') in blob]
    if found:
        raise SystemExit('VERIFY FAIL: forbidden branding in dex: ' + ', '.join(found))
    if b'zorvex-auth-latest.onrender.com' not in blob:
        raise SystemExit('VERIFY FAIL: our API host missing in dex')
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


def publish(apk, src_vc, vc, vname, message):
    tag = f'upstream-{src_vc}'
    title = f'Lucifer {vname} (build {vc})'
    notes = f'Auto-rebranded from upstream vc{src_vc} {vname}. versionCode {vc}.'
    c = sh('gh', 'release', 'create', tag, apk, '-R', GH_REPO, '-t', title, '-n', notes, check=False)
    if c.returncode != 0:
        log('release create failed/exists -> upload clobber')
        sh('gh', 'release', 'upload', tag, apk, '-R', GH_REPO, '--clobber')
    asset_url = f'https://github.com/{GH_REPO}/releases/download/{tag}/{apk.name}'
    log('asset', asset_url)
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
    args = ap.parse_args()

    if args.source_apk:
        src_apk = Path(args.source_apk)
        src_vc = args.source_json_version or 0
        src_vname = args.source_json_name or '2.0.8'
        msg = ''
    else:
        up = fetch_upstream()
        src_vc = int(up.get('versionCode', 0))
        src_vname = up.get('versionName', '2.0.8')
        msg = up.get('message', '')
        log('upstream', 'vc', src_vc, src_vname)
        if not args.force:
            if src_vc <= BASELINE_SRC_VC:
                log(f'no update (src {src_vc} <= baseline {BASELINE_SRC_VC})')
                return
            if release_exists(src_vc):
                log(f'already published upstream-{src_vc}')
                return
        RELEASES.mkdir(parents=True, exist_ok=True)
        src_apk = RELEASES / f'upstream_{src_vc}.apk'
        if not src_apk.exists():
            download(up.get('url', ''), src_apk)

    lvc = live_version_code()
    new_vc = max(src_vc, lvc + 1, FLOOR_VC + 1)
    log('build versionCode', new_vc, '(src', src_vc, 'live', lvc, 'floor', FLOOR_VC, ')')

    if WORK.exists():
        shutil.rmtree(WORK)
    WORK.mkdir(parents=True)
    log('decompile', src_apk.name)
    sh('java', '-jar', APKTOOL, 'd', '-f', '-o', WORK, src_apk)

    man = (WORK / 'AndroidManifest.xml').read_text(errors='ignore')
    mo = re.search(r'package="([^"]+)"', man)
    old_pkg = mo.group(1) if mo else 'com.lvteam'
    log('source package', old_pkg)

    rename_package(WORK, old_pkg, NEW_PKG)
    log('branding tokens')
    replace_all(WORK, BRAND_PAIRS)
    log('patch fields')
    patch_fields(WORK)
    log('patch urls')
    patch_urls(WORK)
    set_version(WORK, new_vc, src_vname)
    set_manifest(WORK)
    install_brand(WORK)

    unsigned = WORK.parent / '_auto_unsigned.apk'
    aligned = WORK.parent / '_auto_aligned.apk'
    if (WORK / 'build').exists():
        shutil.rmtree(WORK / 'build')
    log('apktool build')
    sh('java', '-jar', APKTOOL, 'b', WORK, '-o', unsigned)
    sh(ZIPALIGN, '-f', '-p', '4', unsigned, aligned)
    out = RELEASES / f'lucifer_{new_vc}.apk'
    if out.exists():
        out.unlink()
    log('sign')
    sh(APKSIGNER, 'sign', '--ks', KS, '--ks-pass', f'pass:{KS_PASS}',
       '--key-pass', f'pass:{KS_PASS}', '--ks-key-alias', KEY_ALIAS, '--out', out, aligned)

    verify_apk(out, new_vc)
    log('BUILD OK', out, out.stat().st_size)

    if args.dry_run or args.no_publish:
        log('publish skipped. APK at', out)
        return

    publish(out, src_vc, new_vc, src_vname, msg)
    log('DONE')


if __name__ == '__main__':
    main()
