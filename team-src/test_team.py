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

def resolve(v):
    if isinstance(v, dict):
        if v.get('__st') == 1: return int(time.time() * 1000)
        return {k: resolve(x) for k, x in v.items()}
    return v
def apply_update(before, data):
    after = copy.deepcopy(before)
    for path, v in data.items():
        parts = path.split('.'); d = after
        for p in parts[:-1]: d = d.setdefault(p, {})
        if isinstance(v, dict) and v.get('__del') == 1: d.pop(parts[-1], None)
        else: d[parts[-1]] = resolve(v)
    return after
def write(uid, w):
    """Apply one write if the rules allow it. Returns an error string or None."""
    cur = DOCS.get(w['id']); before = cur['data'] if cur else None
    if w['op'] == 'set':
        after = resolve(w['data'])
        ok = rule_create(uid, w['id'], after) if before is None else False
    elif w['op'] == 'update':
        if before is None: return 'not-found'
        after = apply_update(before, w['data']); ok = rule_update(uid, before, after)
    else:
        if before is None: return None
        after = None; ok = rule_delete(uid, before)
    if not ok: DENIED.append((uid, w)); return 'permission-denied'
    if after is None: DOCS.pop(w['id'], None)
    else: DOCS[w['id']] = {'data': after, 'version': (cur['version'] + 1) if cur else 1}
    return None
async def notify(doc_id):
    data = DOCS[doc_id]['data'] if doc_id in DOCS else None
    for pg, i in list(SUBS):
        if i == doc_id and not pg.is_closed():
            try: await pg.evaluate("([i, d]) => window.__fbNotify && window.__fbNotify(i, d)", [doc_id, data])
            except Exception: pass
