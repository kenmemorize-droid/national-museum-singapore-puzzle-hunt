#!/usr/bin/env python3
"""Team mode test: several headless phones against a stand-in for Firestore.
The stand-in keeps the team documents here and applies a Python port of firestore.rules to every write.
Run: python3 test_team.py [site dir]"""
import asyncio, copy, functools, http.server, json, socketserver, sys, threading, time, pathlib
from playwright.async_api import async_playwright

SITE = sys.argv[1] if len(sys.argv) > 1 else str(pathlib.Path(__file__).parent / 'site')
SHOTS = pathlib.Path(__file__).parent / 'shots'; SHOTS.mkdir(exist_ok=True)
import os
# The admin passcode is not kept in the repo: pass it as ODY_ADMIN_PASS (or put it in admin-passcode.txt, which git ignores).
_pf = pathlib.Path(__file__).parent / 'admin-passcode.txt'
PASSCODE = os.environ.get('ODY_ADMIN_PASS') or (_pf.read_text().strip() if _pf.exists() else '')
RESULTS = []
def check(name, ok, extra=''):
    RESULTS.append((name, bool(ok))); print(('PASS ' if ok else 'FAIL ') + name + ((' | ' + str(extra)) if extra and not ok else ''))

# ---------------- stand-in Firestore with the rules ported ----------------
import re
DOCS = {}      # id -> {'data': dict, 'version': int}
SUBS = []      # (page, id)
DENIED = []    # log of refused writes

def diff(a, b):   # a.diff(b) as in the rules language
    added = set(a) - set(b); removed = set(b) - set(a); changed = {k for k in set(a) & set(b) if a[k] != b[k]}
    return added, removed, changed, added | removed | changed
def good_name(n, mx): return isinstance(n, str) and 1 <= len(n) <= mx
def rule_create(uid, code, after):
    return (uid is not None and re.fullmatch(r'[A-Z]{3,8}-[0-9]{4}', code) is not None
        and set(after) <= {'name', 'leader', 'created', 'members', 'solves'}
        and good_name(after.get('name'), 30) and after.get('leader') == uid
        and isinstance(after.get('members'), dict) and len(after['members']) == 1 and uid in after['members']
        and good_name(after['members'][uid].get('name'), 20)
        and isinstance(after.get('solves'), dict) and len(after['solves']) == 0)
def rule_update(uid, before, after):
    if uid is None: return False
    touched = diff(after, before)[3]
    mt = diff(after.get('members', {}), before.get('members', {}))[3]
    member = uid in before.get('members', {})
    joining = (touched <= {'members'} and not member and uid in after['members'] and mt <= {uid}
        and len(after['members']) <= 4 and good_name(after['members'][uid].get('name'), 20))
    sa, sr, sc, _ = diff(after.get('solves', {}), before.get('solves', {}))
    solving = member and touched <= {'solves'} and not sr and not sc and len(after['solves']) <= 100
    leaving = (member and touched <= {'members', 'leader'} and uid not in after['members'] and mt <= {uid}
        and (len(after['members']) == 0 or after['leader'] in after['members']))
    return joining or solving or leaving
def rule_delete(uid, before):
    return uid in before.get('members', {}) and len(before['members']) == 1 and len(before.get('solves', {})) == 0

NOWOFF = [0]                       # tests may move the server's clock
def now(): return int(time.time() * 1000) + NOWOFF[0]
DAY = 86400000
def resolve(v, T=None):
    if isinstance(v, dict):
        if v.get('__st') == 1: return T if T is not None else now()
        return {k: resolve(x, T) for k, x in v.items()}
    if isinstance(v, list): return [resolve(x, T) for x in v]
    return v
def apply_update(before, data, T=None):
    after = copy.deepcopy(before)
    for path, v in data.items():
        parts = path.split('.'); d = after
        for p in parts[:-1]: d = d.setdefault(p, {})
        if isinstance(v, dict) and v.get('__del') == 1: d.pop(parts[-1], None)
        else: d[parts[-1]] = resolve(v, T)
    return after

# ---- gallery codes (20 Dec): codes/, passes/, vault/, admins/ ----
PASS_RE = r'[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}'
def data_of(id, staged=None):
    if staged is not None and id in staged: return staged[id]
    d = DOCS.get(id); return d['data'] if d else None
def is_admin(uid): return uid is not None and ('admins/' + uid) in DOCS
def running(c, T): return bool(c) and c.get('first') is not None and T < c['first'] + 30 * DAY
def in_team(uid, t):
    if t == '': return True
    d = data_of(t); return bool(d) and uid in d.get('members', {})
def rule_codes(uid, cid, op, before, after, T, staged):
    c = cid.split('/', 1)[1]
    if op == 'delete': return is_admin(uid)
    if before is None:
        return (is_admin(uid) and re.fullmatch(PASS_RE, c) is not None and set(after) <= {'made', 'by', 'note'}
                and after.get('by') == uid and after.get('made') == T)
    touched = diff(after, before)[3]
    first_use = (before.get('first') is None and touched <= {'team', 'first', 'uids'} and after.get('first') == T
                 and after.get('uids') == [uid] and isinstance(after.get('team'), str) and in_team(uid, after['team']))
    add_phone = (running(before, T) and touched <= {'uids'} and uid not in before.get('uids', [])
                 and after.get('uids') == before.get('uids', []) + [uid]
                 and len(after['uids']) <= (1 if before.get('team') == '' else 4)
                 and before.get('team') != '' and in_team(uid, before.get('team')))
    return uid is not None and (first_use or add_phone)
def rule_passes(uid, pid, op, before, after, T, staged):
    u = pid.split('/', 1)[1]
    if op == 'delete' or uid != u: return False
    c = data_of('codes/' + str(after.get('code')), staged)
    return set(after) <= {'code'} and bool(c) and uid in c.get('uids', [])
def rule_vault(uid, vid, op, before, after, T, staged):
    return op != 'delete' and vid == 'vault/gallery' and is_admin(uid) and set(after) <= {'k'} and isinstance(after.get('k'), str)
def rule_team_passing(uid, code, before, after, staged):
    touched = diff(after, before)[3]
    c = data_of('codes/' + str(after.get('pass')), staged)
    return uid in before.get('members', {}) and touched <= {'pass'} and bool(c) and c.get('team', '') == code
