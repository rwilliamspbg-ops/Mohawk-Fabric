// Thin client for the Mohawk Fabric Gateway stable v1 subset.
//
// Uses the global fetch (Node 18+ / browsers). No retry policy: a 503 is
// surfaced as ApiError so the caller can apply an explicit policy.

export class ApiError extends Error {
  constructor(status, message, options = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = options.code ?? null;
    this.type = options.type ?? null;
    this.param = options.param ?? null;
    this.body = options.body ?? null;
    this.retryAfter = options.retryAfter ?? null;
  }
}

export class TransportError extends Error {
  constructor(message) {
    super(`transport: ${message}`);
    this.name = "TransportError";
  }
}

export const DEFAULT_MODEL = "mock-model";

export class Client {
  /**
   * @param {string} baseUrl Gateway origin, e.g. http://127.0.0.1:8000
   * @param {{apiKey?: string, timeoutMs?: number, model?: string}} [options]
   */
  constructor(baseUrl, options = {}) {
    this.baseUrl = String(baseUrl).replace(/\/+$/, "");
    this.apiKey = options.apiKey ?? null;
    this.timeoutMs = options.timeoutMs ?? 30_000;
    this.model = options.model ?? DEFAULT_MODEL;
  }

  #headers(extra = {}) {
    const headers = { Accept: "application/json", ...extra };
    if (this.apiKey) headers.Authorization = `Bearer ${this.apiKey}`;
    return headers;
  }

  async #request(method, path, body) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);
    let response;
    try {
      response = await fetch(`${this.baseUrl}${path}`, {
        method,
        headers: this.#headers(body ? { "Content-Type": "application/json" } : {}),
        body: body ? JSON.stringify(body) : undefined,
        signal: controller.signal,
      });
    } catch (error) {
      if (error.name === "AbortError") {
        throw new TransportError(`timeout after ${this.timeoutMs}ms`);
      }
      throw new TransportError(error.message);
    } finally {
      clearTimeout(timer);
    }

    const raw = await response.text();
    if (response.status >= 400) {
      let payload = null;
      try {
        payload = JSON.parse(raw);
      } catch {
        payload = null;
      }
      const error = payload?.error ?? {};
      throw new ApiError(response.status, error.message ?? raw.slice(0, 300), {
        code: error.code ?? null,
        type: error.type ?? null,
        param: error.param ?? null,
        body: raw,
        retryAfter: response.headers.get("retry-after"),
      });
    }
    try {
      return JSON.parse(raw);
    } catch {
      throw new TransportError(`non-JSON response (${response.status}): ${raw.slice(0, 200)}`);
    }
  }

  async health() {
    return this.#request("GET", "/health");
  }

  async version() {
    return this.#request("GET", "/version");
  }

  async listModels() {
    const payload = await this.#request("GET", "/v1/models");
    if (!Array.isArray(payload.data)) throw new TransportError("/v1/models: missing data array");
    return payload.data;
  }

  async modelIds() {
    return (await this.listModels()).map((model) => model.id);
  }

  #body(messages, options, stream) {
    if (!Array.isArray(messages) || messages.length === 0) {
      throw new TypeError("messages: must contain at least one message");
    }
    for (const [index, message] of messages.entries()) {
      if (!["system", "user", "assistant", "tool"].includes(message.role)) {
        throw new TypeError(`messages[${index}].role: unsupported value ${message.role}`);
      }
      if (typeof message.content !== "string") {
        throw new TypeError(`messages[${index}].content: expected string`);
      }
    }
    const body = {
      model: options.model ?? this.model,
      messages,
      max_tokens: options.maxTokens ?? 128,
      stream,
    };
    if (options.temperature !== undefined) body.temperature = options.temperature;
    if (options.topP !== undefined) body.top_p = options.topP;
    if (options.stop !== undefined) body.stop = options.stop;
    return body;
  }

  async chatCompletion(messages, options = {}) {
    const payload = await this.#request(
      "POST",
      "/v1/chat/completions",
      this.#body(messages, options, false),
    );
    if (!Array.isArray(payload.choices) || payload.choices.length === 0) {
      throw new TransportError("response: choices must not be empty");
    }
    return payload;
  }

  /**
   * Async iterator over SSE chunks.
   *
   * @param {object[]} messages
   * @param {{model?: string, maxTokens?: number, temperature?: number}} [options]
   */
  async *chatStream(messages, options = {}) {
    const response = await fetch(`${this.baseUrl}/v1/chat/completions`, {
      method: "POST",
      headers: this.#headers({ Accept: "text/event-stream", "Content-Type": "application/json" }),
      body: JSON.stringify(this.#body(messages, options, true)),
      signal: AbortSignal.timeout(this.timeoutMs),
    });
    if (!response.ok || !response.body) {
      const raw = await response.text();
      let payload = null;
      try {
        payload = JSON.parse(raw);
      } catch {
        payload = null;
      }
      const error = payload?.error ?? {};
      throw new ApiError(response.status, error.message ?? raw.slice(0, 300), {
        code: error.code ?? null,
        type: error.type ?? null,
        body: raw,
      });
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let index;
        while ((index = buffer.indexOf("\n")) >= 0) {
          const line = buffer.slice(0, index).replace(/\r$/, "");
          buffer = buffer.slice(index + 1);
          if (!line.startsWith("data:")) continue;
          const data = line.slice(5).trim();
          if (data === "[DONE]") return;
          if (data === "") continue;
          yield JSON.parse(data);
        }
      }
    } finally {
      reader.releaseLock();
    }
  }

  async chatStreamText(messages, options = {}) {
    let text = "";
    for await (const chunk of this.chatStream(messages, options)) {
      for (const choice of chunk.choices ?? []) {
        if (choice.delta?.content) text += choice.delta.content;
      }
    }
    return text;
  }

  async #optional(path) {
    try {
      return await this.#request("GET", path);
    } catch (error) {
      if (error instanceof ApiError && (error.status === 404 || error.status === 405)) return null;
      throw error;
    }
  }

  async nodes() {
    const payload = await this.#optional("/api/nodes");
    if (payload === null) return null;
    return Array.isArray(payload.nodes) ? payload.nodes : [];
  }

  async federationStatus() {
    return this.#optional("/api/federation/status");
  }

  async pluginStatus() {
    return this.#optional("/api/plugin/status");
  }
}

export function textFromChunks(chunks) {
  let text = "";
  for (const chunk of chunks) {
    for (const choice of chunk.choices ?? []) {
      if (choice.delta?.content) text += choice.delta.content;
    }
  }
  return text;
}
