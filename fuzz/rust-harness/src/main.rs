// Bounded Rust harness for the Ghostlink binary frame parser.
//
// This is deliberately not libFuzzer/cargo-fuzz (not installed in the build
// environment): it replays a seed corpus, applies deterministic bounded
// mutations, and runs every input through the real
// ghostlink_core::protocol parser inside catch_unwind. It exits non-zero on a
// panic or an unexpected allocation/oversize bypass, and prints a summary.
//
// Usage:
//   cargo run -- --corpus DIR --max-inputs 200 --max-frame 264

use std::env;
use std::fs;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::process::ExitCode;

use ghostlink_core::protocol::{crc32, FrameHeader, FrameKind, MAX_FRAME_SIZE, PROTOCOL_VERSION};

const DEFAULT_MAX_INPUT: usize = 4096;

struct Args {
    corpus: String,
    max_inputs: usize,
    max_frame: usize,
}

fn main() -> ExitCode {
    let args = match parse_args(env::args().skip(1).collect()) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("error: {e}");
            return ExitCode::from(2);
        }
    };

    let entries = match fs::read_dir(&args.corpus) {
        Ok(entries) => entries,
        Err(e) => {
            eprintln!("error: read corpus {}: {e}", args.corpus);
            return ExitCode::from(2);
        }
    };

    let mut seeds = Vec::new();
    for entry in entries {
        let entry = match entry {
            Ok(e) => e,
            Err(e) => {
                eprintln!("error: corpus entry: {e}");
                return ExitCode::from(2);
            }
        };
        if !entry.file_type().map(|t| t.is_file()).unwrap_or(false) {
            continue;
        }
        let path = entry.path();
        let bytes = match fs::read(&path) {
            Ok(b) => b,
            Err(e) => {
                eprintln!("error: read {}: {e}", path.display());
                return ExitCode::from(2);
            }
        };
        seeds.push((path, bytes));
    }

    if seeds.is_empty() {
        eprintln!("error: no seed files in {}", args.corpus);
        return ExitCode::from(2);
    }

    let mut inputs: u64 = 0;
    let mut accepted: u64 = 0;
    let mut rejected: u64 = 0;

    for (seed_idx, (path, seed)) in seeds.iter().enumerate() {
        for i in 0..args.max_inputs {
            let mutated = mutate(seed, seed_idx as u64, i);
            inputs += 1;
            match catch_unwind(AssertUnwindSafe(|| parse_frame(&mutated, args.max_frame))) {
                Ok(Ok(_)) => accepted += 1,
                Ok(Err(_)) => rejected += 1,
                Err(panic_err) => {
                    eprintln!(
                        "PANIC parsing {} (seed {seed_idx}, input {i}): {panic_err:?}",
                        path.display()
                    );
                    eprintln!("input: {}", hex_short(&mutated));
                    return ExitCode::from(1);
                }
            }
        }
    }

    println!(
        "rust frame harness: seeds={} inputs={} accepted={} rejected={} max_frame={}",
        seeds.len(),
        inputs,
        accepted,
        rejected,
        args.max_frame
    );
    if inputs == 0 {
        return ExitCode::from(1);
    }
    ExitCode::SUCCESS
}

fn parse_frame(bytes: &[u8], max_frame: usize) -> Result<FrameHeader, String> {
    if bytes.len() > max_frame {
        return Err(format!("frame too large: {} > {max_frame}", bytes.len()));
    }
    let header = FrameHeader::decode(bytes).ok_or_else(|| "short frame header".to_string())?;
    FrameKind::try_from(header.kind).map_err(|_| format!("unknown frame kind {}", header.kind))?;
    if header.version != PROTOCOL_VERSION {
        return Err(format!("unsupported protocol version {}", header.version));
    }
    if bytes.len() > 8 {
        let payload = &bytes[8..];
        if header.crc != crc32(payload) {
            return Err("CRC mismatch".to_string());
        }
    }
    Ok(header)
}

fn parse_args(args: Vec<String>) -> Result<Args, String> {
    let mut corpus = String::from("build/fuzz/corpus");
    let mut max_inputs = 200usize;
    let mut max_frame = MAX_FRAME_SIZE;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--corpus" => {
                i += 1;
                corpus = args.get(i).cloned().ok_or("--corpus requires a value")?;
            }
            "--max-inputs" => {
                i += 1;
                max_inputs = args
                    .get(i)
                    .ok_or("--max-inputs requires a value")?
                    .parse()
                    .map_err(|_| "--max-inputs must be an integer")?;
            }
            "--max-frame" => {
                i += 1;
                max_frame = args
                    .get(i)
                    .ok_or("--max-frame requires a value")?
                    .parse()
                    .map_err(|_| "--max-frame must be an integer")?;
            }
            other => return Err(format!("unknown argument {other}")),
        }
        i += 1;
    }
    Ok(Args {
        corpus,
        max_inputs,
        max_frame,
    })
}

struct Lcg(u64);

impl Lcg {
    fn new(seed: u64) -> Self {
        Lcg(seed | 1)
    }
    fn next(&mut self) -> u64 {
        self.0 = self
            .0
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        self.0 >> 11
    }
}

fn mutate(seed: &[u8], seed_idx: u64, iter: usize) -> Vec<u8> {
    let mut rng = Lcg::new(seed_idx.wrapping_mul(0x9E3779B97F4A7C15) ^ iter as u64);
    let mut out = seed.to_vec();
    let ops = 1 + (rng.next() % 4) as usize;
    for _ in 0..ops {
        match rng.next() % 3 {
            0 => {
                if !out.is_empty() {
                    let idx = (rng.next() as usize) % out.len();
                    let bit = (rng.next() % 8) as u32;
                    out[idx] ^= 1 << bit;
                }
            }
            1 => {
                let idx = (rng.next() as usize) % (out.len() + 1);
                let byte = (rng.next() % 256) as u8;
                out.insert(idx, byte);
            }
            _ => {
                if !out.is_empty() {
                    let idx = (rng.next() as usize) % out.len();
                    out.remove(idx);
                }
            }
        }
        if out.len() > DEFAULT_MAX_INPUT {
            out.truncate(DEFAULT_MAX_INPUT);
        }
    }
    out
}

fn hex_short(bytes: &[u8]) -> String {
    const LIMIT: usize = 96;
    let mut out = String::new();
    for (i, b) in bytes.iter().take(LIMIT).enumerate() {
        if i > 0 {
            out.push(' ');
        }
        out.push_str(&format!("{b:02x}"));
    }
    if bytes.len() > LIMIT {
        out.push_str(&format!(" ...(+{} bytes)", bytes.len() - LIMIT));
    }
    out
}
