// Built into odyssea-team.js, which the trail loads only when a player chooses Team.
import { initializeApp } from 'firebase/app';
import { initializeAuth, indexedDBLocalPersistence, browserLocalPersistence, inMemoryPersistence, signInAnonymously } from 'firebase/auth';
import { getFirestore, doc, runTransaction, onSnapshot, serverTimestamp, deleteField } from 'firebase/firestore';
import { createBackend } from './core.js';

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
  const fs = {
    doc: (coll, id) => doc(db, coll, id),
    runTransaction: fn => runTransaction(db, fn),
    onSnapshot: (r, next, err) => onSnapshot(r, s => next(s.exists() ? s.data() : null), err),
    serverTimestamp, deleteField,
  };
  return createBackend({ getUid, fs });
}
