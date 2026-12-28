"""Sample: point at a Gateway (mock or real) and complete one chat."""

import os
import sys

from mohawk_fabric import ChatMessage, Client


def main() -> int:
    base = os.environ.get("MAHWAWK_GATEWAY_URL", "http://127.0.0.1:8000")
    key = os.environ.get("MAHWAWK_API_KEY")
    client = Client(base, api_key=key)
    print("health:", client.health())
    print("version:", client.version())
    print("models:", client.model_ids())
    reply = client.chat_completion([ChatMessage("user", "hello")], max_tokens=64)
    print("reply:", reply.text)
    print("usage:", reply.usage)
    return 0


if __name__ == "__main__":
    sys.exit(main())
