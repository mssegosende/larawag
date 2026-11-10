"""Demo client for Larawag: signs requests exactly like the API expects. Standard library only.

    signed_payload = f"{timestamp}\\n{METHOD}\\n{path_with_query}\\n{idempotency_key}\\n".encode()
                     + raw_body
    X-Signature    = hex(HMAC-SHA256(HMAC_SECRET, signed_payload))

Send a message:
    python tools/send_message.py --text "I was charged twice" --user-id u-1 --key demo-1

Read the events recorded for that key:
    python tools/send_message.py --events --key demo-1

HMAC_SECRET is read from the environment, never from the command line.
"""

import argparse
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8000"


def sign(secret: bytes, method: str, path_with_query: str, idempotency_key: str, body: bytes) -> dict:
    """X-Timestamp and X-Signature for one request. path_with_query must be exactly what goes
    on the wire (already percent-encoded); idempotency_key is "" when the header is not sent."""
    timestamp = str(int(time.time()))
    payload = f"{timestamp}\n{method}\n{path_with_query}\n{idempotency_key}\n".encode() + body
    return {
        "X-Timestamp": timestamp,
        "X-Signature": hmac.new(secret, payload, hashlib.sha256).hexdigest(),
    }


def send(base_url: str, method: str, path_with_query: str, headers: dict, body: bytes | None) -> int:
    """Send the request, print status, trace id and JSON body. Returns the HTTP status."""
    request = urllib.request.Request(
        base_url.rstrip("/") + path_with_query, data=body, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status, resp_headers, raw = response.status, response.headers, response.read()
    except urllib.error.HTTPError as exc:  # 4xx/5xx still carry a JSON body worth showing
        status, resp_headers, raw = exc.code, exc.headers, exc.read()
    except urllib.error.URLError as exc:
        sys.exit(f"cannot reach {base_url}: {exc.reason}")

    print(f"HTTP {status}")
    if resp_headers.get("X-Trace-Id"):
        print(f"X-Trace-Id: {resp_headers['X-Trace-Id']}")
    try:
        print(json.dumps(json.loads(raw), indent=2))
    except ValueError:
        print(raw.decode("utf-8", errors="replace"))
    return status


def main() -> None:
    parser = argparse.ArgumentParser(description="Send signed requests to the Larawag API.")
    parser.add_argument("--url", default=DEFAULT_URL, help=f"API base URL (default {DEFAULT_URL})")
    parser.add_argument("--key", required=True, help="Idempotency-Key for POST, or the key to look up with --events")
    parser.add_argument("--text", help="message text (POST /messages)")
    parser.add_argument("--user-id", help="user id (POST /messages)")
    parser.add_argument("--events", action="store_true", help="GET /events?idempotency_key=<key> instead of posting")
    args = parser.parse_args()

    secret = os.environ.get("HMAC_SECRET")
    if not secret:
        sys.exit("HMAC_SECRET is not set in the environment")
    secret_bytes = secret.encode()

    if args.events:
        # Encode the query once and sign that exact string: the server checks the raw query.
        path = "/events?" + urllib.parse.urlencode({"idempotency_key": args.key})
        headers = sign(secret_bytes, "GET", path, "", b"")
        status = send(args.url, "GET", path, headers, None)
    else:
        if args.text is None or args.user_id is None:
            parser.error("--text and --user-id are required unless --events is given")
        # Sign the exact bytes that are sent, never a re-serialized dict.
        body = json.dumps({"user_id": args.user_id, "text": args.text}).encode()
        headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": args.key,
            **sign(secret_bytes, "POST", "/messages", args.key, body),
        }
        status = send(args.url, "POST", "/messages", headers, body)

    sys.exit(0 if 200 <= status < 300 else 1)


if __name__ == "__main__":
    main()
