// Sample: point at a Gateway (mock or real) and complete one chat.
import { Client } from "../src/index.js";

const base = process.env.MAHWAWK_GATEWAY_URL ?? "http://127.0.0.1:8000";
const key = process.env.MAHWAWK_API_KEY;
const client = new Client(base, { apiKey: key });

console.log("health:", await client.health());
console.log("version:", await client.version());
console.log("models:", await client.modelIds());
const reply = await client.chatCompletion(
  [{ role: "user", content: "hello" }],
  { maxTokens: 64 },
);
console.log("reply:", reply.choices[0].message.content);
console.log("usage:", reply.usage);
