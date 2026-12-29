#!/usr/bin/env node
'use strict';

/**
 * Client-side fallback test for the operator dashboard.
 *
 * Loads the real gui/js/api.js and gui/js/app.js in a minimal DOM stub and
 * drives them against responses shaped like the real Gateway:
 *
 *   - GET /api/jobs                     -> 404 not_found (route does not exist)
 *   - GET /api/federation/rounds/latest -> 404 not_found (route does not exist)
 *   - GET /api/audit?limit=10           -> 200 entries (audit-tail fallback)
 *   - GET /api/federation/status        -> 200 enabled/available, no round
 *
 * With --base and --key it instead calls a live GUI proxy (gui/mock_server.py
 * --upstream <gateway>), so the 404s and audit entries come from the running
 * Gateway. If /api/audit returns 401 (GATEWAY_ADMIN_KEY strict mode) the test
 * expects the X-Admin-Key note instead of the audit fallback.
 *
 * Exit 0 only if every expectation for the observed mode holds.
 *
 * Usage: node gui/test_client_fallback.js [--base URL] [--key KEY]
 */

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const GUI_DIR = __dirname;
const APP = fs.readFileSync(path.join(GUI_DIR, 'js', 'app.js'), 'utf8');
const CLIENT = fs.readFileSync(path.join(GUI_DIR, 'js', 'api.js'), 'utf8');

function arg(flag, fallback) {
  const index = process.argv.indexOf(flag);
  return index >= 0 && process.argv[index + 1] ? process.argv[index + 1] : fallback;
}

const BASE = (arg('--base', '') || '').replace(/\/+$/, '');
const API_KEY = arg('--key', 'demo-key');
const LIVE = Boolean(BASE);

const results = [];
function check(name, condition, detail) {
  results.push({ name, ok: Boolean(condition), detail: detail || '' });
  console.log(`${condition ? 'PASS' : 'FAIL'}  ${name}${condition ? '' : ` — ${detail}`}`);
}

function isoAge(seconds) {
  return new Date(Date.now() - seconds * 1000).toISOString();
}

function makeDom() {
  const elements = new Map();
  const element = (id) => ({
    id,
    textContent: '',
    innerHTML: '',
    className: '',
    hidden: false,
    value: '',
    type: 'password',
    open: false,
    onclick: null,
    dataset: {},
    addEventListener() {},
    appendChild() {},
  });
  const storage = new Map();
  global.document = {
    readyState: 'complete',
    hidden: false,
    getElementById: (id) => {
      if (!elements.has(id)) elements.set(id, element(id));
      return elements.get(id);
    },
    querySelectorAll: () => [],
    querySelector: (selector) => {
      // app.js renders panel errors via [data-error="<panel>"]; mirror that.
      const match = /^\[data-error="([^"]+)"\]$/.exec(selector);
      if (match) {
        const id = `error-${match[1]}`;
        if (!elements.has(id)) elements.set(id, element(id));
        return elements.get(id);
      }
      return null;
    },
    addEventListener: () => {},
  };
  global.sessionStorage = {
    getItem: (key) => (storage.has(key) ? storage.get(key) : null),
    setItem: (key, value) => storage.set(key, String(value)),
    removeItem: (key) => storage.delete(key),
  };
  storage.set('mohawk-gui-key-v1', API_KEY);
  storage.set('mohawk-gui-config-v1', JSON.stringify({ base: '', header: 'x-api-key', refresh: 0 }));
  return elements;
}

function jsonResponse(status, payload) {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 404 ? 'Not Found' : 'OK',
    text: async () => JSON.stringify(payload),
  };
}

