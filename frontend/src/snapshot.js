// The last thing the user saw, kept on their own device (IndexedDB) so the next visit opens on it, dimmed, while fresh
// data loads. Keyed by the signed-in user and wiped on sign-out. Nothing here is ever sent anywhere.
const DB = 'solar-snapshots-v1';
const STORE = 's';
const KEEP = 60;
let user = null;
let dbPromise = null;

export function setSnapshotUser(name) { user = name || null; }

function open() {
  if (!dbPromise) {
    dbPromise = new Promise((resolve, reject) => {
      if (typeof indexedDB === 'undefined') { reject(new Error('no storage')); return; }
      const req = indexedDB.open(DB, 1);
      req.onupgradeneeded = () => req.result.createObjectStore(STORE);
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
  }
  return dbPromise;
}

export async function getSnap(key) {
  if (!user) return null;
  try {
    const db = await open();
    return await new Promise((resolve) => {
      const q = db.transaction(STORE).objectStore(STORE).get(`${user}|${key}`);
      q.onsuccess = () => resolve(q.result || null);
      q.onerror = () => resolve(null);
    });
  } catch { return null; }
}

export async function putSnap(key, data) {
  if (!user) return;
  try {
    const db = await open();
    const store = db.transaction(STORE, 'readwrite').objectStore(STORE);
    store.put({ at: Date.now(), data }, `${user}|${key}`);
    // Keep the newest few; a long browsing session must not fill the device.
    const seen = [];
    store.openCursor().onsuccess = (e) => {
      const c = e.target.result;
      if (c) { seen.push([c.key, c.value?.at || 0]); c.continue(); return; }
      seen.sort((a, b) => b[1] - a[1]).slice(KEEP).forEach(([k]) => store.delete(k));
    };
  } catch { /* storage is a convenience, never a requirement */ }
}

export async function clearSnaps() {
  user = null;
  try {
    const db = await open();
    db.transaction(STORE, 'readwrite').objectStore(STORE).clear();
  } catch { /* nothing to clear */ }
}
