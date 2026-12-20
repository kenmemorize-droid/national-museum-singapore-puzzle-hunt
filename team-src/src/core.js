// Singapore Odyssea: team backend. The same code runs against Firestore (real.js)
// and against the test double (fake.js); `fs` is the small Firestore surface it needs.
export const WORDS = ['TURTLE', 'PEARL', 'CORAL', 'ANCHOR', 'LANTERN', 'COMPASS', 'ISLAND', 'VOYAGE',
  'ORCHID', 'MERLION', 'RIVER', 'TIGER', 'SPICE', 'OCEAN', 'SHELL', 'TIDE'];
export const MAX_MEMBERS = 4;

export const clean = (s, max) => String(s == null ? '' : s).replace(/\s+/g, ' ').trim().slice(0, max).trim();
export const normCode = s => {
  const m = String(s == null ? '' : s).toUpperCase().replace(/[^A-Z0-9]/g, '').match(/^([A-Z]{3,8})([0-9]{4})$/);
  return m ? m[1] + '-' + m[2] : '';
};
const KEY_OK = /^[A-Za-z0-9_]{1,24}$/;

// Gallery codes (20 Dec 2026): XXXX-XXXX from 32 letters and digits that cannot be misread (no 0, O, 1, I).
export const PASS_ABC = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
export const PASS_DAYS = 30, DAY_MS = 864e5;
export const normPass = s => {
  const t = String(s == null ? '' : s).toUpperCase().replace(/[^A-Z0-9]/g, '').replace(/O/g, '0').replace(/I/g, '1');
  return /^[A-HJ-NP-Z2-9]{8}$/.test(t) ? t.slice(0, 4) + '-' + t.slice(4) : '';
};
export const newPass = () => { let t = ''; const r = new Uint32Array(8); crypto.getRandomValues(r);
  r.forEach(x => { t += PASS_ABC[x % 32]; }); return t.slice(0, 4) + '-' + t.slice(4); };

export class TeamError extends Error {
  constructor(code, raw) { super(code); this.name = 'TeamError'; this.code = code; this.raw = raw || code; }
}
const MAP = { 'permission-denied': 'denied', 'unavailable': 'offline', 'deadline-exceeded': 'offline',
  'auth/network-request-failed': 'offline', 'auth/operation-not-allowed': 'anon_off',
  'auth/admin-restricted-operation': 'anon_off', 'auth/unauthorized-domain': 'bad_domain' };
export const toTeamError = e => e instanceof TeamError ? e
  : new TeamError(MAP[e && e.code] || 'failed', (e && (e.code || e.message)) || 'unknown');

const ms = v => v && typeof v.toMillis === 'function' ? v.toMillis() : typeof v === 'number' ? v : Number.MAX_SAFE_INTEGER;
export const untilOf = d => d && d.first != null && ms(d.first) < Number.MAX_SAFE_INTEGER ? ms(d.first) + PASS_DAYS * DAY_MS : 0;

// Firestore document -> what the page uses.
export function shape(code, d) {
  const mem = d.members || {};
  const members = Object.keys(mem).sort((a, b) => ms(mem[a].at) - ms(mem[b].at) || (a < b ? -1 : 1))
    .map(uid => ({ uid, name: mem[uid].name, leader: uid === d.leader }));
  const solves = {};
  Object.keys(d.solves || {}).forEach(k => {
    const by = d.solves[k] && d.solves[k].by;
    solves[k] = { uid: by, name: mem[by] ? mem[by].name : 'a former teammate' };
  });
  return { code, team: d.name, leader: d.leader, members, solves, pass: d.pass || '' };
}