function fixtures() {
  return {
    '/health': jsonResponse(200, {
      status: 'ok',
      service: 'mohawk-gateway',
      version: '1.0.2',
      contract_version: '1.0.0',
      time: isoAge(0),
      mock: false,
    }),
    '/ready': jsonResponse(200, { status: 'ok', healthy_nodes: 1, total_nodes: 1 }),
    '/version': jsonResponse(200, {
      name: 'Mohawk Fabric Gateway',
      version: '1.0.2',
      contract_version: '1.0.0',
    }),
    '/metrics': jsonResponse(200, [
      '# HELP mohawk_gateway_http_requests_total Total HTTP requests by status\n',
      'mohawk_gateway_http_requests_total{method="POST",path="/v1/chat/completions",status="200"} 184\n',
      'mohawk_fl_updates_accepted 42\n',
    ].join('')),
    '/api/nodes': jsonResponse(200, {
      count: 1,
      nodes: [{
        node_id: 'mock-local',
        url: 'http://127.0.0.1:1',
        transport: 'ggml-rpc',
        max_layers: 8,
        max_model_bytes: 1000000000,
        cpu_cores: 2,
        ram_bytes: 2000000000,
        healthy: true,
        last_checked: isoAge(2),
      }],
    }),
    '/api/plugin/status': jsonResponse(200, {
      configured: false,
      required: false,
      transport: 'ggml-rpc',
      note: 'the optional AF_XDP plugin is not required; the core runs without it',
    }),
    '/api/federation/status': jsonResponse(200, {
      enabled: true,
      state: 'available',
      coordinator: 'http://127.0.0.1:8081',
      healthy: true,
      coordinator_status: { status: 'ok' },
    }),
    '/api/federation/rounds/latest': jsonResponse(404, {
      error: { code: 'not_found', message: 'unknown endpoint: /api/federation/rounds/latest' },
    }),
    '/api/jobs': jsonResponse(404, {
      error: { code: 'not_found', message: 'unknown endpoint: /api/jobs' },
    }),
    '/api/audit': jsonResponse(200, {
      count: 1,
      entries: [{
        timestamp: isoAge(5),
        request_id: 'req_audit001',
        method: 'POST',
        path: '/v1/chat/completions',
        status: 200,
        duration_ms: 123,
        model: 'mock-local',
        node_id: 'mock-local',
        error_code: '',
        worker_outcome: 'success',
      }],
    }),
  };
}

function fixtureFetch(routes) {
  return async (url) => {
    const parsed = new URL(url, 'http://gui.test');
    const route = routes[parsed.pathname];
    if (!route) {
      return jsonResponse(404, { error: { code: 'not_found', message: `unknown endpoint: ${parsed.pathname}` } });
    }
    return route;
  };
}

async function waitFor(predicate, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (predicate()) return true;
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  console.log(`  (timeout waiting for ${label})`);
  return false;
}

