#!/usr/bin/env python3
"""Headless smoke test for the Mohawk Fabric operator dashboard.

Starts gui/mock_server.py on an ephemeral port, then asserts:
  * the served HTML/JS/CSS are the dashboard (no external assets),
  * public endpoints (/health, /ready, /version, /metrics) return 200,
  * protected endpoints require a key (401 without/wrong, 200 with),
  * /api/nodes, /api/plugin/status, /api/federation/status,
    /api/federation/rounds/latest, /api/jobs and /api/audit return the expected
    JSON shapes/fields,
  * auth works with both X-API-Key and Authorization: Bearer.

With --browser, also drives the real page in headless Chromium (requires the
Python `playwright` package plus a installed Chromium) and screenshots it.
Without playwright, the HTTP/HTML assertions are the smoke check.
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

GUI_DIR = Path(__file__).resolve().parent
MOCK_SERVER = GUI_DIR / "mock_server.py"
API_KEY = "demo-key"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Client:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")

    def request(self, path: str, key: str | None = None, bearer: bool = False):
        headers = {"Accept": "application/json"}
        if key:
            headers["Authorization" if bearer else "X-API-Key"] = f"Bearer {key}" if bearer else key
        request = urllib.request.Request(self.base + path, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def json(self, path: str, **kwargs):
        status, _, body = self.request(path, **kwargs)
        require(status == 200, f"GET {path} expected 200, got {status}: {body[:200]!r}")
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise AssertionError(f"GET {path} returned non-JSON: {body[:200]!r}") from exc


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--browser", action="store_true",
                        help="also drive the page in headless Chromium (needs playwright + Chromium)")
    parser.add_argument("--screenshot", type=Path,
                        default=GUI_DIR / "screenshots" / "dashboard-mock.png",
                        help="screenshot path used with --browser")
    parser.add_argument("--keep-server", action="store_true", help="do not stop the mock server on exit")
    args = parser.parse_args()

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    process = subprocess.Popen(
        [sys.executable, str(MOCK_SERVER), "--host", "127.0.0.1", "--port", str(port),
         "--api-key", API_KEY, "--quiet"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    results: list[tuple[bool, str, str]] = []

    def check(name: str, fn) -> None:
        try:
            detail = fn()
            results.append((True, name, detail or ""))
            print(f"PASS  {name}" + (f" — {detail}" if detail else ""))
        except Exception as exc:  # noqa: BLE001 - smoke runner reports every failure
            results.append((False, name, str(exc)))
            print(f"FAIL  {name} — {exc}")

    # wait for the mock server
    ready = False
    deadline = time.time() + 10
    while time.time() < deadline:
        if process.poll() is not None:
            break
        try:
            status, _, body = Client(base).request("/health")
            if status == 200:
                ready = True
                break
        except Exception:
            pass
        time.sleep(0.1)

    if not ready:
        stderr = process.stderr.read() if process.stderr else ""
        print(f"FAIL  mock server did not start — {stderr[:1000]}")
        process.terminate()
        return 1

    client = Client(base)

    def check_index() -> str:
        status, headers, body = client.request("/")
        require(status == 200, f"GET / expected 200, got {status}")
        require("text/html" in headers.get("Content-Type", ""), "index is not text/html")
        html = body.decode()
        for marker in ('<title>Mohawk Fabric', 'id="nodes-body"', 'id="jobs-body"',
                      'id="federation-body"', 'id="metrics-body"', 'js/api.js', 'js/app.js'):
            require(marker in html, f"index.html missing marker: {marker}")
        external = re.findall(r'(?:src|href)=["\']https?://', html)
        require(not external, f"index.html references external URLs: {external[:3]}")
        return f"{len(html)} bytes, self-contained"

    def check_assets() -> str:
        for path, ctype in (("/css/styles.css", "text/css"), ("/js/api.js", "javascript"),
                           ("/js/app.js", "javascript")):
            status, headers, body = client.request(path)
            require(status == 200, f"GET {path} expected 200, got {status}")
            require(ctype in headers.get("Content-Type", ""), f"{path} content-type {headers.get('Content-Type')}")
        api_js = client.request("/js/api.js")[2].decode()
        app_js = client.request("/js/app.js")[2].decode()
        require("X-API-Key" in api_js and "Bearer" in api_js, "api.js lacks auth header support")
        for endpoint in ("/api/nodes", "/api/plugin/status", "/api/federation/status",
                         "/api/federation/rounds/latest", "/api/jobs", "/api/audit"):
            require(endpoint in api_js or endpoint in app_js,
                    f"neither api.js nor app.js references {endpoint}")
        require("Active jobs" in app_js and "Recent requests" in app_js,
                "app.js lacks job fallback labeling")
        return "css/js 200; endpoints wired"

    def check_public() -> str:
        health = client.json("/health")
        require(health.get("status") == "ok", "health status != ok")
        require(health.get("mock") is True, "health mock flag missing")
        ready = client.json("/ready")
        require(ready.get("healthy_nodes", 0) >= 1, "ready reports no healthy nodes")
        require("healthy_nodes" in ready and "total_nodes" in ready, "ready shape missing counts")
        version = client.json("/version")
        require("Mohawk" in version.get("name", ""), "version name missing")
        status, _, body = client.request("/metrics")
        require(status == 200, f"/metrics expected 200, got {status}")
        text = body.decode()
        for metric in ("mohawk_gateway_http_requests_total", "mohawk_fl_updates_accepted"):
            require(metric in text, f"/metrics missing {metric}")
        return "health/ready/version/metrics 200"

    def check_auth() -> str:
        status, _, _ = client.request("/api/nodes")
        require(status == 401, f"/api/nodes without key expected 401, got {status}")
        status, _, _ = client.request("/api/nodes", key="wrong-key")
        require(status == 401, f"/api/nodes wrong key expected 401, got {status}")
        status, _, _ = client.request("/api/nodes", key=API_KEY, bearer=True)
        require(status == 200, f"/api/nodes Bearer key expected 200, got {status}")
        return "401 without/wrong key; 200 with X-API-Key and Bearer"

    def check_nodes() -> str:
        data = client.json("/api/nodes", key=API_KEY)
        nodes = data.get("nodes") if isinstance(data, dict) else data
        require(isinstance(nodes, list) and len(nodes) >= 1, "nodes missing or empty")
        for node in nodes:
            require("node_id" in node, "node missing node_id")
            require("healthy" in node, f"node {node.get('node_id')} missing healthy")
        require(data.get("count") == len(nodes), "count does not match nodes length")
        return f"{len(nodes)} nodes, count consistent"

    def check_plugin() -> str:
        data = client.json("/api/plugin/status", key=API_KEY)
        require("configured" in data, "plugin status missing configured")
        require("required" in data and data["required"] is False, "plugin must be optional (required=false)")
        require("note" in data, "plugin status missing note")
        return f"configured={data['configured']}, required=false"

    def check_federation() -> str:
        status = client.json("/api/federation/status", key=API_KEY)
        require("enabled" in status, "federation status missing enabled")
        round_data = client.json("/api/federation/rounds/latest", key=API_KEY)
        require(round_data.get("enabled") is True, "rounds/latest missing enabled=true")
        round = round_data.get("round")
        require(isinstance(round, dict), "rounds/latest round missing or not an object")
        require(round.get("round_id") == "fl-beta-0007", "unexpected round_id")
        require(round.get("status") == "running", "unexpected round status")
        require(round.get("accepted") == 2 and round.get("expected") == 3,
                "round progress should be 2/3")
        require(len(round.get("participants", [])) == 3, "round participants != 3")
        require(not round_data.get("reason"), "rounds/latest should not explain a missing round when one exists")
        return f"enabled={status['enabled']}, round {round['round_id']} {round['accepted']}/{round['expected']}"

    def check_jobs() -> str:
        data = client.json("/api/jobs", key=API_KEY)
        require(isinstance(data, dict) and isinstance(data.get("jobs"), list),
                "/api/jobs should return an object with a jobs array")
        jobs = data["jobs"]
        require(len(jobs) >= 1, "jobs missing or empty")
        statuses = {job.get("status") for job in jobs}
        require(statuses <= {"completed", "failed"}, f"unexpected job statuses: {statuses}")
        require(data.get("source") == "audit" and data.get("completed_only") is True,
                "/api/jobs should be audit-derived and completed_only (no queue)")
        require(data.get("count") == len(jobs), "count does not match jobs length")
        for job in jobs:
            require("job_id" in job and "model_id" in job, "job missing job_id/model_id")
            require(job.get("tokens_per_second") is None,
                    "job tokens_per_second should be null (not measured)")
        return f"{len(jobs)} jobs: {', '.join(sorted(statuses))}"

    def check_audit() -> str:
        data = client.json("/api/audit?limit=2", key=API_KEY)
        require(isinstance(data.get("entries"), list) and len(data["entries"]) == 2,
                "audit limit=2 did not return 2 entries")
        require("request_id" in data["entries"][0], "audit entry missing request_id")
        return f"{data['count']} entries returned for limit=2"

    def check_not_found() -> str:
        status, _, _ = client.request("/api/does-not-exist", key=API_KEY)
        require(status == 404, f"unknown /api path expected 404, got {status}")
        return "404 for unknown route"

    check("dashboard HTML is self-contained", check_index)
    check("CSS/JS assets and endpoint wiring", check_assets)
    check("public health/ready/version/metrics", check_public)
    check("API auth: 401 without/wrong key, 200 with both headers", check_auth)
    check("nodes shape and count", check_nodes)
    check("plugin status is optional", check_plugin)
    check("federation status + FL round detail", check_federation)
    check("active jobs shape", check_jobs)
    check("audit tail with limit", check_audit)
    check("unknown API route 404", check_not_found)

    screenshot_path = None
    if args.browser:
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except ImportError:
            print("SKIP  browser check (python-playwright not installed; HTTP assertions still ran)")
        else:
            def check_browser() -> str:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    page = browser.new_page(viewport={"width": 1440, "height": 1000})
                    page.goto(base + "/", wait_until="domcontentloaded", timeout=10000)
                    page.wait_for_selector("#nodes-body tr", timeout=10000)
                    page.wait_for_selector("#jobs-body tr", timeout=10000)
                    page.wait_for_selector("#federation-body .round-id", timeout=10000)
                    node_rows = page.locator("#nodes-body tr").count()
                    job_rows = page.locator("#jobs-body tr").count()
                    round_id = page.locator("#federation-body .round-id").inner_text()
                    require(node_rows >= 3, f"expected >=3 node rows, got {node_rows}")
                    require(job_rows >= 2, f"expected >=2 job rows, got {job_rows}")
                    require(round_id == "fl-beta-0007", f"unexpected rendered round id: {round_id}")
                    args.screenshot.parent.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(args.screenshot), full_page=False)
                    browser.close()
                return f"rendered {node_rows} nodes / {job_rows} jobs, round {round_id}; screenshot {args.screenshot}"

            check("headless browser renders dashboard and screenshots", check_browser)
            screenshot_path = args.screenshot

    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()

    failed = [item for item in results if not item[0]]
    print()
    if failed:
        print(f"GUI smoke: FAIL ({len(failed)}/{len(results)} checks failed)")
        for _, name, detail in failed:
            print(f"  - {name}: {detail}")
        return 1

    print(f"GUI smoke: PASS ({len(results)} checks)")
    if screenshot_path:
        print(f"Screenshot: {screenshot_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())