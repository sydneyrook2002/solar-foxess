async function fetchJson(url, options = {}) {
  const res = await fetch(url, { credentials: 'same-origin', ...options });
  if (!res.ok) {
    let message = `Request failed with status ${res.status}`;
    try {
      const err = await res.json();
      if (err.detail) message = err.detail;
    } catch {
      // ignore non-JSON error body
    }
    const err = new Error(message);
    err.status = res.status;
    throw err;
  }
  return res.json();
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

export function loginDashboard(username, password, remember = true) {
  return jsonRequest('/api/auth/login', 'POST', { username, password, remember });
}

export function setupDashboardAccount(username, password, remember = true) {
  return jsonRequest('/api/auth/setup', 'POST', { username, password, remember });
}

export function logoutDashboard() {
  return jsonRequest('/api/auth/logout', 'POST', {});
}

export function updateDashboardCredentials(payload) {
  return jsonRequest('/api/auth/credentials', 'PUT', payload);
}

export function testAccountConnection(apiKey, baseUrl = 'https://www.foxesscloud.com') {
  return jsonRequest('/api/accounts/test', 'POST', { apiKey, baseUrl });
}

export function createAccount(payload) {
  return jsonRequest('/api/accounts', 'POST', payload);
}

export function updateAccount(accountId, payload) {
  return jsonRequest(`/api/accounts/${encodeURIComponent(accountId)}`, 'PUT', payload);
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
