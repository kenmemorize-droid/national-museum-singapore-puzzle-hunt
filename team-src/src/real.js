// Built into odyssea-team.js, which the trail loads only when a player chooses Team, opens the History Gallery,
// or (in admin mode) opens the gallery codes screen.
import { initializeApp } from 'firebase/app';
import { initializeAuth, indexedDBLocalPersistence, browserLocalPersistence, inMemoryPersistence, signInAnonymously,
  GoogleAuthProvider, signInWithPopup, signInWithRedirect, getRedirectResult, browserPopupRedirectResolver, signOut } from 'firebase/auth';
import { getFirestore, doc, getDoc, setDoc, collection, getDocs, runTransaction, onSnapshot, serverTimestamp, deleteField } from 'firebase/firestore';
import { createBackend, createAdmin } from './core.js';

function surface(db) {
  return {
    doc: (coll, id) => doc(db, coll, id),
    get: async r => { const s = await getDoc(r); return s.exists() ? s.data() : null; },
    set: (r, data) => setDoc(r, data),
    list: async coll => (await getDocs(collection(db, coll))).docs.map(d => ({ id: d.id, data: d.data() })),
    runTransaction: fn => runTransaction(db, fn),
    onSnapshot: (r, next, err) => onSnapshot(r, s => next(s.exists() ? s.data() : null), err),
    serverTimestamp, deleteField,
  };
}

export function connect(config) {
  const app = initializeApp(config);
  const auth = initializeAuth(app, { persistence: [indexedDBLocalPersistence, browserLocalPersistence, inMemoryPersistence] });
  const db = getFirestore(app);
  let uidP = null;
  const getUid = () => uidP || (uidP = (async () => {
    await auth.authStateReady();
    const user = auth.currentUser || (await signInAnonymously(auth)).user;
    return user.uid;
  })().catch(e => { uidP = null; throw e; }));
  return createBackend({ getUid, fs: surface(db) });
}

// The owner's screen. A second app, so signing in with Google does not replace this phone's anonymous player.
let ADMIN = null;
export function connectAdmin(config) {
  if (ADMIN) return ADMIN;
  const app = initializeApp(config, 'odyssea-admin');
  const auth = initializeAuth(app, { persistence: [indexedDBLocalPersistence, browserLocalPersistence], popupRedirectResolver: browserPopupRedirectResolver });
  const db = getFirestore(app);
  const getUid = async () => {
    await auth.authStateReady();
    if (auth.currentUser) return auth.currentUser.uid;
    const r = await getRedirectResult(auth).catch(() => null);
    if (r && r.user) return r.user.uid;
    const p = new GoogleAuthProvider();
    try { return (await signInWithPopup(auth, p)).user.uid; }
    catch (e) { if (e && (e.code === 'auth/popup-blocked' || e.code === 'auth/operation-not-supported-in-this-environment')) { await signInWithRedirect(auth, p); } throw e; }
  };
  return (ADMIN = createAdmin({ getUid, fs: surface(db), signOut: () => signOut(auth) }));
}
