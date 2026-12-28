pub trait Transport {
    fn name(&self) -> &'static str;
    fn supports(&self, capability: &str) -> bool;
}

/// Default transport: llama.cpp's ggml-rpc tensor split. This is the only
/// transport implemented in core at scaffold time. The AF_XDP plugin is a
/// separate process and is not linked here.
#[derive(Debug, Clone, Copy, Default)]
pub struct GgmlRpc;

impl Transport for GgmlRpc {
    fn name(&self) -> &'static str {
        "ggml-rpc"
    }

    fn supports(&self, capability: &str) -> bool {
        matches!(capability, "tensor-split" | "openai-compat")
    }
}

pub fn default_transport() -> Box<dyn Transport> {
    Box::new(GgmlRpc)
}