export function createBackend({ getUid, fs }) {
  const ref = code => fs.doc('teams', code);
  const read = async (tx, r) => { const s = await tx.get(r); return s.exists() ? s.data() : null; };
  const run = async fn => { try { return await fn(await getUid()); } catch (e) { throw toTeamError(e); } };

  return {
    init: () => run(uid => uid),

    // The leader makes a team and gets its code.
    create: (teamName, playerName) => run(async uid => {
      const team = clean(teamName, 30), player = clean(playerName, 20);
      if (!team) throw new TeamError('team_name_required');
      if (!player) throw new TeamError('player_name_required');
      for (let tries = 0; tries < 8; tries++) {
        const code = WORDS[Math.floor(Math.random() * WORDS.length)] + '-' + (1000 + Math.floor(Math.random() * 9000));
        const made = await fs.runTransaction(async tx => {
          if (await read(tx, ref(code))) return false;          // code in use, draw another
          tx.set(ref(code), { name: team, leader: uid, created: fs.serverTimestamp(),
            members: { [uid]: { name: player, at: fs.serverTimestamp() } }, solves: {} });
          return true;
        });
        if (made) return { code, team, player, uid };
      }
      throw new TeamError('failed', 'no free code');
    }),

    // A teammate joins with the code. Joining again from the same phone is allowed.
    join: (codeIn, playerName) => run(async uid => {
      const code = normCode(codeIn), player = clean(playerName, 20);
      if (!player) throw new TeamError('player_name_required');
      if (!code) throw new TeamError('bad_code');
      return fs.runTransaction(async tx => {
        const d = await read(tx, ref(code));
        if (!d) throw new TeamError('team_not_found');
        const mem = d.members || {};
        if (mem[uid]) return { code, team: d.name, player: mem[uid].name, uid, rejoined: true };
        if (Object.keys(mem).length >= MAX_MEMBERS) throw new TeamError('team_full');
        if (Object.keys(mem).some(k => String(mem[k].name).toLowerCase() === player.toLowerCase())) throw new TeamError('name_taken');
        tx.update(ref(code), { ['members.' + uid]: { name: player, at: fs.serverTimestamp() } });
        return { code, team: d.name, player, uid };
      });
    }),

    // Add solved items. Items a teammate already has are left alone, so the first solver keeps the credit.
    push: (code, keys) => run(async uid => fs.runTransaction(async tx => {
      const d = await read(tx, ref(code));
      if (!d) throw new TeamError('team_not_found');
      if (!(d.members || {})[uid]) throw new TeamError('not_member');
      const add = Array.from(new Set(keys)).filter(k => KEY_OK.test(k) && !(d.solves || {})[k]);
      if (add.length) {
        const up = {};
        add.forEach(k => { up['solves.' + k] = { by: uid, at: fs.serverTimestamp() }; });
        tx.update(ref(code), up);
      }
      return add;
    })),

    // Leave. The lead passes on; the last player out of an unused team removes it.
    leave: code => run(async uid => fs.runTransaction(async tx => {
      const d = await read(tx, ref(code));
      if (!d || !(d.members || {})[uid]) return { left: true };
      const others = shape(code, d).members.filter(m => m.uid !== uid);
      if (!others.length && !Object.keys(d.solves || {}).length) { tx.delete(ref(code)); return { left: true }; }
      const up = { ['members.' + uid]: fs.deleteField() };
      if (d.leader === uid && others.length) up.leader = others[0].uid;
      tx.update(ref(code), up);
      return { left: true };
    })),

    // Gallery code: the first use ties it to this team (or to this phone alone, for a solo player) and starts its
    // 30 days; up to 4 phones of that team may use it. Writes passes/{uid} (and the team's pass) in the same commit.
    redeem: (codeIn, team) => run(async uid => {
      const c = normPass(codeIn);
      if (!c) throw new TeamError('pass_bad');
      const cref = fs.doc('codes', c), T = team || '';
      await fs.runTransaction(async tx => {
        const d = await read(tx, cref);
        if (!d) throw new TeamError('pass_not_found');
        let t = null;
        if (T) { t = await read(tx, ref(T)); if (!t || !(t.members || {})[uid]) throw new TeamError('not_member'); }
        if (d.first == null) tx.update(cref, { team: T, first: fs.serverTimestamp(), uids: [uid] });
        else {
          if (Date.now() > untilOf(d)) throw new TeamError('pass_expired', String(untilOf(d)));
          if ((d.team || '') !== T) throw new TeamError(d.team ? 'pass_other_team' : 'pass_used');
          const uids = d.uids || [];
          if (!uids.includes(uid)) {
            if (uids.length >= (T ? MAX_MEMBERS : 1)) throw new TeamError(T ? 'pass_full' : 'pass_used');
            tx.update(cref, { uids: uids.concat([uid]) });
          }
        }
        tx.set(fs.doc('passes', uid), { code: c });
        if (T && t.pass !== c) tx.update(ref(T), { pass: c });
      });
      const d = await fs.get(cref);
      return { code: c, until: untilOf(d), team: (d && d.team) || '' };
    }),

    // The gallery's key, for a phone whose code is still running (Firebase refuses it otherwise).
    galleryKey: () => run(async () => {
      const d = await fs.get(fs.doc('vault', 'gallery'));
      if (!d || !d.k) throw new TeamError('no_key');
      return d.k;
    }),

    // Live team state. cb(state) on every change, cb(null) if the team is gone, cb(undefined, code) on an error.
    listen: (code, cb) => fs.onSnapshot(ref(code),
      d => cb(d ? shape(code, d) : null),
      e => cb(undefined, toTeamError(e).code)),
  };
}

// The owner's screen: sign in with Google (a second Firebase app, so this phone's player is left alone),
// make gallery codes, see who used them, set the gallery's key. Firebase allows it only for uids listed in admins/.
export function createAdmin({ getUid, fs, signOut }) {
  const run = async fn => { try { return await fn(await getUid()); } catch (e) { throw toTeamError(e); } };
  return {
    who: () => run(async uid => ({ uid, admin: !!(await fs.get(fs.doc('admins', uid)).catch(() => null)) })),
    make: (n, note) => run(async uid => {
      const out = [], want = Math.max(1, Math.min(50, n | 0)), memo = clean(note, 40);
      for (let tries = 0; out.length < want && tries < want * 3; tries++) {
        const c = newPass();
        const ok = await fs.runTransaction(async tx => {
          const s = await tx.get(fs.doc('codes', c)); if (s.exists()) return false;
          tx.set(fs.doc('codes', c), Object.assign({ made: fs.serverTimestamp(), by: uid }, memo ? { note: memo } : {})); return true;
        });
        if (ok) out.push(c);
      }
      return out;
    }),
    list: () => run(async () => (await fs.list('codes')).map(r => ({ code: r.id, note: r.data.note || '', made: ms(r.data.made),
      team: r.data.team, first: r.data.first == null ? 0 : ms(r.data.first), until: untilOf(r.data), phones: (r.data.uids || []).length }))
      .sort((a, b) => b.made - a.made || (a.code < b.code ? -1 : 1))),
    teamName: code => run(async () => { const d = await fs.get(fs.doc('teams', code)).catch(() => null); return d ? d.name : ''; }),
    getKey: () => run(async () => { const d = await fs.get(fs.doc('vault', 'gallery')); return (d && d.k) || ''; }),
    setKey: k => run(async () => { await fs.set(fs.doc('vault', 'gallery'), { k: String(k).trim() }); return true; }),
    signOut: () => signOut && signOut(),
  };
}
