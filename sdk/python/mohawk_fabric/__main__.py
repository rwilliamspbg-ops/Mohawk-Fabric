"""Command-line smoke client: python3 -m mohawk_fabric --prompt "hello"."""

from __future__ import annotations

import argparse
import json
import os
import sys

from .client import ChatMessage, Client


def main() -> int:
    parser = argparse.ArgumentParser(prog="python3 -m mohawk_fabric",
                                     description="Talk to a Mohawk Fabric Gateway.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--api-key-env", default="MAHWAWK_API_KEY")
    parser.add_argument("--model", default="mock-model")
    parser.add_argument("--prompt", default="hello")
    parser.add_argument("--max-tokens", type=int, default=128)
    parser.add_argument("--stream", action="store_true")
    parser.add_argument("--json", action="store_true", help="print a summary as JSON")
    args = parser.parse_args()

    key = os.environ.get(args.api_key_env)
    client = Client(args.base_url, api_key=key, model=args.model)
    try:
        if args.stream:
            print(client.chat_stream_text([ChatMessage("user", args.prompt)],
                                          max_tokens=args.max_tokens))
        else:
            completion = client.chat_completion([ChatMessage("user", args.prompt)],
                                                max_tokens=args.max_tokens)
            if args.json:
                print(json.dumps({
                    "id": completion.id,
                    "model": completion.model,
                    "content": completion.text,
                    "usage": {
                        "prompt_tokens": completion.usage.prompt_tokens,
                        "completion_tokens": completion.usage.completion_tokens,
                        "total_tokens": completion.usage.total_tokens,
                    },
                }, indent=2, sort_keys=True))
            else:
                print(completion.text)
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
