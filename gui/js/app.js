'use strict';

(function () {
  const CONFIG_KEY = 'mohawk-gui-config-v1';
  const KEY_KEY = 'mohawk-gui-key-v1';
  const ACTIVE_STATUSES = new Set([
    'queued', 'pending', 'running', 'loading', 'starting', 'streaming',
    'scheduled', 'active', 'in_progress',
  ]);

  const $ = (id) => document.getElementById(id);

  const state = {
    key: '',
    config: { base: '', header: 'x-api-key', refresh: 10000 },
    busy: false,
    health: null,
    ready: null,
    version: null,
  };

  // ---------------------------------------------------------------- utilities

  function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function num(value, fallback = 0) {
    const parsed = typeof value === 'number' ? value : Number(value);
    return Number.isFinite(parsed) ? parsed : fallback;
  }

  function fmtTime(value) {
    if (!value) return '—';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' });
  }

  function fmtAge(value) {
    if (!value) return '—';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '—';
    const seconds = Math.max(0, Math.round((Date.now() - date.getTime()) / 1000));
    if (seconds < 5) return 'just now';
    if (seconds < 60) return `${seconds}s ago`;
    const minutes = Math.round(seconds / 60);
    if (minutes < 60) return `${minutes}m ago`;
    const hours = Math.round(minutes / 60);
    if (hours < 48) return `${hours}h ago`;
    return `${Math.round(hours / 24)}d ago`;
  }

  function fmtUptime(seconds) {
    const total = Math.max(0, Math.floor(num(seconds)));
    const days = Math.floor(total / 86400);
    const hours = Math.floor((total % 86400) / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    if (days) return `${days}d ${hours}h`;
    if (hours) return `${hours}h ${minutes}m`;
    if (minutes) return `${minutes}m ${secs}s`;
    return `${secs}s`;
  }

  function formatBytes(bytes) {
    const value = num(bytes, NaN);
    if (!Number.isFinite(value) || value <= 0) return '—';
    const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    let index = 0;
    let amount = value;
    while (amount >= 1024 && index < units.length - 1) {
      amount /= 1024;
      index += 1;
    }
    return `${amount.toFixed(amount >= 100 || index === 0 ? 0 : 1)} ${units[index]}`;
  }

  function pillFor(value) {
    const v = String(value ?? '').toLowerCase();
    if (/^(ok|healthy|ready|running|completed|published|active|connected|operational|available)$/.test(v)) return 'ok';
    if (/^(warn|degraded|degrading|draining|queued|loading|starting|pending|scheduled)$/.test(v)) return 'warn';
    if (/^(error|failed|failure|unhealthy|offline|unavailable|rejected|stopped|unready)$/.test(v)) return 'error';
    if (/^(disabled|idle|muted|unknown)$/.test(v)) return 'muted';
    return 'info';
  }

  function pill(value, text) {
    return `<span class="pill pill-${pillFor(value)}">${esc(text ?? value ?? '—')}</span>`;
  }

  function setBadge(text, kind) {
    const badge = $('conn-badge');
    badge.textContent = text;
    badge.className = `pill pill-${kind || 'muted'}`;
  }

  function showBanner(text, kind, actionLabel) {
    const banner = $('banner');
    $('banner-text').textContent = text;
    banner.className = `banner banner-${kind || 'info'}`;
    banner.hidden = false;
    const action = $('banner-action');
    if (actionLabel) {
      action.hidden = false;
      action.textContent = actionLabel;
      action.onclick = () => { $('settings').open = true; };
    } else {
      action.hidden = true;
      action.onclick = null;
    }
  }

  function hideBanner() {
    $('banner').hidden = true;
  }

  function errorMessage(err) {
    if (!err) return 'Unknown error.';
    if (err.kind === 'auth') {
      return 'API key missing or rejected (401). Paste a valid Gateway key in Settings and reconnect.';
    }
    if (err.kind === 'notfound') {
      return 'Endpoint not found (404). This Gateway build may not expose that route — see gui/README.md.';
    }
    if (err.kind === 'network') return err.message;
    return err.message || `Request failed (${err.status || 'network'})`;
  }

  function setUpdated(panel) {
    const node = document.querySelector(`[data-updated="${panel}"]`);
    if (node) node.textContent = `updated ${fmtTime(new Date().toISOString())}`;
  }

  function clearError(panel) {
    const node = document.querySelector(`[data-error="${panel}"]`);
    if (node) {
      node.hidden = true;
      node.textContent = '';
    }
    const retry = document.querySelector(`[data-retry="${panel}"]`);
    if (retry) retry.hidden = true;
  }

  function showError(panel, message) {
    const node = document.querySelector(`[data-error="${panel}"]`);
    if (node) {
      node.textContent = message;
      node.hidden = false;
    }
    const retry = document.querySelector(`[data-retry="${panel}"]`);
    if (retry) retry.hidden = false;
  }

  // ---------------------------------------------------------------- storage

  function loadConfig() {
    try {
      const parsed = JSON.parse(sessionStorage.getItem(CONFIG_KEY) || '{}');
      state.config = {
        base: parsed.base || '',
        header: parsed.header === 'bearer' ? 'bearer' : 'x-api-key',
        refresh: num(parsed.refresh, 10000),
      };
    } catch (err) {
      state.config = { base: '', header: 'x-api-key', refresh: 10000 };
    }
    try {
      state.key = sessionStorage.getItem(KEY_KEY) || '';
    } catch (err) {
      state.key = '';
    }
  }

  function saveConfig() {
    try {
      sessionStorage.setItem(CONFIG_KEY, JSON.stringify(state.config));
    } catch (err) {
      /* private mode / disabled storage: the UI still works for this page load */
    }
  }

  function saveKey() {
    try {
      if (state.key) sessionStorage.setItem(KEY_KEY, state.key);
      else sessionStorage.removeItem(KEY_KEY);
    } catch (err) {
      /* ignore */
    }
  }

  // ---------------------------------------------------------------- forms

  function applyConfig() {
    GatewayAPI.configure({
      base: state.config.base,
      key: state.key,
      header: state.config.header,
    });
  }

  function readForm() {
    const base = $('gateway-url').value.trim();
    if (base) {
      try {
        const parsed = new URL(base);
        if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') throw new Error('bad protocol');
      } catch (err) {
        showBanner('Gateway URL must be an http(s) URL (or blank for same origin).', 'error');
        return null;
      }
    }
    state.config = {
      base,
      header: $('auth-header').value === 'bearer' ? 'bearer' : 'x-api-key',
      refresh: num($('refresh-select').value, 10000),
    };
    state.key = $('api-key').value;
    applyConfig();
    saveConfig();
    saveKey();
    return true;
  }

  function fillForm() {
    $('gateway-url').value = state.config.base;
    $('auth-header').value = state.config.header;
    $('refresh-select').value = String(state.config.refresh);
    $('api-key').value = state.key;
  }

  function startTimer() {
    if (state.timer) clearInterval(state.timer);
    state.timer = null;
    if (state.config.refresh > 0) {
      state.timer = setInterval(() => {
        if (!document.hidden) connect({ silent: true });
      }, state.config.refresh);
    }
  }

  // ---------------------------------------------------------------- rendering: health

  function renderHealth(health, ready, version) {
    const healthData = health || {};
    const readyData = ready && ready.status ? ready : null;
    const versionData = version || {};

    let ok = String(healthData.status || 'ok').toLowerCase() === 'ok';
    let summary = healthData.service
      ? `${healthData.status} — ${healthData.service}`
      : String(healthData.status || 'unknown');

    if (readyData) {
      if (String(readyData.status).toLowerCase() !== 'ok') {
        ok = false;
        summary = `Not ready: ${readyData.reason || 'no healthy workers'} (${readyData.healthy_nodes || 0}/${readyData.total_nodes || 0})`;
      } else {
        summary += ` · ready ${readyData.healthy_nodes}/${readyData.total_nodes}`;
      }
    }

    $('health-status').className = `pill pill-${ok ? 'ok' : 'error'}`;
    $('health-status').textContent = ok ? 'operational' : 'degraded';
    $('health-summary').textContent = summary;
    $('health-version').textContent = healthData.version || versionData.version || '—';
    $('health-ready').textContent = readyData
      ? `${readyData.healthy_nodes ?? '—'}/${readyData.total_nodes ?? '—'}`
      : '—';
    $('health-contract').textContent = versionData.contract_version || '—';
    $('health-mode').textContent = healthData.mock ? 'mock' : 'live';

    state.health = healthData;
    state.ready = readyData;
    state.version = versionData;
  }

  function renderHealthError(err) {
    $('health-status').className = 'pill pill-error';
    $('health-status').textContent = 'offline';
    $('health-summary').textContent = errorMessage(err);
    $('health-version').textContent = '—';
    $('health-ready').textContent = '—';
    $('health-contract').textContent = '—';
    $('health-mode').textContent = '—';
  }

  // ---------------------------------------------------------------- rendering: nodes

  function nodeList(data) {
    if (Array.isArray(data)) return data;
    if (data && Array.isArray(data.nodes)) return data.nodes;
    if (data && Array.isArray(data.items)) return data.items;
    return [];
  }

  function renderNodes(data) {
    const nodes = nodeList(data);
    const healthy = nodes.filter((node) => node.healthy === true).length;

    $('fleet-summary').className = `pill pill-${nodes.length && healthy === nodes.length ? 'ok' : healthy ? 'warn' : 'error'}`;
    $('fleet-summary').textContent = nodes.length ? `${healthy}/${nodes.length} healthy` : 'no nodes';
    $('fleet-text').textContent = nodes.length
      ? `${healthy} healthy, ${nodes.length - healthy} not healthy`
      : 'No registered workers.';

    $('fleet-nodes').innerHTML = nodes.length
      ? nodes.map((node) => {
        const isHealthy = node.healthy === true;
        return `<span class="mini-item"><span class="dot dot-${isHealthy ? 'ok' : 'error'}"></span>${esc(node.node_id || node.id || '—')}</span>`;
      }).join('')
      : '<span class="hint">No nodes registered.</span>';

    $('nodes-body').innerHTML = nodes.length
      ? nodes.map((node) => {
        const capacity = [
          node.max_layers != null ? `${node.max_layers} layers` : null,
          node.max_model_bytes != null ? formatBytes(node.max_model_bytes) : null,
        ].filter(Boolean).join(' · ') || '—';
        const extras = [
          node.cpu_cores != null ? `${node.cpu_cores} CPU` : null,
          node.ram_bytes != null ? formatBytes(node.ram_bytes) : null,
        ].filter(Boolean).join(' · ');
        return `<tr>
          <td><span class="mono">${esc(node.node_id || node.id || '—')}</span></td>
          <td>${pill(node.healthy === true ? 'healthy' : 'unhealthy', node.healthy === true ? 'healthy' : 'unhealthy')}</td>
          <td>${esc(node.transport || '—')}</td>
          <td title="${esc(extras)}">${esc(capacity)}</td>
          <td class="mono small">${esc(node.url || '—')}</td>
          <td class="small">${esc(fmtAge(node.last_checked))}</td>
        </tr>`;
      }).join('')
      : '<tr><td colspan="6" class="empty">No nodes registered with the Gateway.</td></tr>';

    setUpdated('nodes');
  }

  // ---------------------------------------------------------------- rendering: jobs

  function jobList(data) {
    if (Array.isArray(data)) return data;
    if (data && Array.isArray(data.jobs)) return data.jobs;
    if (data && Array.isArray(data.items)) return data.items;
    return [];
  }

  function auditToJob(entry) {
    const status = Number(entry.status) >= 500 ? 'failed'
      : Number(entry.status) >= 400 ? 'error' : 'completed';
    return {
      job_id: entry.request_id || entry.id || '—',
      model_id: entry.model || '—',
      node_id: entry.node_id || '—',
      status,
      created_at: entry.timestamp || entry.created_at,
      duration_ms: entry.duration_ms,
      tokens_per_second: null,
      detail: [entry.method || 'GET', entry.path || ''].filter(Boolean).join(' ') || '—',
      error: entry.error_code || '',
      audit: true,
    };
  }

  async function loadJobs() {
    try {
      const data = await GatewayAPI.request('/api/jobs');
      renderJobs(data, false);
      return;
    } catch (err) {
      // Only a genuinely missing route (older Gateway build) falls back. Auth
      // failures (401, including strict-mode admin gating) and gateway errors
      // are surfaced instead of being retried on a different path.
      if (err.kind !== 'notfound') throw err;
    }
    // No /api/jobs route: fall back to the audit tail (recent HTTP requests).
    const audit = await GatewayAPI.request('/api/audit?limit=10');
    const entries = Array.isArray(audit) ? audit : (audit.entries || []);
    renderJobs(entries.map(auditToJob), true);
  }

  function renderJobs(data, fromAudit) {
    const jobs = jobList(data);
    // The Gateway's /api/jobs is audit-derived and completed-only in v1.0, so it
    // must not be labelled "Active jobs" or have its rows filtered to active.
    const auditDerived = fromAudit
      || (data && data.source === 'audit')
      || (data && data.completed_only === true)
      || jobs.some((job) => job.audit === true);
    const active = jobs.filter((job) => ACTIVE_STATUSES.has(String(job.status || '').toLowerCase()));

    $('jobs-title').textContent = auditDerived ? 'Recent requests' : 'Active jobs';
    const note = $('jobs-note');
    if (auditDerived) {
      note.hidden = false;
      note.textContent = fromAudit
        ? 'This Gateway exposes no /api/jobs route, so the last 10 audit entries are shown (completed HTTP requests, not queued inference jobs). Add GET /api/jobs for a job stream.'
        : `v1.0 Gateway has no job queue (each request completes in one attempt), so this shows the newest ${jobs.length} completed inference attempt${jobs.length === 1 ? '' : 's'} from the audit ring. There is no in-flight or queued job list, and throughput is not measured.`;
    } else {
      note.hidden = true;
      note.textContent = '';
    }

    const rows = (auditDerived ? jobs : active.length ? active : jobs)
      .slice(0, 50)
      .map((job) => {
        const status = job.status || 'unknown';
        const throughput = job.tokens_per_second != null
          ? `${num(job.tokens_per_second).toFixed(1)} tok/s` : '—';
        const detail = job.error || job.detail || (job.audit ? 'audit entry' : '—');
        return `<tr class="${status === 'failed' || status === 'error' ? 'row-error' : ''}">
          <td><span class="mono small">${esc(job.job_id || job.id || '—')}</span></td>
          <td>${esc(job.model_id || job.model || '—')}</td>
          <td><span class="mono small">${esc(job.node_id || job.node || '—')}</span></td>
          <td>${pill(status, status)}</td>
          <td class="small">${esc(fmtAge(job.created_at || job.started_at))}</td>
          <td class="small">${esc(throughput)}</td>
          <td class="small" title="${esc(detail)}">${esc(String(detail).slice(0, 120))}</td>
        </tr>`;
      }).join('');

    $('jobs-body').innerHTML = rows
      || `<tr><td colspan="7" class="empty">${auditDerived ? 'No recent completed requests.' : 'No active jobs.'}</td></tr>`;
    setUpdated('jobs');
  }

  // ---------------------------------------------------------------- rendering: plugin

  function renderPlugin(plugin) {
    const data = plugin || {};
    const configured = data.configured === true;
    const required = data.required === true;
    const name = data.name || data.plugin || 'AF_XDP';

    $('plugin-body').innerHTML = `
      <div class="plugin-head">
        <span class="plugin-name">${esc(name)}</span>
        ${pill(configured ? 'configured' : 'not configured', configured ? 'configured' : 'not configured')}
        ${required ? pill('required', 'required') : pill('optional', 'optional')}
      </div>
      <dl class="facts facts-grid">
        <div><dt>Transport</dt><dd>${esc(data.transport || '—')}</dd></div>
        <div><dt>Required</dt><dd>${required ? 'yes' : 'no'}</dd></div>
        <div><dt>Configured</dt><dd>${configured ? 'yes' : 'no'}</dd></div>
        <div><dt>Fallback</dt><dd>${esc(data.fallback || 'ggml-rpc')}</dd></div>
      </dl>
      <p class="plugin-note">${esc(data.note || 'The optional AF_XDP plugin is not required; the core runs without it.')}</p>
    `;
    setUpdated('plugin');
  }

  // ---------------------------------------------------------------- rendering: FL

  function extractRound(data) {
    if (!data || typeof data !== 'object') return null;
    const candidates = [data.round, data.current_round, data.latest_round];
    for (const candidate of candidates) {
      if (candidate && typeof candidate === 'object') return candidate;
    }
    const coordinator = data.coordinator_status;
    if (coordinator && typeof coordinator === 'object') {
      if (coordinator.round && typeof coordinator.round === 'object') return coordinator.round;
      if (Array.isArray(coordinator.rounds) && coordinator.rounds.length) {
        return coordinator.rounds[coordinator.rounds.length - 1];
      }
    }
    if (Array.isArray(data.rounds) && data.rounds.length) {
      return data.rounds[data.rounds.length - 1];
    }
    // A bare round object (no envelope) is accepted when it carries round
    // identity and round fields; a status envelope (enabled/state/...) is not.
    if ((data.round_id || data.id)
        && (data.strategy || Array.isArray(data.participants)
            || data.accepted !== undefined || data.dimension !== undefined)) {
      return data;
    }
    return null;
  }

  function participantList(round) {
    const raw = round.participants;
    if (Array.isArray(raw)) {
      return raw.map((item) => typeof item === 'string'
        ? item
        : (item.client_id || item.id || item.name || '—'));
    }
    if (typeof raw === 'string') return raw.split(',').map((s) => s.trim()).filter(Boolean);
    return [];
  }

  function roundProgress(round) {
    let received = num(
      round.updates_received
      ?? round.accepted
      ?? (round.progress && round.progress.updates_received)
      ?? (round.updates && round.updates.received),
      0
    );
    let expected = num(
      round.updates_expected
      ?? round.expected
      ?? (round.progress && round.progress.updates_expected)
      ?? (round.updates && round.updates.expected),
      0
    );
    if (!expected) expected = participantList(round).length;
    if (!expected) return null;
    const pct = Math.max(0, Math.min(100, (received / expected) * 100));
    return { received, expected, pct };
  }

  function renderFederation(data) {
    const status = data || {};
    const round = extractRound(status);

    if (!round) {
      $('fl-status').className = `pill pill-${status.enabled ? 'warn' : 'muted'}`;
      $('fl-status').textContent = status.enabled ? 'no round' : 'disabled';
      $('fl-summary').textContent = status.enabled
        ? `Coordinator ${status.state || 'available'}; no active round detail returned.`
        : `Federation ${status.state || 'disabled'}${status.reason ? `: ${status.reason}` : ''}.`;
      $('fl-round').textContent = '—';
      $('fl-progress').textContent = '—';
      $('federation-body').innerHTML = `
        <p class="empty">${status.enabled
          ? 'No active FL round is exposed by this Gateway build. The federation endpoint is configured; add GET /api/federation/rounds/latest (or include a round in /api/federation/status) to show round progress.'
          : 'Federation is not configured on this Gateway. Set GATEWAY_FEDERATION_URL or GATEWAY_CONTROL_PLANE_URL to enable FL Beta.'}</p>
      `;
      setUpdated('federation');
      return;
    }

    const id = round.round_id || round.id || '—';
    const progress = roundProgress(round);
    $('fl-status').className = `pill pill-${pillFor(round.status)}`;
    $('fl-status').textContent = round.status || 'unknown';
    $('fl-summary').textContent = `${id} · ${round.strategy || 'strategy —'}`;
    $('fl-round').textContent = id;
    $('fl-progress').textContent = progress
      ? `${progress.received}/${progress.expected} updates`
      : '—';

    $('federation-body').innerHTML = `
      <div class="round-head">
        <div>
          <p class="round-id mono">${esc(id)}</p>
          <p class="hint">${esc(round.base_model || 'base model —')} · dim ${esc(round.dimension ?? '—')} · f=${esc(round.f ?? '—')} · m=${esc(round.m ?? '—')}</p>
        </div>
        ${pill(round.status || 'unknown', round.status || 'unknown')}
      </div>
      ${progress ? `
        <div class="progress" role="progressbar" aria-valuemin="0" aria-valuemax="100"
             aria-valuenow="${Math.round(progress.pct)}">
          <span style="width:${progress.pct}%"></span>
        </div>
        <p class="hint">${progress.received}/${progress.expected} updates received</p>
      ` : ''}
      <div class="participants">
        ${participantList(round).map((name) => `<span class="chip">${esc(name)}</span>`).join('') || '<span class="hint">No participants listed.</span>'}
      </div>
      <dl class="facts facts-grid">
        <div><dt>Started</dt><dd>${esc(fmtTime(round.started_at || round.created_at))}</dd></div>
        <div><dt>Updated</dt><dd>${esc(fmtTime(round.updated_at))}</dd></div>
        <div><dt>Artifact</dt><dd class="mono small" title="${esc(round.artifact_digest || round.digest || '')}">${esc(String(round.artifact_digest || round.digest || '—').slice(0, 24))}</dd></div>
        <div><dt>Error</dt><dd>${esc(round.error || '—')}</dd></div>
      </dl>
      ${round.error ? `<p class="error">${esc(round.error)}</p>` : ''}
    `;
    setUpdated('federation');
  }

  // ---------------------------------------------------------------- rendering: metrics

  function parsePrometheus(text) {
    const rows = [];
    for (const rawLine of String(text).split('\n')) {
      const line = rawLine.trim();
      if (!line || line.startsWith('#')) continue;
      const match = line.match(/^([a-zA-Z_:][a-zA-Z0-9_:]*)(\{[^}]*\})?\s+(\S+)/);
      if (!match) continue;
      const value = Number(match[3]);
      if (!Number.isFinite(value)) continue;
      rows.push({ name: match[1], labels: match[2] || '', value });
    }
    return rows;
  }

  function metricsFromJson(data) {
    if (Array.isArray(data)) {
      return data.map((item) => ({
        name: item.name || item.metric || '—',
        labels: item.labels || '',
        value: num(item.value, NaN),
      })).filter((row) => Number.isFinite(row.value));
    }
    if (data && Array.isArray(data.metrics)) return metricsFromJson({ metrics: data.metrics });
    if (data && typeof data === 'object') {
      const rows = [];
      const walk = (value, prefix) => {
        if (Array.isArray(value)) {
          value.forEach((item, index) => walk(item, `${prefix}[${index}]`));
          return;
        }
        if (value && typeof value === 'object') {
          const entries = Object.entries(value);
          const flat = entries.length > 0
            && entries.every(([, item]) => typeof item === 'number');
          if (flat) {
            for (const [key, item] of entries) {
              rows.push({ name: prefix || key, labels: '', value: num(item, NaN) });
            }
            return;
          }
          for (const [key, item] of entries) walk(item, prefix ? `${prefix}_${key}` : key);
          return;
        }
        if (typeof value === 'number' && Number.isFinite(value)) {
          rows.push({ name: prefix || 'value', labels: '', value });
        }
      };
      walk(data, '');
      return rows;
    }
    return [];
  }

  function renderMetrics(data) {
    let rows;
    let source;
    let raw = '';

    if (typeof data === 'string') {
      rows = parsePrometheus(data);
      source = 'Prometheus exposition (/metrics)';
      raw = data;
    } else {
      rows = metricsFromJson(data);
      source = 'JSON metrics';
      raw = JSON.stringify(data, null, 2);
    }

    rows.sort((a, b) => b.value - a.value);
    const top = rows.slice(0, 25);
    $('metrics-source').textContent = `${source} · ${rows.length} series${top.length < rows.length ? ` · showing top ${top.length}` : ''}`;
    $('metrics-raw').textContent = raw || '—';

    $('metrics-body').innerHTML = top.length
      ? top.map((row) => `<tr>
          <td class="mono small">${esc(row.name)}</td>
          <td class="mono small">${esc(row.labels || '—')}</td>
          <td class="num">${Number.isFinite(row.value) ? row.value.toLocaleString(undefined, { maximumFractionDigits: 3 }) : '—'}</td>
        </tr>`).join('')
      : '<tr><td colspan="3" class="empty">No numeric metrics returned.</td></tr>';

    setUpdated('metrics');
  }

  // ---------------------------------------------------------------- loading panels

  async function loadNodes() {
    const { data } = await GatewayAPI.load('nodes');
    renderNodes(data);
  }

  async function loadPlugin() {
    const { data } = await GatewayAPI.load('plugin');
    renderPlugin(data);
  }

  async function loadFederation() {
    let data;
    ({ data } = await GatewayAPI.load('federation'));
    if (!extractRound(data)) {
      try {
        const extra = await GatewayAPI.request('/api/federation/rounds/latest');
        // The route is 200 with round:null when the coordinator has no round
        // (v1.0 federationd exposes no listing). Merge only a real round, so a
        // no-round envelope cannot masquerade as a round object.
        const round = extractRound(extra);
        if (round) data = { ...data, round };
      } catch (err) {
        if (err.kind !== 'notfound') throw err;
      }
    }
    renderFederation(data);
  }

  async function loadMetrics() {
    const { data } = await GatewayAPI.load('metrics');
    renderMetrics(data);
  }

  const LOADERS = {
    nodes: loadNodes,
    jobs: loadJobs,
    plugin: loadPlugin,
    federation: loadFederation,
    metrics: loadMetrics,
  };

  function idlePanels(message) {
    $('nodes-body').innerHTML = `<tr><td colspan="6" class="empty">${esc(message)}</td></tr>`;
    $('jobs-body').innerHTML = `<tr><td colspan="7" class="empty">${esc(message)}</td></tr>`;
    $('plugin-body').innerHTML = `<p class="empty">${esc(message)}</p>`;
    $('federation-body').innerHTML = `<p class="empty">${esc(message)}</p>`;
    $('metrics-body').innerHTML = `<tr><td colspan="3" class="empty">${esc(message)}</td></tr>`;
    $('metrics-raw').textContent = '—';
  }

  // ---------------------------------------------------------------- connect

  async function connect(options = {}) {
    if (state.busy) return;
    state.busy = true;
    if (!options.silent) {
      setBadge('Connecting…', 'muted');
      hideBanner();
    }

    try {
      const health = await GatewayAPI.load('health');
      state.health = health.data;

      if (health.data && health.data.mock && !state.key) {
        state.key = 'demo-key';
        $('api-key').value = state.key;
        applyConfig();
        saveKey();
        showBanner(
          'Mock mode detected. Using the demo key demo-key; point Settings at a live Gateway and paste your own key for real cluster state.',
          'info',
          'Open settings'
        );
      }

      if (!state.key) {
        setBadge('Waiting for API key', 'warn');
        showBanner(
          'Enter the Gateway API key in Settings to load nodes, jobs, plugins, FL Beta, and metrics.',
          'info',
          'Open settings'
        );
        idlePanels('Waiting for the API key.');
        return;
      }

      let ready = null;
      let version = null;
      try {
        ready = await GatewayAPI.request('/ready');
      } catch (err) {
        ready = null;
        state.readyError = err;
      }
      try {
        version = await GatewayAPI.request('/version');
      } catch (err) {
        version = null;
      }

      renderHealth(health.data, ready, version);

      const entries = await Promise.all(Object.entries(LOADERS).map(async ([name, loader]) => {
        try {
          await loader();
          return [name, null];
        } catch (err) {
          renderPanelError(name, err);
          return [name, err];
        }
      }));

      const failed = entries.filter(([, err]) => err);
      if (failed.length === entries.length) {
        setBadge('Unreachable', 'error');
        showBanner(`All protected endpoints failed. ${errorMessage(failed[0][1])}`, 'error');
      } else if (failed.length) {
        setBadge('Partial', 'warn');
        showBanner(
          `${failed.length} panel(s) could not load. See the panel messages; auth or missing routes are the usual causes.`,
          'warn'
        );
      } else {
        setBadge(health.data.mock ? 'Mock · demo' : 'Live', 'ok');
      }
    } catch (err) {
      setBadge('Offline', 'error');
      renderHealthError(err);
      showBanner(errorMessage(err), 'error');
    } finally {
      state.busy = false;
      if (!options.silent) setUpdated('health');
    }
  }

  function renderPanelError(panel, err) {
    showError(panel, errorMessage(err));
    if (panel === 'jobs') {
      const note = $('jobs-note');
      if (err.kind === 'notfound') {
        note.hidden = false;
        note.textContent = 'No /api/jobs or /api/audit route is available. Ask the Gateway operator to add GET /api/jobs (API key) for a job stream.';
      } else if (err.kind === 'auth') {
        note.hidden = false;
        note.textContent = 'Jobs/audit requires a valid API key' + (err.status === 401 ? ' (and X-Admin-Key if GATEWAY_ADMIN_KEY is set).' : '.');
      }
      // Do not leave the panel claiming a job stream when neither route worked.
      $('jobs-title').textContent = 'Jobs unavailable';
    }
  }

  // ---------------------------------------------------------------- events

  function bindEvents() {
    $('refresh-btn').addEventListener('click', () => connect());
    $('save-settings').addEventListener('click', () => {
      if (!readForm()) return;
      startTimer();
      connect();
    });
    $('forget-key').addEventListener('click', () => {
      state.key = '';
      $('api-key').value = '';
      applyConfig();
      saveKey();
      connect();
    });
    $('show-key').addEventListener('click', () => {
      const input = $('api-key');
      input.type = input.type === 'password' ? 'text' : 'password';
      $('show-key').textContent = input.type === 'password' ? 'Show' : 'Hide';
    });
    document.querySelectorAll('[data-retry]').forEach((button) => {
      button.addEventListener('click', () => {
        const loader = LOADERS[button.dataset.retry];
        if (loader) {
          clearError(button.dataset.retry);
          loader().catch((err) => renderPanelError(button.dataset.retry, err));
        }
      });
    });
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && state.config.refresh > 0 && !state.busy) connect({ silent: true });
    });
  }

  function init() {
    loadConfig();
    fillForm();
    applyConfig();
    bindEvents();
    startTimer();
    connect();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();