async def fb(source, op, a):
    uid = a.get('uid')
    if op == 'get':
        if uid is None: return {'error': 'permission-denied'}
        d = DOCS.get(a['id']); return {'data': d['data'] if d else None, 'version': d['version'] if d else 0}
    if op == 'listen':
        if uid is None: return {'error': 'permission-denied'}
        SUBS.append((source['page'], a['id'])); d = DOCS.get(a['id']); return {'data': d['data'] if d else None}
    if op == 'commit':
        for i, v in a['reads'].items():
            if (DOCS[i]['version'] if i in DOCS else 0) != v: return {'retry': True}
        changed = []
        for w in a['writes']:
            e = write(uid, w)
            if e: return {'error': e}
            changed.append(w['id'])
        for i in changed: asyncio.get_event_loop().create_task(notify(i))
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
        row = lambda pg, k: pg.locator(f'.tclr[data-tk="{k}"]')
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
        check('T0 solo makes no team rows and loads no team code', await s.locator('.tclr, .tbar').count() == 0 and not any('team.js' in u for u in requested['S']))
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

        # ---------- T4: solve on A, Clear it on B ----------
        await begin(A); await begin(B)
        await A.fill('.plinth[data-p="1001"] .ans', 'TOWERS'); await A.click('.plinth[data-p="1001"] [data-act="check"]'); await wait(A, 400)
        check('T4 A’s solve reaches the store', DOCS[code]['data']['solves'].get('p1001', {}).get('by') == 'uidA')
        await wait(B, 300)
        check('T4 B sees “Solved by Mei Ling (The Night Shift)”', await row(B, 'p1001').is_visible() and 'Solved by Mei Ling (The Night Shift).' in await row(B, 'p1001').inner_text())
        check('T4 A sees no row on its own solve', await row(A, 'p1001').count() == 0)
        await row(B, 'p1001').scroll_into_view_if_needed(); await B.screenshot(path=str(SHOTS / '06-clear-row-panel.png'))
        await row(B, 'p1001').locator('button').click(); await wait(B, 300)
        check('T4 Clear it gives B the pearl', await ev(B, "!!S.pearls[1001] && S.tc.p1001 === 'Mei Ling'"))
        check('T4 the cleared panel shows its answer', await B.is_visible('.plinth[data-p="1001"] .got') and 'TOWERS' in (await B.inner_text('.plinth[data-p="1001"] .got')).replace('\n', ''))
        check('T4 clearing is not sent as B’s solve', DOCS[code]['data']['solves']['p1001']['by'] == 'uidA' and await ev(B, "TEAM.status().queued.length") == 0)

        # ---------- T5: clear-all bar on a stage ----------
        await ev(A, "solvePanel(1002); solvePanel(1003); solveLock('L0')"); await wait(B, 500)
        check('T5 hatch row waits until B has the zone’s pearls', await row(B, 'lL0').count() == 0 and await row(B, 'p1002').is_visible())
        bar = B.locator('#stage-0 .tbar')
        check('T5 bar counts 3 for the zone', await bar.is_visible() and 'solved 3 here' in await bar.inner_text())
        await bar.scroll_into_view_if_needed(); await B.screenshot(path=str(SHOTS / '07-clear-all-bar.png'))
        await bar.locator('button').click(); await wait(B, 400)
        check('T5 Clear them all: pearls then the hatch, in order', await ev(B, "!!S.pearls[1002] && !!S.pearls[1003] && !!S.locks.L0 && Object.keys(S.tc).length === 4"))
        check('T5 bar and rows are gone afterwards', await B.locator('#stage-0 .tbar, #stage-0 .tclr').count() == 0)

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
        check('T6 A now sees Alex’s solve', 'Solved by Alex' in await row(A, 'p1005').inner_text())
        check('T6 no write was refused by the rules so far', not DENIED, DENIED[:2])

        # ---------- T7: gallery ----------
        for pg in (A, B, C):
            await cover(pg); await ev(pg, "adminSkip(); setView('g1')"); await wait(pg, 500)
            await ev(pg, "document.querySelector('#zt') && !document.querySelector('#zt').hidden && closeTalk()")
        check('T7 admin shortcuts are not sent to the team', 'lMETA' not in DOCS[code]['data']['solves'] and 'p1013' not in DOCS[code]['data']['solves'])
        await ev(A, "gSolve(1, 0)"); await wait(B, 500)
        check('T7 B sees the row on a gallery puzzle', await row(B, 'g1_0').is_visible())
        await row(B, 'g1_0').scroll_into_view_if_needed(); await B.screenshot(path=str(SHOTS / '09-clear-row-gallery.png'))
        await row(B, 'g1_0').locator('button').click(); await wait(B, 500)
        check('T7 clearing a gallery puzzle marks it done', await ev(B, "!!S.gp['1-0']") and await B.locator('.gp.done[data-n="1"][data-i="0"]').count() == 1)
        await ev(A, "gSolve(1, 1); gSolve(1, 2); artFound(1); closeFound && closeFound()"); await wait(B, 600)
        check('T7 artefact row waits for B’s own puzzles', await row(B, 'a1').count() == 0)
        zb = B.locator('#gzb-1 .tbar')
        check('T7 zone bar counts 3', await zb.is_visible() and 'solved 3 here' in await zb.inner_text())
        await zb.locator('button').click(); await wait(B, 700)
        check('T7 zone clear-all: puzzles then the artefact', await ev(B, "!!S.gp['1-1'] && !!S.gp['1-2'] && !!S.art[1]"))
        check('T7 the found moment plays for B', await ev(B, "!document.querySelector('#fd').hidden || !!document.querySelector('#fd.land, #fd.going') || FD !== null"))
        await B.screenshot(path=str(SHOTS / '10-artefact-found.png'))
        await ev(B, "typeof closeFound === 'function' && FD && closeFound()"); await wait(B, 300)

        # zone 4: clear-all must not start Wrath's take-over; a single clear of puzzle 1 does
        await ev(A, "gSolve(4, 0); gSolve(4, 1); gSolve(4, 2)"); await wait(A, 1500)
        await ev(A, "document.querySelector('.g4-wr') && document.querySelector('.g4-wr').remove(); scLock(false)")
        await ev(B, "setView('g4')"); await wait(B, 500); await ev(B, "!document.querySelector('#zt').hidden && closeTalk()")
        check('T7 zone 4: shut puzzles carry no row', await row(B, 'g4_1').count() == 0 and await row(B, 'g4_0').is_visible())
        await B.locator('#gzb-4 .tbar button').click(); await wait(B, 1500)
        check('T7 zone 4 clear-all skips Wrath’s take-over', await ev(B, "!!S.gp['4-0'] && !!S.gp['4-1'] && !!S.gp['4-2'] && !document.querySelector('.g4-wr')"))
        await ev(C, "setView('g4')"); await wait(C, 500); await ev(C, "!document.querySelector('#zt').hidden && closeTalk()")
        await row(C, 'g4_0').locator('button').click(); await wait(C, 1500)
        check('T7 zone 4 single clear still brings Wrath', await ev(C, "!!document.querySelector('.g4-wr')"))
        await ev(C, "document.querySelector('.g4-wr').remove(); scLock(false)")

        # zones 5, 6, 7 (live-node puzzles and the Gluttony tabs) and the conclusion
        await ev(A, "for (const n of [2,3,5,6,7]) { zoneP(n).forEach((p, i) => gSolve(n, i)); } for (const n of [2,3,4,5,6,7]) { artFound(n); closeFound(); }"); await wait(A, 800)
        for n in (5, 6, 7):
            await ev(B, f"setView('g{n}')"); await wait(B, 500); await ev(B, "!document.querySelector('#zt').hidden && closeTalk()")
            if n == 6: await B.screenshot(path=str(SHOTS / '11-zone6-bar.png'))
            await B.locator(f'#gzb-{n} .tbar button').click(); await wait(B, 700)
            await ev(B, "FD && closeFound()"); await wait(B, 200)
            check(f'T7 zone {n} clears through to its artefact', await ev(B, f"!!S.art[{n}]"))
        for n in (2, 3, 4):
            await ev(B, f"setView('g{n}')"); await wait(B, 400); await ev(B, "!document.querySelector('#zt').hidden && closeTalk()")
            if await B.locator(f'#gzb-{n} .tbar').count(): await B.locator(f'#gzb-{n} .tbar button').click()
            else: await B.locator(f'#gzb-{n} .tclr button').first.click()
            await wait(B, 600); await ev(B, "FD && closeFound()"); await wait(B, 200)
        check('T7 B holds all seven artefacts', await ev(B, "artCount()") == 7)
        await ev(A, "gSolve(8, 0)"); await wait(A, 400); await ev(A, "FIN = null; document.querySelector('#fin').hidden = true; scLock(false)")
        await ev(B, "setView('g8')"); await wait(B, 600)
        check('T7 the last line can be cleared', await row(B, 'g8_0').is_visible())
        await row(B, 'g8_0').locator('button').click(); await wait(B, 600)
        check('T7 clearing the last line plays the ending', await ev(B, "!!S.gp['8-0'] && !document.querySelector('#fin').hidden"))
        await ev(B, "FIN = null; document.querySelector('#fin').hidden = true; scLock(false); renderZone(8)"); await wait(B, 300)
        stats = await B.inner_text('#gzb-8 .stats')
        check('T7 ending stats name the team and the cleared count', 'The Night Shift' in stats and 'Cleared from team' in stats, stats)
        await B.locator('#gzb-8 .stats').scroll_into_view_if_needed(); await B.screenshot(path=str(SHOTS / '12-ending-stats.png'))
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
        check('T9 reset wipes this phone only and keeps the team', await ev(B, "Object.keys(S.pearls).length === 0 && !S.tc && TEAM.player.mode === 'team'") and 'p1001' in DOCS[code]['data']['solves'])
        await begin(B); await wait(B, 400)
        check('T9 after reset the team’s solves are offered again', await row(B, 'p1001').is_visible())
        H = await phone('H'); await H.goto(URL + '#admin', wait_until='domcontentloaded'); await wait(H, 600)
        check('T9 #admin without the passcode stays off', not await ev(H, "ADM") and not await ev(H, "document.documentElement.classList.contains('adm')"))

        # ---------- T9b: dial hatch, connections hatch and the last seal, cleared by a fresh player ----------
        await begin(E)
        extra = {k: {'by': 'uidA', 'at': 1} for k in ['p1006', 'lL1', 'p1007', 'p1008', 'p1009', 'lL2', 'p1010', 'p1011', 'lL3', 'p1012', 'p1013', 'lMETA']}
        DOCS[code]['data']['solves'].update(extra); DOCS[code]['version'] += 1; await notify(code); await wait(E, 400)
        for i in range(5):
            await ev(E, f"S.view !== 's{i}' && descend('s{i}')"); await wait(E, 300)
            await E.locator(f'#stage-{i} .tbar button').click(); await wait(E, 500)
        st = await ev(E, "({ locks: Object.keys(S.locks).sort().join(), dial: S.dial.join(''), conn: S.connSolved.length, end: !!S.end, pearls: pearlCount() })")
        check('T9b a fresh player clears all five zones of part 1 in order', st['locks'] == 'L0,L1,L2,L3,META' and st['pearls'] == 13 and st['end'], st)
        check('T9b the dial and the connections grid show as solved', st['dial'] == await ev(E, "LOCKS.L1.a") and st['conn'] == 4, st)
        check('T9b clearing the last seal plays the pearls’ scene', await ev(E, "!document.querySelector('#sc').hidden"))
        await ev(E, "scFinish()"); await wait(E, 400)
        check('T9b nothing was sent as E’s own solve', all(v['by'] != 'uidE' for v in DOCS[code]['data']['solves'].values()))

        # ---------- T9c: a second team, normal motion; teams do not see each other ----------
        M = await phone('M', motion='no-preference'); code2 = await create(M, 'Team Two', 'Mina'); await M.click('[data-tact="edone"]')
        N = await phone('N', motion='no-preference'); await join(N, code2, 'Noor'); await N.click('[data-tact="edone"]')
        for pg in (M, N):
            await pg.click('.cv-go'); await wait(pg, 1900); await pg.click('[data-act="begin"]'); await wait(pg, 3200)
        await M.fill('.plinth[data-p="1001"] .ans', 'TOWERS'); await M.click('.plinth[data-p="1001"] [data-act="check"]'); await wait(N, 900)
        check('T9c second team gets its own code and row', code2 != code and 'Solved by Mina (Team Two).' in await row(N, 'p1001').inner_text())
        await row(N, 'p1001').locator('button').click(); await wait(N, 1200)
        check('T9c clear works with animations on', await ev(N, "!!S.pearls[1001]"))
        check('T9c team one’s record has nothing from team two', all(v['by'] in ('uidA', 'uidB') for v in DOCS[code]['data']['solves'].values()) and list(DOCS[code2]['data']['solves']) == ['p1001'])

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
