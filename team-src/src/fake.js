// Test double for Firestore. The documents and the rules model live in the test
// script (Python); this file only speaks to it through window.__fb(op, args).
import { createBackend } from './core.js';
const ST = { __st: 1 }, DEL = { __del: 1 };
export function connect() {
  const uid = window.__FAKE_UID__;
  const err = code => Object.assign(new Error(code), { code });
  const call = async (op, args) => {
    if (window.__fbOffline) throw err('unavailable');
    const r = await window.__fb(op, Object.assign({ uid }, args));
    if (r && r.error) throw err(r.error);
    return r;
  };
  const fs = {
    doc: (coll, id) => ({ coll, id }),
    serverTimestamp: () => ST,
    deleteField: () => DEL,
    async runTransaction(fn) {
      for (let attempt = 0; attempt < 5; attempt++) {
        const reads = {}, writes = [];
        const tx = {
          async get(r) { const g = await call('get', { id: r.id }); reads[r.id] = g.version;
            return { exists: () => g.data != null, data: () => g.data }; },
          set(r, data) { writes.push({ op: 'set', id: r.id, data }); },
          update(r, data) { writes.push({ op: 'update', id: r.id, data }); },
          delete(r) { writes.push({ op: 'delete', id: r.id }); },
        };
        const out = await fn(tx);
        const c = await call('commit', { reads, writes });
        if (c.retry) continue;
        return out;
      }
      throw err('aborted');
    },
    onSnapshot(r, next, onErr) {
      const sub = Math.random().toString(36).slice(2);
      (window.__fbSubs = window.__fbSubs || {})[sub] = { id: r.id, next, onErr };
      call('listen', { id: r.id, sub }).then(g => { if (window.__fbSubs[sub]) next(g.data); }, e => onErr(e));
      return () => { delete window.__fbSubs[sub]; };
    },
  };
  window.__fbNotify = (id, data) => { if (window.__fbOffline) return;
    Object.values(window.__fbSubs || {}).forEach(s => { if (s.id === id) s.next(data); }); };
  return createBackend({ getUid: async () => { if (window.__fbOffline) throw err('unavailable'); return uid; }, fs });
}