def can_get(uid, id):
    if uid is None: return False
    if '/' not in id or id.startswith('codes/'): return True
    coll, x = id.split('/', 1)
    if coll in ('passes', 'admins'): return uid == x
    if coll == 'vault':
        if is_admin(uid): return True
        p = data_of('passes/' + uid)
        return bool(p) and running(data_of('codes/' + str(p.get('code'))), now())
    return False

def commit_writes(uid, writes):
    """Apply the writes together if the rules allow each of them (getAfter sees all of them). Returns an error or None."""
    T = now(); staged = {}
    for w in writes:
        cur = data_of(w['id'], staged)
        if w['op'] == 'set': staged[w['id']] = resolve(w['data'], T)
        elif w['op'] == 'update':
            if cur is None: return 'not-found'
            staged[w['id']] = apply_update(cur, w['data'], T)
        else: staged[w['id']] = None
    for w in writes:
        id = w['id']; before = data_of(id); after = staged[id]; op = w['op']
        if '/' not in id:                                  # teams
            if op == 'set': ok = before is None and rule_create(uid, id, after)
            elif op == 'update': ok = before is not None and (rule_update(uid, before, after) or rule_team_passing(uid, id, before, after, staged))
            else: ok = before is None or rule_delete(uid, before)
        else:
            coll = id.split('/', 1)[0]
            f = {'codes': rule_codes, 'passes': rule_passes, 'vault': rule_vault}.get(coll)
            ok = bool(f) and f(uid, id, op, before, after, T, staged)
        if not ok: DENIED.append((uid, w)); return 'permission-denied'
    for id, after in staged.items():
        cur = DOCS.get(id)
        if after is None: DOCS.pop(id, None)
        else: DOCS[id] = {'data': after, 'version': (cur['version'] + 1) if cur else 1}
    return None
def write(uid, w): return commit_writes(uid, [w])
async def notify(doc_id):
    data = DOCS[doc_id]['data'] if doc_id in DOCS else None
    for pg, i in list(SUBS):
        if i == doc_id and not pg.is_closed():
            try: await pg.evaluate("([i, d]) => window.__fbNotify && window.__fbNotify(i, d)", [doc_id, data])
            except Exception: pass
async def fb(source, op, a):
    uid = a.get('uid')
    if op == 'get':
        if not can_get(uid, a['id']): return {'error': 'permission-denied'}
        d = DOCS.get(a['id']); return {'data': d['data'] if d else None, 'version': d['version'] if d else 0}
    if op == 'list':
        if a.get('coll') != 'codes' or not is_admin(uid): return {'error': 'permission-denied'}
        return {'rows': [{'id': k.split('/', 1)[1], 'data': v['data']} for k, v in DOCS.items() if k.startswith('codes/')]}
    if op == 'listen':
        if uid is None: return {'error': 'permission-denied'}
        SUBS.append((source['page'], a['id'])); d = DOCS.get(a['id']); return {'data': d['data'] if d else None}
    if op == 'commit':
        for i, v in a['reads'].items():
            if (DOCS[i]['version'] if i in DOCS else 0) != v: return {'retry': True}
        e = commit_writes(uid, a['writes'])
        if e: return {'error': e}
        for i in {w['id'] for w in a['writes']}: asyncio.get_event_loop().create_task(notify(i))
        return {'ok': True}
    return {'error': 'unimplemented'}

