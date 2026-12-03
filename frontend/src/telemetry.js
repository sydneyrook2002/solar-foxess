export function categorizeVariable(varKey = '') {
  const k = varKey.toLowerCase();
  if (k.startsWith('pv')) return 'PV Strings';
  if (k.startsWith('r') || k.startsWith('s') || k.startsWith('t')) {
    if (k.includes('volt') || k.includes('current') || k.includes('freq') || k.includes('power')) {
      return 'AC Grid Phases';
    }
  }
  if (k.includes('temp')) return 'Thermals';
  if (k.includes('fault') || k.includes('running')) return 'Health & State';
  return 'Power & Energy';
}