async function runScenario(name, fetchImpl, expectFixtureRows, strict) {
  const elements = makeDom();
  // Fresh VM context per scenario: api.js declares `const GatewayAPI`, so
  // re-running it in the same context would throw a redeclaration SyntaxError.
  const sandbox = {
    document: global.document,
    sessionStorage: global.sessionStorage,
    fetch: fetchImpl,
    console,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
  };
  const context = vm.createContext(sandbox);
  vm.runInContext(CLIENT, context, { filename: 'gui/js/api.js' });
  vm.runInContext(APP, context, { filename: 'gui/js/app.js' });

  const text = (id) => elements.get(id)?.textContent ?? '';
  const html = (id) => elements.get(id)?.innerHTML ?? '';

  const jobsSettled = await waitFor(
    () => text('jobs-title') !== '' || text('jobs-note') !== '' || html('jobs-body') !== '',
    5000,
    'jobs panel'
  );
  const flSettled = await waitFor(() => text('fl-summary') !== '', 5000, 'federation panel');

  console.log(`\n== scenario: ${name} ==`);
  if (!jobsSettled) check('jobs panel settled', false, 'no jobs output within 5s');
  if (!flSettled) check('federation panel settled', false, 'no federation output within 5s');

  const jobsTitleText = text('jobs-title');
  const jobsNoteText = text('jobs-note');
  const jobsBodyText = html('jobs-body');
  const jobsErrorText = text('error-jobs');
  const flSummaryText = text('fl-summary');
  const flRoundText = text('fl-round');
  const flStatusText = text('fl-status');
  const nodesBodyText = html('nodes-body');
  const pluginBodyText = html('plugin-body');
  const metricsBodyText = html('metrics-body');

  if (expectFixtureRows) {
    check('jobs panel fallback title "Recent requests"', jobsTitleText === 'Recent requests',
      `title=${JSON.stringify(jobsTitleText)}`);
    check('jobs note explains missing /api/jobs and audit fallback',
      /no \/api\/jobs route/i.test(jobsNoteText) && /audit/i.test(jobsNoteText),
      jobsNoteText.slice(0, 300));
    check('audit row rendered into jobs body (request_id -> job_id)',
      jobsBodyText.includes('req_audit001'),
      jobsBodyText.slice(0, 300));
  } else if (strict) {
    // Live strict mode: /api/audit 401 because GATEWAY_ADMIN_KEY is set.
    check('strict mode note mentions X-Admin-Key',
      /X-Admin-Key/i.test(jobsNoteText + jobsErrorText),
      `${jobsNoteText} ${jobsErrorText}`);
  } else {
    // Live trusted mode: /api/jobs 404 then /api/audit 200 fallback.
    check('trusted mode used audit fallback (Recent requests)', jobsTitleText === 'Recent requests',
      `title=${JSON.stringify(jobsTitleText)}`);
    check('jobs note explains missing /api/jobs and audit fallback',
      /no \/api\/jobs route/i.test(jobsNoteText) && /audit/i.test(jobsNoteText),
      jobsNoteText.slice(0, 300));
    check('audit rows rendered into jobs body', jobsBodyText.trim() !== '' && jobsBodyText.includes('<tr'),
      jobsBodyText.slice(0, 300));
  }

  check('federation panel shows no active round detail',
    /no active round detail/i.test(flSummaryText) || /not configured/i.test(flSummaryText),
    flSummaryText);
  check('federation round id is em-dash when no round', flRoundText === '—',
    `round=${JSON.stringify(flRoundText)}`);
  check('federation status pill is not fabricated',
    /no round|available|disabled|not configured/i.test(flStatusText),
    `status=${JSON.stringify(flStatusText)}`);
  check('nodes panel renders the real node' + (strict ? ' or shows the admin-key 401' : ''),
    strict
      ? /admin_unauthorized|401|missing or rejected/i.test(nodesBodyText + text('error-nodes'))
      : nodesBodyText.includes('mock-local'),
    strict ? (nodesBodyText + text('error-nodes')).slice(0, 300) : nodesBodyText.slice(0, 300));
  check('plugin panel renders optional/not configured',
    /not configured/i.test(pluginBodyText) && /optional/i.test(pluginBodyText),
    pluginBodyText.slice(0, 300));
  check('metrics panel renders Prometheus series',
    metricsBodyText.includes('mohawk_gateway_http_requests_total'),
    metricsBodyText.slice(0, 200));

  return { jobsTitle: jobsTitleText, flSummary: flSummaryText };
}

(async () => {
  const routes = fixtures();
  const fixtureResult = await runScenario('fixtures (live-shaped 404s)', fixtureFetch(routes), true);

  if (LIVE) {
    // In a browser, relative URLs resolve against the page origin. The VM has
    // no document base URL, so resolve them here before calling Node's fetch.
    const realFetch = (url, options) => fetch(
      /^https?:\/\//.test(url) ? url : `${BASE}${url}`,
      options
    );
    // Probe the live mode so expectations match reality (strict vs trusted).
    const probe = async (path, key = API_KEY) => {
      const response = await realFetch(`${BASE}${path}`, {
        headers: key ? { 'X-API-Key': key } : {},
      });
      return response.status;
    };
    const auditStatus = await probe('/api/audit?limit=10');
    const trusted = auditStatus === 200;
    const liveResult = await runScenario(
      `live proxy ${BASE}${trusted ? ' (trusted)' : ' (strict: /api/audit 401)'}`,
      realFetch,
      false,
      !trusted
    );
    if (trusted) {
      check('live trusted mode title is Recent requests', liveResult.jobsTitle === 'Recent requests',
        `title=${JSON.stringify(liveResult.jobsTitle)}`);
    } else {
      check('live strict mode did not claim a job stream',
        liveResult.jobsTitle !== 'Active jobs' && liveResult.jobsTitle !== 'Recent requests',
        `title=${JSON.stringify(liveResult.jobsTitle)}`);
    }
  }

  const failed = results.filter((item) => !item.ok);
  console.log(`\nclient fallback: ${results.length - failed.length}/${results.length} checks passed`);
  if (failed.length) {
    console.log(`FAIL: ${failed.length} check(s) failed`);
    process.exit(1);
  }
  console.log('PASS');
})();