# fl-tiny-llama — 1-layer tiny Llama fixture for FL Beta

This directory is the fixed model fixture for the Phase 3 FL Beta real path
(`docs/PHASE3_FL_REAL_CONTRACT.md` §1): a **1-layer** `LlamaForCausalLM` with
`hidden_size = 16`, `num_attention_heads = 4`, `head_dim = 4`,
`intermediate_size = 64`, `vocab_size = 32000`, and a single LoRA tensor on
`model.layers.0.self_attn.q_proj` (`r = 4`, `alpha = 8`, `A` `[4, 16]`,
`B` `[16, 4]`, flat update length 64).

## Source and derivation

Upstream checkpoint: `hf-internal-testing/tiny-random-LlamaForCausalLM`
(<https://huggingface.co/hf-internal-testing/tiny-random-LlamaForCausalLM>),
a public Hugging Face `transformers` test model with **2 layers** and random
weights.  This fixture is that checkpoint **truncated to layer 0**:

1. Load the upstream 2-layer checkpoint.
2. Replace `model.model.layers` with a single layer (`layers[0]`).
3. Set `config.num_hidden_layers = 1` and pin `config.pad_token_id` to the
   tokenizer's eos id (2) so the llama.cpp converter can write a valid GGUF
   metadata block (it rejects an unset pad token id).  The upstream
   `eos_token_id` (1) and all weights are retained unchanged.
4. `save_pretrained` the HF checkpoint and convert it with llama.cpp's
   `convert_hf_to_gguf.py --outtype f16` to `base.gguf`.

The truncation is deterministic and is part of the fixture.  Verification
performed when this file was produced: every layer-independent tensor
(`model.embed_tokens.weight`, `model.layers.0.*`, `lm_head.weight`, norms) is
**bit-identical** to the upstream checkpoint, all 21 upstream tensors reduce to
the 12 tensors of the 1-layer model, and no `layers.1.*` key remains.
`build_fixture.py` re-runs this derivation and asserts the same properties, so
the fixture can be regenerated (or checked) rather than copied by hand.

Regenerate (needs the pinned Python env: torch 2.16+cpu, transformers 5.27.1,
peft 0.22.0, sentencepiece; and a llama.cpp checkout with
`convert_hf_to_gguf.py`):

```sh
# from a local snapshot of the upstream model (recommended, offline):
/tmp/flvenv312/bin/python tests/fixtures/fl-tiny-llama/build_fixture.py \
    --out /tmp/fixture-rebuild \
    --hf-source /tmp/tiny-full \
    --llama-src /home/ryan/.local/llama/src

# or from the Hugging Face Hub (needs network):
/tmp/flvenv312/bin/python tests/fixtures/fl-tiny-llama/build_fixture.py \
    --out /tmp/fixture-rebuild \
    --llama-src /home/ryan/.local/llama/src
```

`/tmp/tiny-full` is a `snapshot_download` of the upstream repo.  Rebuilding
rewrites `hf/`, `base.gguf` and `SHA256SUMS`; compare the result with the
checked-in copies (they must match) to confirm determinism.

## Files

| Path | Purpose | sha256 |
| --- | --- | --- |
| `hf/config.json` | 1-layer Llama config (`num_hidden_layers: 1`) | see `SHA256SUMS` |
| `hf/model.safetensors` | 1-layer weights (12 tensors, float32) | see `SHA256SUMS` |
| `hf/tokenizer.json`, `hf/tokenizer_config.json`, `hf/chat_template.jinja`, `hf/generation_config.json` | tokenizer/generation metadata | see `SHA256SUMS` |
| `base.gguf` | the same 1-layer model converted for llama.cpp/Ghostlink (F16, 12 tensors, 2,782,464 bytes) | see `SHA256SUMS` |
| `SHA256SUMS` | checksums for `base.gguf` and every `hf/` file | — |
| `build_fixture.py` | deterministic rebuild/truncation + GGUF conversion + self-checks | — |

Verify the artifacts from this directory:

```sh
cd tests/fixtures/fl-tiny-llama && sha256sum -c SHA256SUMS
```

`hf/` is what `scripts/fl_runtime_trainer.py` loads with
`AutoModelForCausalLM`/`AutoTokenizer`; `base.gguf` is what
`llama-server -m base.gguf` loads (the engine smoke path uses
`--lora <adapter>.gguf` after converting a merged PEFT adapter).

## License / notice

The upstream model card for
`hf-internal-testing/tiny-random-LlamaForCausalLM` declares
`License: [More Information Needed]` and the repository contains no `LICENSE`
file; the Hub API reports no license.  The weights are therefore retained here
as a **functional test fixture only**, with a notice pointing at the upstream
source, and are not claimed to be under any particular license.  This
repository's Apache-2.0 license (`../LICENSE`) covers Mohawk Fabric's own code,
not these upstream weights.  Before redistributing the weights, consult the
upstream model card/repository and apply its license terms.  The weights are
random-initialized and are not a pretrained or usable language model; nothing
here is a benchmark, and no learning-quality or throughput claim is made from
this fixture.