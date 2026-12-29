const GET_CACHE = new Map(); // url -> { at, ttl, value } for finished responses
const GET_FLIGHT = new Map(); // url -> promise for requests still running
let generation = 0; // bumped by every write, so a read that started before it never refills the cache with old data

async function rawFetchJson(url, options = {}) {
  const res = await fetch(url, { credentials: 'same-origin', ...options });
  if (!res.ok) {
    let message = `Request failed with status ${res.status}`;
    try {
      const err = await res.json();
      if (typeof err.detail === 'string' && err.detail) message = err.detail;
      else if (Array.isArray(err.detail) && err.detail[0]?.msg) message = String(err.detail[0].msg);
    } catch {
      // ignore non-JSON error body
    }
    if (res.status === 401 && !String(url).startsWith('/api/auth/') && typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('solar:unauthorized', { detail: { url, message } }));
    }
    const err = new Error(message);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

// GETs are shared while in flight and kept briefly, so switching day or page does not refetch the same data.
// Any write clears everything. `ttl` is in milliseconds; 0 turns the memory off for that call.
function fetchJson(url, options = {}, ttl = 30_000) {
  const isGet = !options.method || options.method === 'GET';
  if (!isGet) {
    generation += 1;
    GET_CACHE.clear();
    GET_FLIGHT.clear();
    return rawFetchJson(url, options);
  }
  if (url.includes('refresh=true') || ttl === 0) return rawFetchJson(url, options);
  const hit = GET_CACHE.get(url);
  if (hit && Date.now() - hit.at < hit.ttl) return Promise.resolve(hit.value);
  if (GET_FLIGHT.has(url)) return GET_FLIGHT.get(url);
  const started = generation;
  const pending = rawFetchJson(url, options)
    .then((value) => { if (started === generation) GET_CACHE.set(url, { at: Date.now(), ttl, value }); return value; })
    .finally(() => { if (GET_FLIGHT.get(url) === pending) GET_FLIGHT.delete(url); });
  GET_FLIGHT.set(url, pending);
  return pending;
}

function jsonRequest(url, method, body) {
  return fetchJson(url, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function getAuthSession() {
  return fetchJson('/api/auth/session');
}

export function loginDashboardWithFoxess(username, password, remember = true, createIfMissing = false) {
  return jsonRequest('/api/auth/foxess', 'POST', { username, password, remember, createIfMissing });
}

export function logoutDashboard() {
  return jsonRequest('/api/auth/logout', 'POST', {});
}

export function testAccountConnection(apiKey, baseUrl = 'https://www.foxesscloud.com') {
  return jsonRequest('/api/accounts/test', 'POST', { apiKey, baseUrl });
}

export function loginWithFoxess({ username, password, baseUrl = 'https://www.foxesscloud.com', createIfMissing = false }) {
  return jsonRequest('/api/accounts/foxess-login', 'POST', {
    username,
    password,
    baseUrl,
    createIfMissing,
  });
}

export function createAccount(payload) {
  return jsonRequest('/api/accounts', 'POST', payload);
}

export function updateAccount(accountId, payload) {
  return jsonRequest(`/api/accounts/${encodeURIComponent(accountId)}`, 'PUT', payload);
}

// The plant's owner answers what other users suggested for it: 'accept' or 'dismiss'.
export function answerSuggestion(accountId, action) {
  return jsonRequest(`/api/accounts/${encodeURIComponent(accountId)}/suggestion`, 'POST', { action });
}

export function deleteAccount(accountId) {
  return fetchJson(`/api/accounts/${encodeURIComponent(accountId)}`, { method: 'DELETE' });
}

export function getAppSettings() {
  return fetchJson('/api/settings');
}

export function updateAppSettings(payload) {
  return jsonRequest('/api/settings', 'PUT', payload);
}

export function importConfigSnapshot(payload) {
  return jsonRequest('/api/config/import', 'POST', payload);
}

export const EXPORT_CONFIG_URL = '/api/config/export';

export function fetchConfigSnapshot() {
  return fetchJson(EXPORT_CONFIG_URL);
}

export function getEncryptedVault() {
  return fetchJson('/api/config/vault');
}

export function restoreEncryptedVault(vault) {
  return jsonRequest('/api/config/restore-vault', 'POST', { vault });
}

export function getOverview(refresh = false) {
  return fetchJson(`/api/overview?refresh=${refresh ? 'true' : 'false'}`);
}

export function getCompareHistory(hours = 24, refresh = false) {
  return fetchJson(`/api/compare/history?hours=${hours}&refresh=${refresh ? 'true' : 'false'}`);
}

export function getCompareReport(dimension = 'month', refresh = false) {
  return fetchJson(`/api/compare/report?dimension=${dimension}&refresh=${refresh ? 'true' : 'false'}`);
}

export function getCompareMonthly({ accountIds = [], year = null, refresh = false } = {}) {
  const params = new URLSearchParams();
  for (const id of accountIds) params.append('account_ids', id);
  if (year) params.set('year', String(year));
  if (refresh) params.set('refresh', 'true');
  return fetchJson(`/api/compare/monthly?${params.toString()}`);
}

export function getHistoryFill() {
  return fetchJson('/api/history/fill', {}, 1_000);
}

export function getMissingSunlight() {
  return fetchJson('/api/weather/missing', {}, 60_000);
}

export function postWeatherContribution(body) {
  return fetchJson('/api/weather/contribute', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
}

export function getUsage(days = 7) {
  return fetchJson(`/api/usage?days=${days}`, {}, 30_000);
}

export function getUsageCalls() {
  return fetchJson('/api/usage/calls', {}, 30_000);
}

export function getSunlightCheck() {
  return fetchJson('/api/sunlight-check?days=30', {}, 300_000);
}

export function getCleaningTracker({ accountIds = [], referenceId = '', days = 45, refresh = false } = {}) {
  const params = new URLSearchParams({ days: String(days) });
  for (const id of accountIds) params.append('account_ids', id);
  if (referenceId) params.set('reference_id', referenceId);
  if (refresh) params.set('refresh', 'true');
  return fetchJson(`/api/cleaning?${params.toString()}`, {}, 300_000);
}

export function addCleaningLog({ accountId, cleanedDate, note = '', washTime = 'evening' }) {
  return jsonRequest('/api/cleaning', 'POST', {
    accountId,
    cleanedDate,
    note: note.trim() || null,
    washTime,
  });
}

export function deleteCleaningLog(logId) {
  return fetchJson(`/api/cleaning/${encodeURIComponent(logId)}`, { method: 'DELETE' });
}

export function getVariableCatalog(refresh = false) {
  return fetchJson(`/api/variables?refresh=${refresh ? 'true' : 'false'}`);
}

export function getDeviceHistory(accountId, sn, hoursOrOptions = 24, variables = null) {
  const opts = typeof hoursOrOptions === 'object' && hoursOrOptions !== null
    ? hoursOrOptions
    : { hours: hoursOrOptions, variables };
  const params = new URLSearchParams();
  if (opts.startDate) {
    params.set('start_date', opts.startDate);
    params.set('end_date', opts.endDate || opts.startDate);
  } else {
    params.set('hours', String(opts.hours ?? 24));
  }
  const vars = opts.variables;
  if (Array.isArray(vars) && vars.length > 0) {
    params.set('variables', vars.join(','));
  } else if (typeof vars === 'string' && vars.trim()) {
    params.set('variables', vars.trim());
  }
  return fetchJson(
    `/api/accounts/${encodeURIComponent(accountId)}/devices/${encodeURIComponent(sn)}/history?${params.toString()}`
  );
}

export function getDeviceReport(accountId, sn, dimension = 'month', dateParts = {}) {
  const params = new URLSearchParams({ dimension });
  if (dateParts?.year) params.set('year', String(dateParts.year));
  if (dateParts?.month) params.set('month', String(dateParts.month));
  if (dateParts?.day) params.set('day', String(dateParts.day));
  return fetchJson(
    `/api/accounts/${encodeURIComponent(accountId)}/devices/${encodeURIComponent(sn)}/report?${params.toString()}`
  );
}

export function resolveLocation(query) {
  return jsonRequest('/api/location/resolve', 'POST', { query });
}

export function getCompareModel({ accountIds, startDate, endDate }) {
  const params = new URLSearchParams({ start_date: startDate, end_date: endDate });
  accountIds.forEach((id) => params.append('account_ids', id));
  return fetchJson(`/api/compare/model?${params.toString()}`);
}

export function getStops({ accountIds, startDate, endDate }) {
  const params = new URLSearchParams({ start_date: startDate, end_date: endDate });
  accountIds.forEach((id) => params.append('account_ids', id));
  return fetchJson(`/api/compare/stops?${params.toString()}`);
}

export function getAccountWeather(accountId, opts = {}) {
  const params = new URLSearchParams();
  if (opts.startDate) {
    params.set('start_date', opts.startDate);
    params.set('end_date', opts.endDate || opts.startDate);
  } else {
    params.set('hours', String(opts.hours ?? 24));
  }
  if (opts.refresh) params.set('refresh', 'true');
  return fetchJson(`/api/accounts/${encodeURIComponent(accountId)}/weather?${params.toString()}`);
}

// Does the roof angle entered for this plant match its real output over the last finished days (clear-sky hours)?
export function getOrientationCheck(accountId) {
  return fetchJson(`/api/accounts/${encodeURIComponent(accountId)}/orientation-check`);
}

// The plant's own typical output curve on its clear days (best days by capacity utilisation factor).
export function getClearBenchmark(accountId, sn, date) {
  return fetchJson(`/api/accounts/${encodeURIComponent(accountId)}/devices/${encodeURIComponent(sn)}/clear-benchmark?date=${encodeURIComponent(date)}`);
}

export function getDeviceFaults(accountId, sn, day) {
  return fetchJson(`/api/accounts/${encodeURIComponent(accountId)}/devices/${encodeURIComponent(sn)}/faults?day=${day}`);
}

function diagnosticParams({
  startDate,
  endDate,
  days = 2,
  reference = '',
  voltThreshold = 245,
  binWidth = 0.5,
  refresh = false,
  accountIds = [],
  referenceId = '',
} = {}) {
  const params = new URLSearchParams();
  if (startDate && endDate) {
    params.set('start_date', startDate);
    params.set('end_date', endDate);
  } else {
    params.set('days', String(days));
  }
  if (reference) params.set('reference', reference);
  for (const id of accountIds) params.append('account_ids', id);
  if (referenceId) params.set('reference_id', referenceId);
  params.set('volt_threshold', String(voltThreshold));
  params.set('bin_width', String(binWidth));
  if (refresh) params.set('refresh', 'true');
  return params;
}

export function getDiagnostics(options) {
  return fetchJson(`/api/diagnostics?${diagnosticParams(options)}`);
}

export function getExportUrl(kind, options) {
  const path = kind === 'csv' ? '/api/export/telemetry.csv' : '/api/export/diagnostics.json';
  return `${path}?${diagnosticParams(options)}`;
}

export function getDayForecast(accountId, date) {
  return fetchJson(`/api/accounts/${accountId}/day-forecast${date ? `?date=${date}` : ''}`);
}