# ---------------- helpers ----------------
def serve(root):
    class Q(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
        def end_headers(self): self.send_header('Cache-Control', 'no-store'); super().end_headers()
    socketserver.TCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer(('127.0.0.1', 0), functools.partial(Q, directory=root))
    threading.Thread(target=srv.serve_forever, daemon=True).start(); return srv.server_address[1]

async def main():
    port = serve(SITE); URL = f'http://127.0.0.1:{port}/' + os.environ.get('ODY_PAGE', 'index.html')
    async with async_playwright() as pw:
        br = await pw.chromium.launch(executable_path='/usr/bin/google-chrome', args=['--no-sandbox'])
        errors = {}; requested = {}
        async def phone(name, fake=True, motion='reduce'):
            ctx = await br.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2, reduced_motion=motion)
            if fake:
                await ctx.expose_binding('__fb', fb)
                await ctx.add_init_script(f"window.__FAKE_UID__ = 'uid{name}'; window.__ODY_TEAM_JS__ = './fake-team.js';")
            pg = await ctx.new_page(); errors[name] = []; requested[name] = []
            pg.on('pageerror', lambda e: errors[name].append(str(e)))
            pg.on('console', lambda m: errors[name].append('console: ' + m.text) if m.type == 'error' and 'Failed to load resource' not in m.text else None)
            pg.on('request', lambda r: requested[name].append(r.url))
            await pg.goto(URL, wait_until='domcontentloaded'); await pg.wait_for_timeout(500)
            return pg
        ev = lambda pg, js: pg.evaluate(js)
        wait = lambda pg, t=250: pg.wait_for_timeout(t)
        async def cover(pg):
            if await ev(pg, "document.documentElement.classList.contains('cover-on')"):
                await pg.click('.cv-go'); await wait(pg, 300)
        async def begin(pg):
            await cover(pg)
            if await ev(pg, "S.view === 'hero'"): await pg.click('[data-act="begin"]'); await wait(pg, 400)
        async def create(pg, team, name):
            await pg.click('#teTabTeam'); await pg.fill('#teTeamName', team); await pg.fill('#teLeadName', name)
            await pg.click('[data-tact="create"]'); await pg.wait_for_selector('#teDone:not([hidden])', timeout=8000)
            return await pg.inner_text('#teDoneBig')
        async def join(pg, code, name, expect_ok=True):
            await pg.click('#teTabTeam'); await pg.click('.te-seg [data-v="join"]'); await pg.fill('#teCode', code); await pg.fill('#teJoinName', name)
            await pg.click('[data-tact="join"]')
            if expect_ok: await pg.wait_for_selector('#teDone:not([hidden])', timeout=8000); return ''
            await pg.wait_for_function("!document.querySelector('[data-tact=join]').disabled && document.querySelector('#teFb').textContent && !document.querySelector('#teFb').classList.contains('ok')", timeout=8000)
            return await pg.inner_text('#teFb')
        vis = lambda loc: loc.first.is_visible() if True else None

        # ---------- T0: solo ----------
        s = await phone('S')
        check('T0 entry screen shows on a first visit', await s.is_visible('#tEntry') and await s.is_visible('#tePaneSolo'))
        await s.screenshot(path=str(SHOTS / '01-entry-solo.png'))
        await s.click('[data-tact="solo"]'); await wait(s)
        check('T0 solo needs a name', 'Type your name' in await s.inner_text('#teFb'))
        await s.fill('#teSoloName', '  Kenneth  '); await s.click('[data-tact="solo"]'); await wait(s)
        check('T0 entry closes, cover is next', not await s.is_visible('#tEntry') and await s.is_visible('#cover'))
        await begin(s)
        check('T0 solo reaches the first zone', await ev(s, "S.view") == 's0')
        await s.fill('.plinth[data-p="1001"] .ans', 'towers'); await s.click('.plinth[data-p="1001"] [data-act="check"]'); await wait(s)
        check('T0 solo solve works', await ev(s, "!!S.pearls[1001]"))
        check('T0 solo makes no team notes and loads no team code', await s.locator('.tnote').count() == 0 and not any('team.js' in u for u in requested['S']))
        await s.click('[data-act="menu"]'); await wait(s)
        check('T0 settings shows the solo player', 'Playing solo as Kenneth' in await s.inner_text('#tSet'))
        check('T0 reset is hidden from players', not await s.is_visible('#resetBtn'))
        await s.screenshot(path=str(SHOTS / '02-settings-solo.png'))
        await s.click('#sheetBack [data-act="close"]')
        await s.reload(wait_until='domcontentloaded'); await wait(s, 500)
        check('T0 returning player skips the entry screen', not await s.is_visible('#tEntry') and await s.is_visible('#cover'))

        # ---------- T1-T3: create, join, refusals ----------
        A = await phone('A'); await A.click('#teTabTeam'); await wait(A)
        await A.screenshot(path=str(SHOTS / '03-entry-team-create.png'))
        await A.click('[data-tact="create"]'); await wait(A)
        check('T1 create needs a team name', 'Give your team a name' in await A.inner_text('#teFb'))
        code = await create(A, 'The Night Shift', 'Mei Ling')
        check('T1 team created with a code', re.fullmatch(r'[A-Z]{3,8}-[0-9]{4}', code) is not None, code)
        await A.screenshot(path=str(SHOTS / '04-entry-code.png'))
        await A.click('[data-tact="edone"]'); await wait(A)
        check('T1 store has the team, leader only', code in DOCS and list(DOCS[code]['data']['members']) == ['uidA'] and DOCS[code]['data']['leader'] == 'uidA')
        B = await phone('B'); await join(B, code.lower().replace('-', ''), 'Alex')
        check('T2 join by lower-case code without hyphen', 'uidB' in DOCS[code]['data']['members'])
        check('T2 joiner sees the team name', 'The Night Shift' in await B.inner_text('#teDoneBig'))
        await B.screenshot(path=str(SHOTS / '05-entry-joined.png'))
        await B.click('[data-tact="edone"]')
        C = await phone('C')
        check('T3 duplicate name refused', 'already uses that name' in await join(C, code, 'alex', False))
        check('T3 wrong code refused', 'No team has that code' in await join(C, 'TURTLE-0000' if code != 'TURTLE-0000' else 'PEARL-0000', 'Ben', False))
        check('T3 malformed code refused', 'does not look right' in await join(C, '12', 'Ben', False))
        await join(C, code, 'Ben'); await C.click('[data-tact="edone"]')
        D = await phone('D'); await join(D, code, 'Chitra'); await D.click('[data-tact="edone"]')
        E = await phone('E')
        check('T3 fifth player refused', '4 players' in await join(E, code, 'Dev', False))
        check('T3 store has exactly 4 members', len(DOCS[code]['data']['members']) == 4)

        # ---------- T4: solve on A; on B the pearl appears and the panel stays open ----------
        await begin(A); await begin(B)
        await A.fill('.plinth[data-p="1001"] .ans', 'TOWERS'); await A.click('.plinth[data-p="1001"] [data-act="check"]'); await wait(A, 400)
        check('T4 A’s solve reaches the store', DOCS[code]['data']['solves'].get('p1001', {}).get('by') == 'uidA')
        await wait(B, 300)
        check('T4 B gets the pearl by itself', await ev(B, "!!S.pearls[1001] && S.tc.p1001 === 'Mei Ling'") and await B.locator('#tray .pearl.full[data-p="1001"]').count() == 1)
        check('T4 there is no Clear button anywhere', await B.locator('[data-tact="clear"], [data-tact="clearall"], .tclr, .tbar').count() == 0)
        check('T4 B’s panel stays open with “Mei Ling found this pearl. Try it yourself.”', await B.is_visible('.plinth[data-p="1001"] .ask') and not await B.is_visible('.plinth[data-p="1001"] .got')
              and 'Mei Ling found this pearl. Try it yourself.' in await B.inner_text('.plinth[data-p="1001"] .tnote'))
        check('T4 A sees no note on its own solve', await A.locator('.plinth[data-p="1001"] .tnote').count() == 0)
        await B.locator('.plinth[data-p="1001"]').scroll_into_view_if_needed(); await B.screenshot(path=str(SHOTS / '06-try-it-yourself-panel.png'))
        await B.fill('.plinth[data-p="1001"] .ans', 'nope'); await B.click('.plinth[data-p="1001"] [data-act="check"]'); await wait(B, 300)
        check('T4 a wrong try leaves it open', await B.is_visible('.plinth[data-p="1001"] .ask') and await ev(B, "!(S.ty && S.ty.p1001)"))
        await B.fill('.plinth[data-p="1001"] .ans', 'towers'); await B.click('.plinth[data-p="1001"] [data-act="check"]'); await wait(B, 300)
        check('T4 B solves it for themselves', await ev(B, "S.ty.p1001 === 1") and await B.is_visible('.plinth[data-p="1001"] .got')
              and 'got there first. You solved it too.' in await B.inner_text('.plinth[data-p="1001"] .got'))
        check('T4 B’s own try is not sent to the team', DOCS[code]['data']['solves']['p1001']['by'] == 'uidA' and await ev(B, "TEAM.status().queued.length") == 0)

        # ---------- T5: a teammate's zone, in order, and the hatch to try ----------
        await ev(A, "solvePanel(1002); solvePanel(1003); solveLock('L0')"); await wait(B, 500)
        check('T5 B gets the pearls, then the hatch, in order', await ev(B, "!!S.pearls[1002] && !!S.pearls[1003] && !!S.locks.L0 && isOpen(1)"))
        check('T5 the hatch is open to try and the way down shows', await B.is_visible('#h-L0 .hbody') and 'opened this hatch' in await B.inner_text('#h-L0 .tnote')
              and await B.is_visible('#h-L0 .hdone [data-act="go"]'))
        check('T5 the answer is not shown on the hatch', 'GARDEN' not in (await B.inner_text('#h-L0')).replace(' ', ''))
        await B.locator('#h-L0').scroll_into_view_if_needed(); await B.screenshot(path=str(SHOTS / '07-try-it-yourself-hatch.png'))
        await B.fill('.boxes[data-l="L0"] input', 'FOREST'); await B.click('[data-act="try"][data-l="L0"]'); await wait(B, 300)
        check('T5 a wrong word keeps the hatch open to the team and saved', await ev(B, "!!S.locks.L0 && !(S.ty && S.ty.lL0) && JSON.parse(localStorage.getItem(KEY)).locks.L0 === true"))
        await B.fill('.boxes[data-l="L0"] input', 'GARDEN'); await B.click('[data-act="try"][data-l="L0"]'); await wait(B, 300)
        check('T5 the right word counts as B’s own', await ev(B, "S.ty.lL0 === 1 && !!S.locks.L0") and 'You solved it too' in await B.inner_text('#h-L0 .hdone'))

        # ---------- T6: offline queue and first-solver credit ----------
        await ev(B, "window.__fbOffline = true"); await ev(B, "descend('s1')"); await wait(B, 300)
        await ev(B, "solvePanel(1004); solvePanel(1005)"); await wait(B, 300)
        check('T6 offline solves are queued on the phone', await ev(B, "TEAM.status().queued.join()") == 'p1004,p1005' and 'p1004' not in DOCS[code]['data']['solves'])
        await ev(A, "solvePanel(1004)"); await wait(A, 300)
        await B.click('[data-act="menu"]'); await wait(B)
        check('T6 settings says 2 solves are waiting', '2 solves are waiting' in await B.inner_text('#tSet'))
        await B.screenshot(path=str(SHOTS / '08-settings-team-queued.png')); await B.click('#sheetBack [data-act="close"]')
        await ev(B, "window.__fbOffline = false; window.dispatchEvent(new Event('online'))"); await wait(B, 800)
        sv = DOCS[code]['data']['solves']
        check('T6 queue is sent when back online', await ev(B, "TEAM.status().queued.length") == 0 and sv.get('p1005', {}).get('by') == 'uidB')
        check('T6 first solver keeps the credit', sv['p1004']['by'] == 'uidA')
        await ev(A, "descend('s1')"); await wait(A, 500)
        check('T6 A now has Alex’s pearl, open to try', await ev(A, "!!S.pearls[1005]") and 'Alex found this pearl' in await A.inner_text('.plinth[data-p="1005"] .tnote'))
        check('T6 no write was refused by the rules so far', not DENIED, DENIED[:2])

        # ---------- T6b: the gallery lock: the page, the admin screen, making codes ----------
        page_src = (pathlib.Path(SITE) / 'index.html').read_text(encoding='utf-8')
        check('T6b the page holds no gallery answers or gallery code', all(w not in page_src for w in ['HORSEMAN', 'EPERGNE', 'MICROPHONE', 'Let it be heard', 'f3b6808637855144', 'const GZ']) and len(page_src) < 600000, len(page_src))
        GKEYV = (pathlib.Path(__file__).parent / 'gallery-key.txt').read_text().strip()
        AH = (pathlib.Path(__file__).parent / 'admin-hash.txt').read_text().strip()
        K = await phone('K'); await K.context.add_init_script("window.__FAKE_ADMIN_UID__ = 'uidK';")
        await K.evaluate("([h]) => { localStorage.setItem('odyssea-admin-ok', h); localStorage.setItem(KEY + '-admin', '1'); localStorage.setItem('odyssea-player-v1', JSON.stringify({ mode: 'solo', name: 'Kenneth' })); }", [AH])
        await K.reload(wait_until='domcontentloaded'); await wait(K, 600); await cover(K)
        await K.click('[data-act="menu"]'); await wait(K, 300)
        check('T6b admin mode shows the gallery codes screen', await K.is_visible('#tCodes') and 'Sign in with Google' in await K.inner_text('#tCodes'))
        await K.click('[data-tact="adin"]'); await wait(K, 600)
        check('T6b an account not in admins/ sees only its ID', 'uidK' in await K.inner_text('#tCodes') and await K.locator('[data-tact="admake"]').count() == 0)
        DOCS['admins/uidK'] = {'data': {'note': 'owner'}, 'version': 1}
        await K.click('[data-tact="adout"]'); await ev(K, "window.__FAKE_ADMIN_UID__ = 'uidK'"); await K.click('[data-tact="adin"]'); await wait(K, 600)
        check('T6b the owner sees Make codes, and that the key is not set', await K.locator('[data-tact="admake"]').count() == 1 and 'not set' in await K.inner_text('#tCodes'))
        await K.fill('#adKey', GKEYV); await K.click('[data-tact="adkey"]'); await wait(K, 400)
        check('T6b the owner saves the gallery key', DOCS.get('vault/gallery', {}).get('data', {}).get('k') == GKEYV)
        await K.fill('#adN', '4'); await K.fill('#adNote', 'first run'); await K.click('[data-tact="admake"]'); await wait(K, 900)
        codes = (await K.input_value('#adNewTxt')).split('\n')
        check('T6b Make codes gives 4 codes in the store', len(codes) == 4 and all(re.fullmatch(PASS_RE, c) and ('codes/' + c) in DOCS for c in codes), codes)
        await K.click('[data-tact="adlist"]'); await wait(K, 600)
        check('T6b the list shows them unused, with the note', (await K.inner_text('#tCodes .adtab')).count('Unused') >= 4 and 'first run' in await K.inner_text('#tCodes .adtab'))
        await K.locator('#tCodes').scroll_into_view_if_needed(); await K.screenshot(path=str(SHOTS / '19-admin-codes.png'))
        await K.click('#sheetBack [data-act="close"]')
        n0 = len(DENIED)
        check('T6b a player cannot make codes or read the key', write('uidA', {'op': 'set', 'id': 'codes/ZZZZ-ZZZZ', 'data': {'made': {'__st': 1}, 'by': 'uidA'}}) == 'permission-denied' and not can_get('uidA', 'vault/gallery'))
        del DENIED[n0:]

        # ---------- T7: gallery ----------
        for pg in (A, B, C):
            await cover(pg); await ev(pg, "adminSkip(); setView('g1')"); await wait(pg, 500)
        check('T7 the gallery is shut: the gate takes the place of an exhibit', await A.is_visible('#gGate') and not await A.is_visible('#gz-1') and await ev(A, "TEAM.lock.state") == 'locked')
        await ev(A, "setView('shg')"); await wait(A, 300)
        check('T7 the gallery map itself stays open', await A.is_visible('#shg') and not await A.is_visible('#gGate'))
        await ev(A, "setView('g3')"); await wait(A, 300)
        await A.screenshot(path=str(SHOTS / '20-gate.png'))
        await A.fill('#gCode', 'ABCD'); await A.click('[data-tact="gopen"]'); await wait(A, 200)
        check('T7 a malformed code is refused on the phone', 'looks like ABCD-EFGH' in await A.inner_text('#gGate'))
        await A.fill('#gCode', 'ZZZZ-ZZZZ'); await A.click('[data-tact="gopen"]'); await wait(A, 600)
        check('T7 an unknown code is refused', 'not right' in await A.inner_text('#gGate'))
        await A.fill('#gCode', codes[0].lower().replace('-', ' ')); await A.click('[data-tact="gopen"]'); await A.wait_for_function("TEAM.lock.state === 'open'", timeout=8000)
        cd = DOCS['codes/' + codes[0]]['data']
        check('T7 the code opens the gallery for A and is tied to the team', cd['team'] == code and cd['uids'][0] == 'uidA' and DOCS[code]['data'].get('pass') == codes[0] and await ev(A, "typeof GZ") == 'object', (cd, DOCS[code]['data'].get('pass'), await ev(A, "typeof GZ")))
        await wait(B, 1200); await wait(C, 300)
        check('T7 teammates at the gate open with the team’s code by themselves', await ev(B, "TEAM.lock.state") == 'open' and await ev(C, "TEAM.lock.state") == 'open'
              and sorted(DOCS['codes/' + codes[0]]['data']['uids']) == ['uidA', 'uidB', 'uidC'])
        for pg in (A, B, C):
            await ev(pg, "setView('g1')"); await wait(pg, 500)
            await ev(pg, "document.querySelector('#zt') && !document.querySelector('#zt').hidden && closeTalk()")
        check('T7 admin shortcuts are not sent to the team', 'lMETA' not in DOCS[code]['data']['solves'] and 'p1013' not in DOCS[code]['data']['solves'])
        await ev(A, "gSolve(1, 0)"); await wait(B, 500)
        card = B.locator('.gp[data-n="1"][data-i="0"]')
        check('T7 B gets the piece and the puzzle stays open', await ev(B, "!!S.gp['1-0'] && S.tc.g1_0 === 'Mei Ling' && silOpen(1) > 0") and await card.count() == 1
              and 'done' not in (await card.get_attribute('class')) and 'found this piece. Try it yourself.' in await card.inner_text())
        check('T7 the next puzzle in the zone counts it as done', await ev(B, "gSolved(1)") >= 1)
        await card.scroll_into_view_if_needed(); await B.screenshot(path=str(SHOTS / '09-try-it-yourself-gallery.png'))
        await ev(B, "gSolve(1, 0)"); await wait(B, 400)
        check('T7 B’s own solve shows the solution and the note', await ev(B, "S.ty.g1_0 === 1") and 'done' in (await card.get_attribute('class')) and 'got there first' in await card.inner_text())
        await ev(A, "gSolve(1, 1); gSolve(1, 2); artFound(1); closeFound && closeFound()"); await wait(B, 600)
        check('T7 B gets the artefact quietly: no found moment pops up', await ev(B, "!!S.art[1] && document.querySelector('#fd').hidden"))
        art = B.locator('.gp.art[data-n="1"]')
        check('T7 the artefact card is open to try', await art.count() == 1 and 'found this artefact' in await art.inner_text() and await art.locator('.ain').count() == 1, (await art.count()) and (await art.first.inner_text())[:300])
        await art.scroll_into_view_if_needed(); await B.screenshot(path=str(SHOTS / '10-try-it-yourself-artefact.png'))
        nm = await ev(B, "artOf(1).names[0]")
        await art.locator('.ain').fill(nm); await art.locator('[data-act="acheck"]').click(); await wait(B, 500)
        check('T7 naming it plays the found moment for B', await ev(B, "S.ty.a1 === 1 && FD !== null"))
        await B.screenshot(path=str(SHOTS / '11-artefact-found-own.png'))
        await ev(B, "FD && closeFound()"); await wait(B, 300)

        # zone 4: a teammate's solves never start Wrath's take-over
        await ev(A, "gSolve(4, 0); gSolve(4, 1); gSolve(4, 2)"); await wait(A, 1500)
        await ev(A, "document.querySelector('.g4-wr') && document.querySelector('.g4-wr').remove(); scLock(false)")
        await ev(B, "setView('g4')"); await wait(B, 1200); await ev(B, "!document.querySelector('#zt').hidden && closeTalk()")
        check('T7 zone 4 arrives without Wrath’s take-over', await ev(B, "!!S.gp['4-0'] && !!S.gp['4-1'] && !!S.gp['4-2'] && !document.querySelector('.g4-wr')"))
        pc = B.locator('.gp[data-n="4"][data-i="2"]')
        check('T7 the piano is open to try under its new name', 'Let it be heard' in await pc.inner_text() and await pc.locator('.g4-kb').count() == 1 and 'Sound on' in await pc.inner_text())
        await pc.scroll_into_view_if_needed(); await B.screenshot(path=str(SHOTS / '12-piano.png'))

        # zones 2, 3, 5, 6, 7 and the conclusion
        await ev(A, "for (const n of [2,3,5,6,7]) { zoneP(n).forEach((p, i) => gSolve(n, i)); } for (const n of [2,3,4,5,6,7]) { artFound(n); closeFound(); }"); await wait(A, 800)
        await wait(B, 800)
        check('T7 B holds all seven artefacts with no overlay', await ev(B, "artCount()") == 7 and await ev(B, "document.querySelector('#fd').hidden"))
        for n in (5, 6, 7):
            await ev(B, f"setView('g{n}')"); await wait(B, 500); await ev(B, "!document.querySelector('#zt').hidden && closeTalk()")
            cnt = await B.locator(f'#gzb-{n} .gp[data-i] .tnote').count()
            check(f'T7 zone {n}: the team’s puzzles are open to try', cnt == len(await ev(B, f"zoneP({n}).map(x => 1)")) or (n == 6 and cnt > 0), cnt)
            if n == 6:
                check('T7 zone 6: a team-solved dish is playable, not “Not needed”', await B.locator('#gzb-6 .gp[data-i]:has(.tnote) .z6-skip').count() == 0)
                await B.screenshot(path=str(SHOTS / '13-zone6.png'))
            if n == 5:
                check('T7 zone 5: a team-solved puzzle is a live game, not the frozen view', await B.locator('#gzb-5 .gp[data-i]:has(.tnote) .s5-mount, #gzb-5 .gp[data-i]:has(.tnote) [data-key]').count() > 0)
        await ev(A, "gSolve(8, 0)"); await wait(A, 400); await ev(A, "FIN = null; document.querySelector('#fin').hidden = true; scLock(false)")
        await wait(B, 500)
        check('T7 the team’s last line does not throw B into the ending', await ev(B, "!!S.gp['8-0'] && document.querySelector('#fin').hidden"))
        await ev(B, "setView('g8')"); await wait(B, 600)
        g8 = await B.inner_text('#gzb-8')
        check('T7 B sees Trail complete and the last line to try', 'trail complete' in g8.lower() and 'finished this line. Try it yourself.' in g8, g8[-600:])
        stats = await B.inner_text('#gzb-8 .stats')
        check('T7 ending stats: team and Solved yourself only', 'The Night Shift' in stats and 'Solved yourself' in stats and 'Cleared' not in stats and 'teammates' not in stats, stats)
        await B.locator('#gzb-8 .stats').scroll_into_view_if_needed(); await B.screenshot(path=str(SHOTS / '14-ending-stats.png'))
        await ev(B, "gSolve(8, 0)"); await wait(B, 600)
        check('T7 B’s own last line plays the ending', await ev(B, "S.ty.g8_0 === 1 && !document.querySelector('#fin').hidden"))
        await ev(B, "FIN.i = finPages().length - 1; finShow()"); await wait(B, 300)
        fin = await B.inner_text('#finIn')
        check('T7 last ending page: stats, Solved yourself and the share button', 'Solved yourself' in fin and await B.locator('#finIn [data-act="share"]').count() == 1, fin)
        await B.screenshot(path=str(SHOTS / '15-ending-last-page.png'))
        await B.click('#finIn [data-act="share"]'); await B.wait_for_selector('.shr img', timeout=8000); await wait(B, 300)
        dims = await ev(B, "(() => { const i = document.querySelector('.shr img'); return [i.naturalWidth, i.naturalHeight]; })()")
        check('T7 share makes a 1080 × 1920 picture', dims == [1080, 1920], dims)
        check('T7 the ending stays behind the share view', await ev(B, "!document.querySelector('#fin').hidden"))
        await B.screenshot(path=str(SHOTS / '16-share-preview.png'))
        png = await ev(B, "fetch(document.querySelector('.shr img').src).then(r => r.blob()).then(b => new Promise(res => { const f = new FileReader(); f.onload = () => res(f.result); f.readAsDataURL(b); }))")
        import base64; (SHOTS / '17-share-picture.png').write_bytes(base64.b64decode(png.split(',')[1]))
        await B.click('.shr [data-act="shrclose"]'); await wait(B, 200)
        check('T7 closing the share view returns to the ending', await B.locator('.shr').count() == 0 and await ev(B, "!document.querySelector('#fin').hidden"))
        await ev(B, "FIN = null; document.querySelector('#fin').hidden = true; scLock(false)")
        check('T7 rules refused nothing', not DENIED, DENIED[:2])

        # ---------- T8: reload keeps the team; leave; a seat frees up ----------
        await B.reload(wait_until='domcontentloaded'); await wait(B, 700)
        check('T8 reload keeps the player in the team', await ev(B, "TEAM.player.mode === 'team' && TEAM.player.team === 'The Night Shift'") and not await B.is_visible('#tEntry'))
        await cover(B); await B.click('[data-act="menu"]'); await wait(B, 300)
        tset = await B.inner_text('#tSet')
        check('T8 settings lists the team, code and members', code in tset and 'Mei Ling (leader)' in tset and '4 of 4' in tset and 'Connected' in tset, tset)
        check('T8 no Leave button once a player has solved or cleared', await B.locator('[data-tact="leave"]').count() == 0)
        await B.screenshot(path=str(SHOTS / '13-settings-team.png')); await B.click('#sheetBack [data-act="close"]')
        await cover(D); await D.click('[data-act="menu"]'); await wait(D, 300)
        await D.click('[data-tact="leave"]'); await D.click('[data-tact="leave"]'); await wait(D, 600)
        check('T8 D left: back to solo, seat freed', await ev(D, "TEAM.player.mode") == 'solo' and 'uidD' not in DOCS[code]['data']['members'])
        await D.click('#sheetBack [data-act="close"]')
        await join(E, code, 'Dev'); await E.click('[data-tact="edone"]')
        check('T8 E takes the free seat', 'uidE' in DOCS[code]['data']['members'] and len(DOCS[code]['data']['members']) == 4)
        await D.click('[data-act="menu"]'); await D.click('[data-tact="toteam"]'); await wait(D, 300)
        check('T8 a solo player can open the Team screen later', await D.is_visible('#tEntry') and await D.is_visible('#tePaneTeam') and not await D.is_visible('#teTabSolo'))
        await D.click('[data-tact="eclose"]')

        # ---------- T9: admin passcode and reset ----------
        await B.click('[data-act="menu"]')
        for _ in range(5): await B.click('#sheetTitle')
        await wait(B, 300)
        check('T9 five taps ask for the passcode, admin stays off', await B.is_visible('#tPass') and not await ev(B, "ADM"))
        await B.fill('#tPassIn', 'nope'); await B.click('[data-tact="pass"]'); await wait(B, 300)
        check('T9 wrong passcode refused', 'Wrong passcode' in await B.inner_text('#tPass .fb') and not await ev(B, "ADM"))
        await B.fill('#tPassIn', PASSCODE); await B.click('[data-tact="pass"]'); await wait(B, 400)
        check('T9 right passcode turns admin on and shows Reset', await ev(B, "ADM") and await B.is_visible('#resetBtn'))
        await B.click('#resetBtn'); await B.click('#resetBtn'); await wait(B, 1500)
        await B.wait_for_load_state('domcontentloaded'); await wait(B, 700)
        check('T9 reset wipes this phone only and keeps the team', await ev(B, "!S.ty && TEAM.player.mode === 'team'") and 'p1001' in DOCS[code]['data']['solves'])
        await begin(B); await ev(B, "descend('s0')"); await wait(B, 400)
        check('T9 after reset the team’s pieces come back, open to try', await ev(B, "!!S.pearls[1001] && TEAM.practice('p1001')") and await B.is_visible('.plinth[data-p="1001"] .tnote'), await ev(B, "JSON.stringify({p: !!S.pearls[1001], tc: S.tc, ty: S.ty, view: S.view, st: TEAM.status()})"))
        H = await phone('H'); await H.goto(URL + '#admin', wait_until='domcontentloaded'); await wait(H, 600)
        check('T9 #admin without the passcode stays off', not await ev(H, "ADM") and not await ev(H, "document.documentElement.classList.contains('adm')"))

        # ---------- T9b: dial hatch, connections hatch and the last seal, cleared by a fresh player ----------
        await begin(E)
        extra = {k: {'by': 'uidA', 'at': 1} for k in ['p1006', 'lL1', 'p1007', 'p1008', 'p1009', 'lL2', 'p1010', 'p1011', 'lL3', 'p1012', 'p1013', 'lMETA']}
        DOCS[code]['data']['solves'].update(extra); DOCS[code]['version'] += 1; await notify(code); await wait(E, 400)
        st = await ev(E, "({ locks: Object.keys(S.locks).sort().join(), dial: S.dial.join(''), conn: S.connSolved.length, end: !!S.end, pearls: pearlCount() })")
        check('T9b a fresh player gets all five zones of part 1, in order', st['locks'] == 'L0,L1,L2,L3,META' and st['pearls'] == 13 and st['end'], st)
        check('T9b the dial and the connections grid are left to try', st['dial'] != await ev(E, "LOCKS.L1.a") and st['conn'] == 0, st)
        check('T9b no pearls’ scene pops up', await ev(E, "document.querySelector('#sc').hidden"))
        await ev(E, "descend('s3')"); await wait(E, 400)
        check('T9b the connections hatch shows its tiles and the way down', await E.locator('#conn .tile').count() == 16 and await E.is_visible('#h-L3 .hdone [data-act="go"]'))
        await E.locator('#h-L3').scroll_into_view_if_needed(); await E.screenshot(path=str(SHOTS / '18-conn-to-try.png'))
        await ev(E, "descend('s4')"); await wait(E, 400)
        check('T9b the last seal is open to try, with the way to the gallery', 'broke this seal' in await E.inner_text('#h-META') and await E.is_visible('#h-META .hdone [data-act="toshg"]'))
        await E.fill('.boxes[data-l="META"] input', 'SINGAPOREGLOW'); await E.click('[data-act="try"][data-l="META"]'); await wait(E, 400)
        check('T9b breaking the seal yourself keeps the start and end times', await ev(E, "S.ty.lMETA === 1 && !!S.end"))
        check('T9 after reset B’s own earlier solve comes back as B’s, with no note', await ev(B, "!!S.pearls[1005] && !(S.tc && S.tc.p1005)"))
        check('T9b nothing was sent as E’s own solve', all(v['by'] != 'uidE' for v in DOCS[code]['data']['solves'].values()))

        # ---------- T9c: a second team, normal motion; teams do not see each other ----------
        M = await phone('M', motion='no-preference'); code2 = await create(M, 'Team Two', 'Mina'); await M.click('[data-tact="edone"]')
        N = await phone('N', motion='no-preference'); await join(N, code2, 'Noor'); await N.click('[data-tact="edone"]')
        for pg in (M, N):
            await pg.click('.cv-go'); await wait(pg, 1900); await pg.click('[data-act="begin"]'); await wait(pg, 3200)
        await M.fill('.plinth[data-p="1001"] .ans', 'TOWERS'); await M.click('.plinth[data-p="1001"] [data-act="check"]'); await wait(N, 900)
        check('T9c second team gets its own code and note', code2 != code and 'Mina found this pearl' in await N.inner_text('.plinth[data-p="1001"] .tnote'))
        check('T9c the pearl arrives with animations on', await ev(N, "!!S.pearls[1001]"))
        check('T9c team one’s record has nothing from team two', all(v['by'] in ('uidA', 'uidB') for v in DOCS[code]['data']['solves'].values()) and list(DOCS[code2]['data']['solves']) == ['p1001'])

        # ---------- T12: gallery codes for solo players, one phone per solo code, expiry, offline ----------
        S2 = await phone('S2'); await S2.fill('#teSoloName', 'Sol'); await S2.click('[data-tact="solo"]'); await wait(S2)
        await cover(S2); await ev(S2, "adminSkip(); setView('g1')"); await wait(S2, 400)
        await S2.fill('#gCode', codes[0]); await S2.click('[data-tact="gopen"]'); await wait(S2, 800)
        check('T12 another team’s code is refused for a solo player', 'another team' in await S2.inner_text('#gGate'))
        await S2.fill('#gCode', codes[1]); await S2.click('[data-tact="gopen"]'); await S2.wait_for_function("TEAM.lock.state === 'open'", timeout=8000)
        check('T12 a solo player opens the gallery with a fresh code', DOCS['codes/' + codes[1]]['data']['team'] == '' and DOCS['codes/' + codes[1]]['data']['uids'] == ['uidS2'])
        await S2.context.add_init_script("window.__fbOffline = true;")
        await S2.reload(wait_until='domcontentloaded'); await wait(S2, 1000); await cover(S2)
        await ev(S2, "setView('g2')"); await wait(S2, 500)
        check('T12 the gallery opens again offline, from this phone’s saved key', await ev(S2, "TEAM.lock.state") == 'open' and await S2.locator('#gzb-2 .gp').count() > 0)
        S3 = await phone('S3'); await S3.fill('#teSoloName', 'Tri'); await S3.click('[data-tact="solo"]'); await wait(S3)
        await cover(S3); await ev(S3, "adminSkip(); setView('g1')"); await wait(S3, 400)
        await S3.fill('#gCode', codes[1]); await S3.click('[data-tact="gopen"]'); await wait(S3, 800)
        check('T12 a solo code works on one phone only', 'another phone' in await S3.inner_text('#gGate'))
        DOCS['codes/' + codes[2]]['data'].update({'team': '', 'first': now() - 31 * DAY, 'uids': ['uidX']})
        await S3.fill('#gCode', codes[2]); await S3.click('[data-tact="gopen"]'); await wait(S3, 800)
        check('T12 an expired code is refused with its date', 'ran out on' in await S3.inner_text('#gGate'))
        await S3.screenshot(path=str(SHOTS / '21-gate-expired-code.png'))
        await S2.evaluate("(() => { const c = JSON.parse(localStorage.getItem('odyssea-gallery-v1')); c.until = Date.now() - 1000; localStorage.setItem('odyssea-gallery-v1', JSON.stringify(c)); })()")
        await S2.reload(wait_until='domcontentloaded'); await wait(S2, 900); await cover(S2); await ev(S2, "setView('g1')"); await wait(S2, 400)
        check('T12 when the saved code runs out, the gate says so', await ev(S2, "TEAM.lock.state") == 'locked' and 'ran out on' in await S2.inner_text('#gGate'))
        check('T12 a phone with no running code cannot read the key; a team phone can', not can_get('uidS3', 'vault/gallery') and can_get('uidA', 'vault/gallery'))

        # ---------- T10: the real Firebase bundle with no network ----------
        R = await phone('R', fake=False)
        await R.click('#teTabTeam'); await R.fill('#teTeamName', 'Net Test'); await R.fill('#teLeadName', 'Tester'); await R.click('[data-tact="create"]')
        await R.wait_for_function("!document.querySelector('[data-tact=create]').disabled", timeout=40000)
        msg = await R.inner_text('#teFb')
        check('T10 real bundle loads and fails politely with no network', 'Could not reach the team server' in msg and any('odyssea-team.js' in u for u in requested['R']), msg)
        await R.screenshot(path=str(SHOTS / '14-entry-offline.png'))
        await R.click('#teTabSolo'); await R.fill('#teSoloName', 'Tester'); await R.click('[data-tact="solo"]'); await wait(R)
        check('T10 solo still works after that', await ev(R, "TEAM.player.mode") == 'solo')

        # ---------- T11: the rules against hostile writes ----------
        base = copy.deepcopy(DOCS[code]['data']); mk = lambda **kw: {'op': 'update', 'id': code, 'data': kw}
        hostile = [
            ('outsider adds a solve', 'uidX', mk(**{'solves.zz': {'by': 'uidX'}})),
            ('member rewrites a teammate’s solve', 'uidB', mk(**{'solves.p1001': {'by': 'uidB'}})),
            ('member deletes a solve', 'uidB', mk(**{'solves.p1001': {'__del': 1}})),
            ('member removes a teammate', 'uidB', mk(**{'members.uidA': {'__del': 1}})),
            ('member renames the team', 'uidB', mk(name='Hacked')),
            ('fifth player joins', 'uidX', mk(**{'members.uidX': {'name': 'X'}})),
            ('joiner adds two people', 'uidX', mk(**{'members.uidX': {'name': 'X'}, 'members.uidY': {'name': 'Y'}})),
            ('member takes the lead', 'uidB', mk(leader='uidB')),
            ('stranger deletes the team', 'uidX', {'op': 'delete', 'id': code}),
            ('member deletes a team with solves', 'uidA', {'op': 'delete', 'id': code}),
            ('create with someone else as leader', 'uidX', {'op': 'set', 'id': 'TIGER-1234', 'data': {'name': 'T', 'leader': 'uidA', 'members': {'uidX': {'name': 'X'}}, 'solves': {}}}),
            ('create with a head start', 'uidX', {'op': 'set', 'id': 'TIGER-1234', 'data': {'name': 'T', 'leader': 'uidX', 'members': {'uidX': {'name': 'X'}}, 'solves': {'p1001': {'by': 'uidX'}}}}),
            ('player makes a gallery code', 'uidB', {'op': 'set', 'id': 'codes/QQQQ-QQQQ', 'data': {'made': {'__st': 1}, 'by': 'uidB'}}),
            ('player writes a pass for a code they are not on', 'uidB', {'op': 'set', 'id': 'passes/uidB', 'data': {'code': codes[1]}}),
            ('player sets the gallery key', 'uidB', {'op': 'set', 'id': 'vault/gallery', 'data': {'k': 'x'}}),
            ('player adds themselves to a solo code', 'uidB', {'op': 'update', 'id': 'codes/' + codes[1], 'data': {'uids': ['uidS2', 'uidB']}}),
            ('stranger adds themselves to a team code', 'uidX', {'op': 'update', 'id': 'codes/' + codes[0], 'data': {'uids': DOCS['codes/' + codes[0]]['data']['uids'] + ['uidX']}}),
            ('member points the team at someone else’s code', 'uidB', mk(**{'pass': codes[1]})),
            ('create with a bad code', 'uidX', {'op': 'set', 'id': 'x', 'data': {'name': 'T', 'leader': 'uidX', 'members': {'uidX': {'name': 'X'}}, 'solves': {}}}),
        ]
        for nm, uid, w in hostile: check('T11 refused: ' + nm, write(uid, w) == 'permission-denied')
        check('T11 team unchanged by the hostile writes', DOCS[code]['data'] == base)

        errors['R'] = [e for e in errors['R'] if 'identitytoolkit.googleapis.com' not in e and 'net::ERR' not in e]   # the blocked sign-in call is expected here
        for k, v in errors.items(): check(f'no page errors on phone {k}', not v, v[:3])
        await br.close()
    bad = [n for n, ok in RESULTS if not ok]
    print(f'\n{len(RESULTS) - len(bad)} of {len(RESULTS)} checks passed' + (('; FAILED: ' + '; '.join(bad)) if bad else ''))

asyncio.run(main())
