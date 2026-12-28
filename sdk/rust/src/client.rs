//! Minimal HTTP/1.1 Gateway client (plain HTTP only; see docs/SDK.md).
//!
//! No external HTTP crate: the Gateway in this project is a local/loopback
//! service. HTTPS deployments should terminate TLS at a trusted proxy or use
//! the Go/Python/TypeScript clients. Chat completions are sent exactly once;
//! 503 is returned as an error without retry.

use crate::contract::{parse_text, ContractError};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::fmt;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::time::Duration;

pub const DEFAULT_MODEL: &str = "mock-model";
const CRLF: &str = "\r\n";

#[derive(Debug, Clone)]
pub struct ApiError {
    pub status: u16,
    pub code: Option<String>,
    pub message: String,
    pub body: String,
    pub retry_after: Option<u64>,
}

impl ApiError {
    fn from_response(status: u16, headers: &[(String, String)], body: &[u8]) -> Self {
        let text = String::from_utf8_lossy(body).to_string();
        let mut code = None;
        let mut message = text.clone();
        if let Ok(value) = serde_json::from_str::<Value>(&text) {
            if let Some(error) = value.get("error") {
                if let Some(item) = error.get("message").and_then(Value::as_str) {
                    message = item.to_string();
                }
                code = error
                    .get("code")
                    .and_then(Value::as_str)
                    .map(str::to_string);
            }
        }
        let retry_after = headers
            .iter()
            .find(|(key, _)| key == "retry-after")
            .and_then(|(_, value)| value.parse::<u64>().ok());
        ApiError {
            status,
            code,
            message,
            body: text,
            retry_after,
        }
    }
}

impl fmt::Display for ApiError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "HTTP {}: {} ({})",
            self.status,
            self.message,
            self.code.clone().unwrap_or_else(|| "error".to_string())
        )
    }
}

impl std::error::Error for ApiError {}

#[derive(Debug, Clone)]
pub struct TransportError(pub String);

impl fmt::Display for TransportError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "transport: {}", self.0)
    }
}

impl std::error::Error for TransportError {}

#[derive(Debug, Clone)]
pub enum SdkError {
    Api(ApiError),
    Transport(TransportError),
    Contract(ContractError),
}

impl fmt::Display for SdkError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            SdkError::Api(error) => write!(f, "{error}"),
            SdkError::Transport(error) => write!(f, "{error}"),
            SdkError::Contract(error) => write!(f, "{error}"),
        }
    }
}

impl std::error::Error for SdkError {}

impl From<ContractError> for SdkError {
    fn from(value: ContractError) -> Self {
        SdkError::Contract(value)
    }
}

#[derive(Debug, Clone)]
pub struct Client {
    base_url: String,
    api_key: Option<String>,
    timeout: Duration,
    model: String,
}

impl Client {
    pub fn new(base_url: &str) -> Self {
        Client {
            base_url: base_url.trim_end_matches('/').to_string(),
            api_key: None,
            timeout: Duration::from_secs(30),
            model: DEFAULT_MODEL.to_string(),
        }
    }

    pub fn with_api_key(mut self, api_key: impl Into<String>) -> Self {
        self.api_key = Some(api_key.into());
        self
    }

    pub fn with_model(mut self, model: impl Into<String>) -> Self {
        self.model = model.into();
        self
    }

    pub fn with_timeout(mut self, timeout: Duration) -> Self {
        self.timeout = timeout;
        self
    }

    pub fn base_url(&self) -> &str {
        &self.base_url
    }

    fn request(
        &self,
        method: &str,
        path: &str,
        body: Option<&Value>,
    ) -> Result<Response, SdkError> {
        let (host, port, _) = parse_url(&self.base_url)?;
        let address: SocketAddr = format!("{host}:{port}").parse().map_err(|e| {
            SdkError::Transport(TransportError(format!(
                "invalid address {host}:{port}: {e}"
            )))
        })?;
        let mut stream = TcpStream::connect(address)
            .map_err(|e| SdkError::Transport(TransportError(format!("connect {address}: {e}"))))?;
        stream
            .set_read_timeout(Some(self.timeout))
            .map_err(|e| SdkError::Transport(TransportError(e.to_string())))?;
        stream
            .set_write_timeout(Some(self.timeout))
            .map_err(|e| SdkError::Transport(TransportError(e.to_string())))?;

        let payload = body.map(Value::to_string).unwrap_or_default();
        let mut request = format!(
            "{method} {path} HTTP/1.1{CRLF}Host: {host}:{port}{CRLF}Connection: close{CRLF}Accept: application/json{CRLF}"
        );
        if let Some(key) = &self.api_key {
            request.push_str(&format!("Authorization: Bearer {key}{CRLF}"));
        }
        if !payload.is_empty() {
            request.push_str(&format!(
                "Content-Type: application/json{CRLF}Content-Length: {}{CRLF}",
                payload.len()
            ));
        }
        request.push_str(CRLF);

        stream
            .write_all(request.as_bytes())
            .and_then(|_| stream.write_all(payload.as_bytes()))
            .and_then(|_| stream.flush())
            .map_err(|e| SdkError::Transport(TransportError(format!("write request: {e}"))))?;
        read_response(&mut stream)
    }

