'use strict';

/**
 * Static demo deck + server-side proxy for the Mohawk Fabric walkthrough.
 *
 * The browser never receives the Gateway API key: /demo/chat, /demo/health,
 * /demo/models, and /demo/nodes forward to the Gateway with the key from
 * GATEWAY_API_KEY. Run this from the repo root or docs/demo; it serves the
 * files next to server.js.
 *
 * Required env:
 *   GATEWAY_API_KEY   a Gateway client key (>=16 chars in the Gateway)
 * Optional:
 *   GATEWAY_URL      default http://127.0.0.1:18000
 *   PORT             default 18020
 */

const http = require('http');
const fs = require('fs');
const path = require('path');

const ROOT = __dirname;
const GATEWAY_URL = process.env.GATEWAY_URL || 'http://127.0.0.1:18000';
const API_KEY = process.env.GATEWAY_API_KEY || '';
const PORT = Number(process.env.PORT || 18020);
const HOST = process.env.HOST || '127.0.0.1';

if (!API_KEY) {
  console.error('GATEWAY_API_KEY is required (demo key; do not use a production secret here)');
  process.exit(1);
}

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.txt': 'text/plain; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.gif': 'image/gif',
  '.mp4': 'video/mp4',
  '.webm': 'video/webm'
};

function sendJson(res, status, value) {
  const body = JSON.stringify(value);
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(body);
}

function proxyToGateway(req, res, pathName, method, body) {
  const url = new URL(pathName, GATEWAY_URL);
  const headers = {
    accept: 'application/json, text/plain, */*',
    'x-api-key': API_KEY
  };
  if (body) {
    headers['content-type'] = 'application/json';
    headers['content-length'] = String(Buffer.byteLength(body));
  }

  const upstream = http.request(
    url,
    { method, headers },
    (up) => {
      res.writeHead(up.statusCode || 502, {
        'Content-Type': up.headers['content-type'] || 'application/json; charset=utf-8',
        'Cache-Control': 'no-store'
      });
      up.pipe(res);
    }
  );

  upstream.on('error', (err) => {
    if (!res.headersSent) sendJson(res, 502, { error: { code: 'gateway_unreachable', message: err.message } });
    else res.destroy();
  });

  if (body) upstream.write(body);
  upstream.end();
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url, `http://${req.headers.host || 'localhost'}`);
  const pathname = url.pathname;

  if (pathname === '/demo/health') {
    proxyToGateway(req, res, '/health', 'GET', null);
    return;
  }
  if (pathname === '/demo/models') {
    proxyToGateway(req, res, '/v1/models', 'GET', null);
    return;
  }
  if (pathname === '/demo/nodes') {
    proxyToGateway(req, res, '/api/nodes', 'GET', null);
    return;
  }
  if (pathname === '/demo/chat') {
    if (req.method !== 'POST') {
      sendJson(res, 405, { error: { code: 'method_not_allowed', message: 'Use POST /demo/chat' } });
      return;
    }
    let body = '';
    req.on('data', (chunk) => { body += chunk; });
    req.on('end', () => {
      if (!body) {
        sendJson(res, 400, { error: { code: 'invalid_request', message: 'Empty request body' } });
        return;
      }
      try {
        JSON.parse(body);
      } catch {
        sendJson(res, 400, { error: { code: 'invalid_json', message: 'Request body must be JSON' } });
        return;
      }
      proxyToGateway(req, res, '/v1/chat/completions', 'POST', body);
    });
    return;
  }

  let relPath = decodeURIComponent(pathname === '/' ? '/index.html' : pathname);
  if (relPath.includes('\0')) {
    res.writeHead(400); res.end('Bad request'); return;
  }
  const filePath = path.resolve(ROOT, '.' + relPath);
  if (filePath !== ROOT && !filePath.startsWith(ROOT + path.sep)) {
    res.writeHead(403); res.end('Forbidden'); return;
  }
  fs.stat(filePath, (err, stat) => {
    if (err || !stat.isFile()) {
      res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end('Not found');
      return;
    }
    res.writeHead(200, {
      'Content-Type': MIME[path.extname(filePath).toLowerCase()] || 'application/octet-stream',
      'Cache-Control': 'no-cache'
    });
    fs.createReadStream(filePath).pipe(res);
  });
});

server.listen(PORT, HOST, () => {
  console.log(`Mohawk demo deck: http://${HOST}:${PORT}/`);
  console.log(`Proxying demo endpoints to ${GATEWAY_URL}`);
});