#!/usr/bin/env node
'use strict';

/**
 * Client-side route/fallback test for the operator dashboard.
 *
 * Loads the real gui/js/api.js and gui/js/app.js in a minimal DOM stub and
 * drives them against responses shaped like the real Gateway:
 *
 *   Scenario 1: GET /api/jobs -> 200 audit-derived completed jobs
 *               GET /api/federation/rounds/latest -> 200 {"round": {...}}
 *               The jobs panel must show "Recent requests" with the real rows
 *               and the FL panel must show the coordinator round.
 *
 *   Scenario 2: GET /api/jobs -> 404 and
 *               GET /api/federation/rounds/latest -> 404 (older Gateway build)
 *               Jobs must fall back to /api/audit?limit=10 and be renamed
 *               "Recent requests"; FL must show the defined no-round state
 *               (round id em-dash, "no active round detail"), not a fabricated
 *               round.
 *
 * With --base and --key it instead calls a live GUI proxy
 * (gui/mock_server.py --upstream <gateway>), so the responses come from the
 * running Gateway:
 *   trusted (no GATEWAY_ADMIN_KEY): /api/jobs 200 audit-derived rows and
 *               /api/federation/rounds/latest 200 with round:null (defined
 *               no-round, because v1.0 federationd exposes no listing)
 *   strict  (GATEWAY_ADMIN_KEY set): /api/jobs 401 admin_unauthorized with the
 *               API key only (no job stream), while /api/federation/rounds/latest
 *               stays 200 with the API key.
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

function notFound(pathname) {
  return { error: { code: 'not_found', message: `unknown endpoint: ${pathname}` } };
}

function jobsPayload() {
  return {
    jobs: [
      {
        job_id: 'req_job001',
        model_id: 'mock-local',
        node_id: 'mock-local',
        status: 'completed',
        created_at: isoAge(12),
        started_at: null,
        duration_ms: 812,
        tokens_per_second: null,
        error: '',
        http_status: 200,
        worker_outcome: 'success',
      },
      {
        job_id: 'req_job002',
        model_id: 'mock-local',
        node_id: 'mock-local',
        status: 'failed',
        created_at: isoAge(34),
        started_at: null,
        duration_ms: 3021,
        tokens_per_second: null,
        error: 'worker_unhealthy',
        http_status: 502,
        worker_outcome: 'upstream_error',
      },
    ],
    count: 2,
    source: 'audit',
    completed_only: true,
    limit: 50,
    note: 'v1.0 Gateway has no job queue ...',
  };
}

function roundPayload() {
  return {
    round: {
      round_id: 'fl-test-0007',
      status: 'running',
      strategy: 'fedavg',
      base_model: 'tests/fixtures/fl-tiny-llama/hf',
      dimension: 64,
      f: 1,
      m: 3,
      participants: [
        { client_id: 'client-a' },
        { client_id: 'client-b' },
        { client_id: 'client-c' },
      ],
      accepted: 2,
      expected: 3,
      created_at: isoAge(600),
      updated_at: isoAge(4),
      error: null,
    },
  };
}

function noRoundPayload() {
  return {
    enabled: true,
    state: 'available',
    coordinator: 'http://127.0.0.1:8081',
    healthy: true,
    round: null,
    reason: 'the v1.0 coordinator exposes no round listing; no round detail is available',
    source: 'coordinator /v1/federation/status (proxied)',
  };
}

function auditFallbackPayload() {
  return {
    count: 1,
    entries: [
      {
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
      },
    ],
  };
}

const FEDERATION_STATUS = {
  enabled: true,
  state: 'available',
  coordinator: 'http://127.0.0.1:8081',
  healthy: true,
  coordinator_status: { status: 'ok' },
};

function routesFor({ jobs, round, audit }) {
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
    '/api/federation/status': jsonResponse(200, FEDERATION_STATUS),
    '/api/federation/rounds/latest': round,
    '/api/jobs': jobs,
    '/api/audit': audit || jsonResponse(200, auditFallbackPayload()),
  };
}

function fixtureFetch(routes) {
  return async (url) => {
    const parsed = new URL(url, 'http://gui.test');
    const route = routes[parsed.pathname];
    if (!route) {
      return jsonResponse(404, notFound(parsed.pathname));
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

const FIXTURE_CASES = [
  {
    name: 'fixtures: /api/jobs 200 audit-derived + rounds/latest 200 round',
    routes: routesFor({
      jobs: jsonResponse(200, jobsPayload()),
      round: jsonResponse(200, roundPayload()),
    }),
    expect: {
      jobsTitle: 'Recent requests',
      jobsNote: /audit ring|no job queue/i,
      jobsRowPattern: /req_job001|req_job002/,
      roundId: 'fl-test-0007',
      roundStatus: 'running',
      progress: '2/3',
    },
  },
  {
    name: 'fixtures: /api/jobs 200 + rounds/latest 200 round:null (current Gateway)',
    routes: routesFor({
      jobs: jsonResponse(200, jobsPayload()),
      round: jsonResponse(200, noRoundPayload()),
    }),
    expect: {
      jobsTitle: 'Recent requests',
      jobsNote: /audit ring|no job queue/i,
      jobsRowPattern: /req_job001|req_job002/,
      noRound: true,
      roundId: '—',
    },
  },
  {
    name: 'fixtures: /api/jobs 404 + rounds/latest 404 (older Gateway build)',
    routes: routesFor({
      jobs: jsonResponse(404, notFound('/api/jobs')),
      round: jsonResponse(404, notFound('/api/federation/rounds/latest')),
    }),
    expect: {
      jobsTitle: 'Recent requests',
      jobsNote: /no \/api\/jobs route/i,
      jobsRowPattern: /req_audit001/,
      noRound: true,
      roundId: '—',
    },
  },
];

async function runScenario(name, fetchImpl, expect) {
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
  const flProgressText = text('fl-progress');
  const flStatusText = text('fl-status');

  check('jobs panel title is "Recent requests" for audit-derived data',
    jobsTitleText === expect.jobsTitle, `title=${JSON.stringify(jobsTitleText)}`);
  check('jobs note explains the data source',
    expect.jobsNote.test(jobsNoteText), jobsNoteText.slice(0, 300));
  if (expect.noJobsRows) {
    check('jobs panel shows no job rows when auth rejects the route',
      !/<tr[^>]*>/.test(jobsBodyText) || /Loading jobs/.test(jobsBodyText),
      jobsBodyText.slice(0, 300));
  } else {
    check('jobs rows rendered from the route', expect.jobsRowPattern.test(jobsBodyText),
      jobsBodyText.slice(0, 300));
  }
  if (expect.strict) {
    check('jobs panel shows an auth error, not a job stream',
      /401|admin_unauthorized|X-Admin-Key/i.test(jobsNoteText + jobsErrorText),
      `${jobsNoteText} ${jobsErrorText}`.slice(0, 300));
  } else {
    check('jobs panel has no auth error on success',
      !/401|admin_unauthorized|X-Admin-Key/i.test(jobsNoteText + jobsErrorText),
      `${jobsNoteText} ${jobsErrorText}`.slice(0, 300));
  }

  if (expect.noRound) {
    check('FL panel shows the defined no-round state',
      /no active round detail|not configured/i.test(flSummaryText), flSummaryText);
    check('FL round id is em-dash when no round', flRoundText === '—',
      `round=${JSON.stringify(flRoundText)}`);
  } else {
    check('FL panel shows the coordinator round', flRoundText === expect.roundId,
      `round=${JSON.stringify(flRoundText)}`);
    check('FL panel shows the round status', flStatusText === expect.roundStatus,
      `status=${JSON.stringify(flStatusText)}`);
    check('FL panel shows the round progress', flProgressText.includes(expect.progress),
      `progress=${JSON.stringify(flProgressText)}`);
  }

  const nodesText = html('nodes-body') + text('error-nodes');
  check(expect.strict
    ? 'nodes panel shows the strict-mode admin-key 401 (no fabricated node list)'
    : 'nodes panel renders the real node',
    expect.strict
      ? /admin_unauthorized|401|missing or rejected/i.test(nodesText)
      : html('nodes-body').includes('mock-local'),
    nodesText.slice(0, 300));
  check('plugin panel renders optional/not configured',
    /not configured/i.test(html('plugin-body')) && /optional/i.test(html('plugin-body')),
    html('plugin-body').slice(0, 300));
  check('metrics panel renders Prometheus series',
    (expect.metricsPattern || /mohawk_gateway_http_requests_total/).test(html('metrics-body')),
    html('metrics-body').slice(0, 200));

  return { jobsTitle: jobsTitleText, flSummary: flSummaryText, jobsBody: jobsBodyText };
}

(async () => {
  for (const testCase of FIXTURE_CASES) {
    await runScenario(testCase.name, fixtureFetch(testCase.routes), testCase.expect);
  }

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
    const jobsStatus = await probe('/api/jobs');
    const roundStatus = await probe('/api/federation/rounds/latest');
    const trusted = auditStatus === 200;

    if (trusted) {
      check('live trusted /api/jobs is 200 (route implemented, no 404)', jobsStatus === 200,
        `status=${jobsStatus}`);
      check('live trusted /api/federation/rounds/latest is 200 (defined no-round)',
        roundStatus === 200, `status=${roundStatus}`);
      const liveResult = await runScenario(
        `live proxy ${BASE} (trusted)`,
        realFetch,
        {
          jobsTitle: 'Recent requests',
          jobsNote: /audit ring|no job queue/i,
          jobsRowPattern: /class="mono small">[0-9a-f]{8,}/,
          noRound: true,
          roundId: '—',
        }
      );
      check('live trusted FL shows the defined no-round state, not a fabricated round',
        /no active round detail/i.test(liveResult.flSummary), liveResult.flSummary);
    } else {
      check('live strict /api/jobs with API key only is 401 admin_unauthorized',
        jobsStatus === 401, `status=${jobsStatus}`);
      check('live strict /api/federation/rounds/latest is still 200 with API key',
        roundStatus === 200, `status=${roundStatus}`);
      const liveResult = await runScenario(
        `live proxy ${BASE} (strict: /api/jobs 401)`,
        realFetch,
        {
          jobsTitle: 'Jobs unavailable',
          jobsNote: /X-Admin-Key/i,
          noJobsRows: true,
          strict: true,
          metricsPattern: /mohawk_gateway_/,
          noRound: true,
          roundId: '—',
        }
      );
      check('live strict did not render a job stream',
        !/class="mono small">[0-9a-f]{8,}/.test(liveResult.jobsBody),
        liveResult.jobsBody.slice(0, 200));
    }
  }

  const failed = results.filter((item) => !item.ok);
  console.log(`\nclient routes/fallbacks: ${results.length - failed.length}/${results.length} checks passed`);
  if (failed.length) {
    console.log(`FAIL: ${failed.length} check(s) failed`);
    process.exit(1);
  }
  console.log('PASS');
})();