    pub fn health(&self) -> Result<Value, SdkError> {
        let response = self.request("GET", "/health", None)?;
        json_response(&response)
    }

    pub fn version(&self) -> Result<Value, SdkError> {
        let response = self.request("GET", "/version", None)?;
        json_response(&response)
    }

    pub fn list_models(&self) -> Result<Vec<Model>, SdkError> {
        let value = self
            .request("GET", "/v1/models", None)
            .and_then(|response| json_response(&response))?;
        let data = value.get("data").and_then(Value::as_array).ok_or_else(|| {
            SdkError::Transport(TransportError("/v1/models: missing data array".into()))
        })?;
        data.iter()
            .map(|item| {
                serde_json::from_value(item.clone()).map_err(|e| {
                    SdkError::Transport(TransportError(format!("malformed model: {e}")))
                })
            })
            .collect()
    }

    pub fn model_ids(&self) -> Result<Vec<String>, SdkError> {
        Ok(self
            .list_models()?
            .into_iter()
            .map(|model| model.id)
            .collect())
    }

    pub fn chat_completion(
        &self,
        messages: &[ChatMessage],
        options: ChatOptions,
    ) -> Result<ChatCompletion, SdkError> {
        validate_messages(messages)?;
        let body = chat_body(&self.model, messages, options, false)?;
        let response = self.request("POST", "/v1/chat/completions", Some(&body))?;
        let value = json_response(&response)?;
        let completion: ChatCompletion = serde_json::from_value(value).map_err(|e| {
            SdkError::Transport(TransportError(format!("malformed chat completion: {e}")))
        })?;
        if completion.choices.is_empty() {
            return Err(SdkError::Transport(TransportError(
                "response: choices must not be empty".into(),
            )));
        }
        Ok(completion)
    }

    /// Streams the full SSE body and returns the parsed chunks. The thin Rust
    /// client materializes the stream (bounded by max_tokens); incremental
    /// streaming is a planned v1.1 enhancement.
    pub fn chat_stream(
        &self,
        messages: &[ChatMessage],
        options: ChatOptions,
    ) -> Result<Vec<StreamChunk>, SdkError> {
        validate_messages(messages)?;
        let body = chat_body(&self.model, messages, options, true)?;
        let response = self.request("POST", "/v1/chat/completions", Some(&body))?;
        parse_sse(&response.body)
    }

    pub fn chat_stream_text(
        &self,
        messages: &[ChatMessage],
        options: ChatOptions,
    ) -> Result<String, SdkError> {
        Ok(self
            .chat_stream(messages, options)?
            .into_iter()
            .flat_map(|chunk| chunk.choices.into_iter())
            .filter_map(|choice| choice.delta.content)
            .collect())
    }

    /// Optional /api/nodes. Returns Ok(None) when the Gateway does not expose it.
    pub fn nodes(&self) -> Result<Option<Vec<NodeStatus>>, SdkError> {
        match self.request("GET", "/api/nodes", None) {
            Ok(response) => {
                let value = json_response(&response)?;
                let nodes = value
                    .get("nodes")
                    .and_then(Value::as_array)
                    .ok_or_else(|| {
                        SdkError::Transport(TransportError(
                            "/api/nodes: missing nodes array".into(),
                        ))
                    })?;
                let mut out = Vec::new();
                for node in nodes {
                    out.push(serde_json::from_value(node.clone()).map_err(|e| {
                        SdkError::Transport(TransportError(format!("malformed node: {e}")))
                    })?);
                }
                Ok(Some(out))
            }
            Err(SdkError::Api(error)) if error.status == 404 || error.status == 405 => Ok(None),
            Err(error) => Err(error),
        }
    }

    pub fn federation_status(&self) -> Result<Option<Value>, SdkError> {
        optional_status(self, "/api/federation/status")
    }

    pub fn plugin_status(&self) -> Result<Option<Value>, SdkError> {
        optional_status(self, "/api/plugin/status")
    }

