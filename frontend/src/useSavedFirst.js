// Every screen opens on what this device showed last time for the same request, then swaps in the fresh answer.
import { useEffect, useState } from 'react';
import { getSnap, putSnap } from './snapshot';

export function useSavedFirst(key, load, version = 0) {
  const [res, setRes] = useState({});
  const [sunlight, setSunlight] = useState(0);
  useEffect(() => {
    const more = () => setSunlight((n) => n + 1);   // new sunlight was handed to the server, or more past days were saved: ask again
    window.addEventListener('sunlight', more);
    window.addEventListener('history-filled', more);
    return () => { window.removeEventListener('sunlight', more); window.removeEventListener('history-filled', more); };
  }, []);
  useEffect(() => {
    if (!key) return undefined;
    let live = true; let done = false;
    const keep = (next) => (cur) => (cur.key === key && cur.data !== undefined ? cur : next);
    const saved = getSnap(key).then((s) => { if (live && !done && s) setRes(keep({ key, data: s.data, savedAt: s.at })); });
    load()
      .then((data) => { done = true; if (live) setRes({ key, data }); putSnap(key, data); })
      .catch(() => saved.then(() => { if (live) setRes((cur) => (cur.key === key && cur.data !== undefined ? { ...cur, failed: true } : { key, error: true })); }));
    return () => { live = false; };
  }, [key, version, sunlight]); // eslint-disable-line react-hooks/exhaustive-deps
  const mine = res.key === key ? res : {};
  return { data: mine.data, error: !!mine.error, savedAt: mine.savedAt || null, failed: !!mine.failed };
}

export const savedTime = (at) => {
  const day = (t) => new Date(t).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'Asia/Kolkata' });
  const time = new Date(at).toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Kolkata' });
  return day(at) === day(Date.now()) ? time : `${day(at)}, ${time}`;
};
