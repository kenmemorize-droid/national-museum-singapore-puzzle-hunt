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

export class TeamError extends Error {
  constructor(code, raw) { super(code); this.name = 'TeamError'; this.code = code; this.raw = raw || code; }
}
const MAP = { 'permission-denied': 'denied', 'unavailable': 'offline', 'deadline-exceeded': 'offline',
  'auth/network-request-failed': 'offline', 'auth/operation-not-allowed': 'anon_off',
  'auth/admin-restricted-operation': 'anon_off', 'auth/unauthorized-domain': 'bad_domain' };
export const toTeamError = e => e instanceof TeamError ? e
  : new TeamError(MAP[e && e.code] || 'failed', (e && (e.code || e.message)) || 'unknown');

const ms = v => v && typeof v.toMillis === 'function' ? v.toMillis() : typeof v === 'number' ? v : Number.MAX_SAFE_INTEGER;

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
  return { code, team: d.name, leader: d.leader, members, solves };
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

    // Live team state. cb(state) on every change, cb(null) if the team is gone, cb(undefined, code) on an error.
    listen: (code, cb) => fs.onSnapshot(ref(code),
      d => cb(d ? shape(code, d) : null),
      e => cb(undefined, toTeamError(e).code)),
  };
}