    /// Raw GET helper used by tests and status discovery (e.g. the mock stats).
    pub fn raw_get(&self, path: &str) -> Result<Value, SdkError> {
        let response = self.request("GET", path, None)?;
        json_response(&response)
    }
}

fn optional_status(client: &Client, path: &str) -> Result<Option<Value>, SdkError> {
    match client.request("GET", path, None) {
        Ok(response) => json_response(&response).map(Some),
        Err(SdkError::Api(error)) if error.status == 404 || error.status == 405 => Ok(None),
        Err(error) => Err(error),
    }
}

fn json_response(response: &Response) -> Result<Value, SdkError> {
    if response.status >= 400 {
        return Err(SdkError::Api(ApiError::from_response(
            response.status,
            &response.headers,
            &response.body,
        )));
    }
    serde_json::from_slice(&response.body)
        .map_err(|e| SdkError::Transport(TransportError(format!("decode response: {e}"))))
}

fn chat_body(
    model: &str,
    messages: &[ChatMessage],
    options: ChatOptions,
    stream: bool,
) -> Result<Value, SdkError> {
    validate_messages(messages)?;
    let mut body = json!({
        "model": model,
        "messages": messages,
        "max_tokens": options.max_tokens,
        "stream": stream,
    });
    if let Some(temperature) = options.temperature {
        body["temperature"] = json!(temperature);
    }
    Ok(body)
}

