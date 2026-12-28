'use strict';

/**
 * Minimal client for the Mohawk Fabric Gateway API.
 *
 * With an empty base URL the dashboard is same-origin: the Gateway serves gui/
 * and proxies /api/* (and /health, /ready, /version, /metrics) to itself. Set a
 * base URL when the dashboard is hosted elsewhere.
 *
 * Auth: the Gateway accepts X-API-Key or Authorization: Bearer <key>. The UI
 * sends whichever header the operator selects (default X-API-Key).
 */
const GatewayAPI = (() => {
  let baseUrl = '';
  let apiKey = '';
  let authMode = 'x-api-key';

  class ApiError extends Error {
    constructor(kind, message, status) {
      super(message);
      this.name = 'ApiError';
      this.kind = kind; // 'auth' | 'notfound' | 'network' | 'http'
      this.status = status;
    }
  }

  function configure({ base, key, header } = {}) {
    if (base !== undefined) baseUrl = String(base || '').replace(/\/+$/, '');
    if (key !== undefined) apiKey = String(key || '');
    if (header !== undefined) authMode = header === 'bearer' ? 'bearer' : 'x-api-key';
  }

  function config() {
    return { base: baseUrl, key: apiKey, header: authMode };
  }

  function authHeaders() {
    if (!apiKey) return {};
    if (authMode === 'bearer') return { Authorization: `Bearer ${apiKey}` };
    return { 'X-API-Key': apiKey };
  }

  async function request(path, options = {}) {
    const url = baseUrl ? `${baseUrl}${path}` : path;
    const headers = { Accept: 'application/json', ...(options.headers || {}) };
    if (apiKey && !headers.Authorization && !headers['X-API-Key']) {
      Object.assign(headers, authHeaders());
    }

    let response;
    try {
      response = await fetch(url, { ...options, headers, cache: 'no-store' });
    } catch (err) {
      throw new ApiError(
        'network',
        `Cannot reach ${url}. Check the Gateway URL/port and that the Gateway process is running.`,
        0
      );
    }

    const raw = await response.text();
    let body = null;
    if (raw) {
      try {
        body = JSON.parse(raw);
      } catch (err) {
        body = raw;
      }
    }

    if (!response.ok) {
      let detail = '';
      if (body && typeof body === 'object') {
        detail = body.error?.message || body.error || body.message || '';
      } else if (typeof body === 'string') {
        detail = body;
      }
      const kind = response.status === 401 ? 'auth'
        : response.status === 404 ? 'notfound'
          : 'http';
      throw new ApiError(
        kind,
        detail || `Gateway returned ${response.status} ${response.statusText}`.trim(),
        response.status
      );
    }

    return body;
  }

  // first() falls back only when a route is missing (404/405). Auth failures
  // and gateway errors are surfaced immediately instead of being retried on a
  // different path.
  async function first(paths, options = {}) {
    let lastError;
    for (const path of paths) {
      try {
        return { data: await request(path, options), path };
      } catch (err) {
        lastError = err;
        if (err.kind !== 'notfound') throw err;
      }
    }
    throw lastError;
  }

  const ENDPOINTS = {
    health: ['/health', '/api/health'],
    ready: ['/ready'],
    version: ['/version', '/api/version'],
    nodes: ['/api/nodes'],
    plugin: ['/api/plugin/status'],
    federation: ['/api/federation/status', '/api/federation/rounds/latest'],
    metrics: ['/metrics', '/api/metrics'],
  };

  async function load(name, options = {}) {
    const paths = ENDPOINTS[name];
    if (!paths) throw new Error(`Unknown endpoint group: ${name}`);
    const { data, path } = await first(paths, options);
    return { data, path };
  }

  return { ApiError, configure, config, load, request, ENDPOINTS };
})();