// Smoke tests for the thin Gateway client against the shared mock.
import test from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { Client, ApiError } from "../src/index.js";

const mockPath = fileURLToPath(new URL("../../mockgateway/mock_gateway.py", import.meta.url));

function startMock(args) {
  return new Promise((resolve, reject) => {
    const child = spawn("python3", [mockPath, "--port", "0", ...args], { stdio: ["ignore", "pipe", "pipe"] });
    let buffer = "";
    const timer = setTimeout(() => reject(new Error("mock timed out")), 5000);
    child.stdout.on("data", (chunk) => {
      buffer += chunk.toString();
      const line = buffer.split("\n")[0];
      try {
        const payload = JSON.parse(line);
        clearTimeout(timer);
        resolve({ child, url: payload.url });
      } catch {
        // wait for the full JSON line
      }
    });
    child.on("exit", (code) => reject(new Error(`mock exited with ${code}`)));
  });
}

test("health, version, models, chat and streaming parity", async (t) => {
  const mock = await startMock(["--api-key", "test-key"]);
  t.after(() => mock.child.kill());
  const client = new Client(mock.url, { apiKey: "test-key" });

  const health = await client.health();
  assert.equal(health.status, "ok");
  assert.equal(health.contract_version, "1.0.0");

  const version = await client.version();
  assert.equal(version.contract_version, "1.0.0");

  assert.ok((await client.modelIds()).includes("mock-model"));

  const messages = [{ role: "user", content: "parity" }];
  const reply = await client.chatCompletion(messages, { model: "mock-model", maxTokens: 32 });
  assert.match(reply.choices[0].message.content, /^Mock reply:/);
  assert.equal(reply.usage.total_tokens, reply.usage.prompt_tokens + reply.usage.completion_tokens);

  const streamed = await client.chatStreamText(messages, { model: "mock-model", maxTokens: 32 });
  assert.equal(streamed, reply.choices[0].message.content);
});

test("missing key returns 401 and 503 is not retried", async (t) => {
  const auth = await startMock(["--api-key", "test-key"]);
  const failing = await startMock(["--api-key", "test-key", "--fail-first-chats", "1"]);
  t.after(() => {
    auth.child.kill();
    failing.child.kill();
  });

  await assert.rejects(
    new Client(auth.url).chatCompletion([{ role: "user", content: "x" }], { maxTokens: 8 }),
    (error) => error instanceof ApiError && error.status === 401 && error.code === "invalid_api_key",
  );

  const client = new Client(failing.url, { apiKey: "test-key" });
  await assert.rejects(
    client.chatCompletion([{ role: "user", content: "x" }], { maxTokens: 8 }),
    (error) => error instanceof ApiError && error.status === 503,
  );
  const stats = await (await fetch(`${failing.url}/__mock/stats`)).json();
  assert.equal(stats.chat_attempts, 1, "client must not retry the failed chat");
  assert.ok((await client.chatCompletion([{ role: "user", content: "ok" }], { maxTokens: 8 })).choices);
});

test("optional status endpoints return null when omitted", async (t) => {
  const mock = await startMock(["--omit-status"]);
  t.after(() => mock.child.kill());
  const client = new Client(mock.url);
  assert.equal(await client.nodes(), null);
  assert.equal(await client.federationStatus(), null);
  assert.equal(await client.pluginStatus(), null);
});