pub fn validate_messages(messages: &[ChatMessage]) -> Result<(), ContractError> {
    if messages.is_empty() {
        return Err(ContractError(
            "messages: must contain at least one message".into(),
        ));
    }
    for (index, message) in messages.iter().enumerate() {
        if !matches!(
            message.role.as_str(),
            "system" | "user" | "assistant" | "tool"
        ) {
            return Err(ContractError(format!(
                "messages[{index}].role: unsupported value {}",
                message.role
            )));
        }
    }
    Ok(())
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChatMessage {
    pub role: String,
    pub content: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct Model {
    pub id: String,
    #[serde(default)]
    pub object: String,
    #[serde(default)]
    pub created: u64,
    #[serde(default)]
    pub owned_by: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct Usage {
    #[serde(default)]
    pub prompt_tokens: u32,
    #[serde(default)]
    pub completion_tokens: u32,
    #[serde(default)]
    pub total_tokens: u32,
}

#[derive(Debug, Clone, Deserialize)]
pub struct Choice {
    pub index: u32,
    pub message: ChatMessage,
    #[serde(default)]
    pub finish_reason: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ChatCompletion {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub object: String,
    #[serde(default)]
    pub created: u64,
    pub model: String,
    #[serde(default)]
    pub choices: Vec<Choice>,
    #[serde(default)]
    pub usage: Usage,
}

impl ChatCompletion {
    pub fn text(&self) -> String {
        self.choices
            .first()
            .map(|choice| choice.message.content.clone())
            .unwrap_or_default()
    }
}

#[derive(Debug, Clone, Deserialize)]
pub struct Delta {
    #[serde(default)]
    pub role: Option<String>,
    #[serde(default)]
    pub content: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct StreamChoice {
    pub index: u32,
    pub delta: Delta,
    #[serde(default)]
    pub finish_reason: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct StreamChunk {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub object: String,
    #[serde(default)]
    pub created: u64,
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub choices: Vec<StreamChoice>,
    #[serde(default)]
    pub usage: Option<Usage>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct NodeStatus {
    #[serde(default)]
    pub node_id: String,
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub layer_start: u32,
    #[serde(default)]
    pub layer_end: u32,
    #[serde(default)]
    pub transport: String,
}

#[derive(Debug, Clone, Default)]
pub struct ChatOptions {
    pub model: Option<String>,
    pub max_tokens: u32,
    pub temperature: Option<f64>,
}

impl ChatOptions {
    pub fn new() -> Self {
        Self {
            model: None,
            max_tokens: 128,
            temperature: None,
        }
    }
}

fn parse_url(base_url: &str) -> Result<(String, u16, String), SdkError> {
    let rest = base_url.strip_prefix("http://").ok_or_else(|| {
        SdkError::Transport(TransportError(
            "base_url must start with http:// (plain HTTP only)".into(),
        ))
    })?;
    let (authority, path) = match rest.find('/') {
        Some(index) => (&rest[..index], &rest[index..]),
        None => (rest, ""),
    };
    let (host, port) = if let Some(bracketed) = authority.strip_prefix('[') {
        let (host, rest) = bracketed
            .split_once(']')
            .ok_or_else(|| SdkError::Transport(TransportError("invalid IPv6 authority".into())))?;
        let port = rest
            .strip_prefix(':')
            .and_then(|value| value.parse::<u16>().ok())
            .unwrap_or(80);
        (host.to_string(), port)
    } else if let Some((host, port)) = authority.rsplit_once(':') {
        (
            host.to_string(),
            port.parse::<u16>()
                .map_err(|_| SdkError::Transport(TransportError("invalid port".into())))?,
        )
    } else {
        (authority.to_string(), 80)
    };
    Ok((host, port, path.to_string()))
}

struct Response {
    status: u16,
    headers: Vec<(String, String)>,
    body: Vec<u8>,
}

fn read_response(stream: &mut TcpStream) -> Result<Response, SdkError> {
    let mut reader = BufReader::new(stream);
    let mut status_line = String::new();
    reader
        .read_line(&mut status_line)
        .map_err(|e| SdkError::Transport(TransportError(e.to_string())))?;
    let status = status_line
        .split_whitespace()
        .nth(1)
        .and_then(|value| value.parse::<u16>().ok())
        .ok_or_else(|| SdkError::Transport(TransportError("malformed status line".into())))?;
    let mut headers = Vec::new();
    loop {
        let mut line = String::new();
        let read = reader
            .read_line(&mut line)
            .map_err(|e| SdkError::Transport(TransportError(e.to_string())))?;
        if read == 0 || line == "\r\n" || line == "\n" {
            break;
        }
        if let Some((key, value)) = line.split_once(':') {
            headers.push((key.trim().to_lowercase(), value.trim().to_string()));
        }
    }
    let chunked = headers
        .iter()
        .any(|(key, value)| key == "transfer-encoding" && value.contains("chunked"));
    let body = if chunked {
        read_chunked(&mut reader)?
    } else if let Some((_, length)) = headers.iter().find(|(key, _)| key == "content-length") {
        let length = length
            .parse::<usize>()
            .map_err(|e| SdkError::Transport(TransportError(e.to_string())))?;
        let mut body = vec![0u8; length];
        reader
            .read_exact(&mut body)
            .map_err(|e| SdkError::Transport(TransportError(e.to_string())))?;
        body
    } else {
        let mut body = Vec::new();
        reader
            .read_to_end(&mut body)
            .map_err(|e| SdkError::Transport(TransportError(e.to_string())))?;
        body
    };
    Ok(Response {
        status,
        headers,
        body,
    })
}

fn read_chunked<R: Read + BufRead>(reader: &mut R) -> Result<Vec<u8>, SdkError> {
    let mut body = Vec::new();
    loop {
        let mut line = String::new();
        reader
            .read_line(&mut line)
            .map_err(|e| SdkError::Transport(TransportError(e.to_string())))?;
        let size_text = line.split(';').next().unwrap_or("").trim();
        let size = u64::from_str_radix(size_text, 16)
            .map_err(|e| SdkError::Transport(TransportError(e.to_string())))?;
        if size == 0 {
            loop {
                let mut trailer = String::new();
                let read = reader
                    .read_line(&mut trailer)
                    .map_err(|e| SdkError::Transport(TransportError(e.to_string())))?;
                if read == 0 || trailer == "\r\n" || trailer == "\n" {
                    break;
                }
            }
            break;
        }
        let mut chunk = vec![0u8; size as usize];
        reader
            .read_exact(&mut chunk)
            .map_err(|e| SdkError::Transport(TransportError(e.to_string())))?;
        body.extend_from_slice(&chunk);
        let mut crlf = String::new();
        reader
            .read_line(&mut crlf)
            .map_err(|e| SdkError::Transport(TransportError(e.to_string())))?;
    }
    Ok(body)
}

fn parse_sse(body: &[u8]) -> Result<Vec<StreamChunk>, SdkError> {
    let text = std::str::from_utf8(body)
        .map_err(|e| SdkError::Transport(TransportError(e.to_string())))?;
    let mut chunks = Vec::new();
    for line in text.lines() {
        let line = line.trim_end_matches('\r');
        let Some(data) = line.strip_prefix("data:") else {
            continue;
        };
        let data = data.trim();
        if data == "[DONE]" {
            break;
        }
        if data.is_empty() {
            continue;
        }
        let chunk: StreamChunk = serde_json::from_str(data)
            .map_err(|e| SdkError::Transport(TransportError(format!("malformed SSE data: {e}"))))?;
        chunks.push(chunk);
    }
    Ok(chunks)
}

// Kept for symmetry with the Python/Go SDKs; the canonical helpers live in
// the contract module.
#[allow(dead_code)]
fn parse_document(text: &str) -> Result<crate::contract::Document, ContractError> {
    parse_text(text)
}
