"""
Bolo Connector: runs on the Windows PC where TallyPrime runs.

Tally's XML port (9000) has no password and must never be opened to a network. So this script dials OUT to the Bolo
Order server (wss://.../ws/connector), proves who it is with a device key, and then does one thing: when the server sends
a request, it forwards it to Tally on THIS PC (http://localhost:9000) and sends Tally's answer back. It never listens on
a port and never connects anywhere except the server and the local Tally.

Needs Python 3.9+ and one package:   pip install "websockets>=14"

Run (PowerShell):
    $env:BOLO_DEVICE_KEY = "<the key from the server's backend/.env, CONNECTOR_DEVICE_KEY>"
    python bolo_connector.py --server wss://YOUR-SERVICE.run.app/ws/connector

Keep TallyPrime open with the company loaded (Tally answers on 9000 only then). The script reconnects by itself: Cloud Run
cuts a websocket after at most an hour, and the network may drop. Stop it with Ctrl+C.

Safety rules the script keeps, whatever the server sends:
- the key is read from the environment, never from the command line, and is never printed;
- ws:// (no encryption) is refused unless the server is on this machine or on a private network address;
- the Tally address must be this PC (localhost / 127.0.0.1): the server cannot make the script fetch another address;
- a POST body must be a Tally XML envelope; only GET and POST are relayed;
- request and answer contents (orders, shop names) are never printed: only sizes and timings.

The messages are written out in backend/schemas/connector.py (change both together).
"""

import argparse
import asyncio
import base64
import ipaddress
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

MAX_ANSWER_BYTES = 10 * 1024 * 1024  # base64 grows it by a third and the server accepts messages up to 16 MiB
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
MAX_BACKOFF_SECONDS = 30
REFUSED_WAIT_SECONDS = 60


def log(message: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), message, flush=True)


def keep_the_key_out_of_library_logs() -> None:
    """The websockets library, when its logging is switched to DEBUG, prints every header it sends, and the device key
    is one of them. This script never turns logging on; this makes sure a debug setting elsewhere cannot leak the key."""
    import logging

    logging.getLogger("websockets").setLevel(logging.WARNING)


def check_server_url(url: str) -> None:
    """Refuses a server address that would send the key over an unencrypted link across the internet."""
    parts = urlparse(url)
    if parts.scheme == "wss" and parts.hostname:
        return
    if parts.scheme == "ws" and parts.hostname:
        if parts.hostname in LOCAL_HOSTS:
            return
        try:
            if ipaddress.ip_address(parts.hostname).is_private:
                return
        except ValueError:
            pass
        raise SystemExit("Refused: ws:// sends the key unencrypted. Use wss:// (or a private network address).")
    raise SystemExit("The server address must look like wss://host/ws/connector")


def check_tally_url(url: str) -> None:
    """The connector only ever talks to a Tally on this PC."""
    parts = urlparse(url)
    if parts.scheme != "http" or parts.hostname not in LOCAL_HOSTS:
        raise SystemExit("The Tally address must be on this PC, for example http://localhost:9000")


def call_tally(tally_url: str, method: str, body: str | None, timeout_s: float) -> dict:
    """
    One request to the local Tally (blocking: the caller runs it in a thread).

    Returns:
        {"status": ..., "body_b64": ...} or {"error": <code>}.
    """
    data = body.encode("utf-8") if method == "POST" and body is not None else None
    request = urllib.request.Request(
        tally_url, data=data, method=method, headers={"Content-Type": "text/xml; charset=utf-8"} if data else {}
    )
    try:
        try:
            with urllib.request.urlopen(request, timeout=timeout_s) as response:
                status, content = response.status, response.read(MAX_ANSWER_BYTES + 1)
        except urllib.error.HTTPError as error:  # Tally answered with an HTTP error: relay it, the backend decides
            status, content = error.code, error.read(MAX_ANSWER_BYTES + 1)
    except TimeoutError:
        return {"error": "tally_timeout"}
    except urllib.error.URLError as error:
        return {"error": "tally_timeout" if isinstance(error.reason, TimeoutError) else "tally_unreachable"}
    except OSError:
        return {"error": "tally_unreachable"}
    if len(content) > MAX_ANSWER_BYTES:
        return {"error": "too_large"}
    return {"status": status, "body_b64": base64.b64encode(content).decode("ascii")}


def read_request(text: str) -> dict | None:
    """The request in a message from the server, checked; None when it is not a valid request."""
    try:
        message = json.loads(text)
    except ValueError:
        return None
    if not isinstance(message, dict) or message.get("type") != "request" or not isinstance(message.get("id"), str):
        return None
    method, body = message.get("method"), message.get("body")
    if method not in ("GET", "POST"):
        return {"id": message["id"], "invalid": True}
    if method == "POST" and not (isinstance(body, str) and body.lstrip().startswith("<ENVELOPE")):
        return {"id": message["id"], "invalid": True}
    try:
        timeout_s = min(max(float(message.get("timeout_s", 30)), 1.0), 120.0)
    except (TypeError, ValueError):
        return {"id": message["id"], "invalid": True}
    return {"id": message["id"], "method": method, "body": body, "timeout_s": timeout_s}


async def answer(text: str, tally_url: str) -> str | None:
    """The reply to one message from the server (JSON text), or None when it was not a request at all."""
    request = read_request(text)
    if request is None:
        return None
    started = time.monotonic()
    if request.get("invalid"):
        result = {"error": "bad_request"}
    else:
        result = await asyncio.to_thread(call_tally, tally_url, request["method"], request["body"], request["timeout_s"])
    size = len(result.get("body_b64", "")) * 3 // 4
    log(
        f"{request.get('method', '?')} -> {result.get('status') or result.get('error')}"
        f" ({size} bytes, {time.monotonic() - started:.2f} s)"
    )
    return json.dumps({"type": "response", "id": request["id"], **result})


async def run_once(server: str, key: str, tally_url: str, state: dict) -> None:
    """One connection: serve requests until the server or the network ends it. state["connected"] says whether the
    connection was ever established (the caller backs off only after a connection that never opened)."""
    from websockets.asyncio.client import connect

    async with connect(
        server,
        additional_headers={"Authorization": f"Bearer {key}"},
        max_size=32 * 1024 * 1024,
        ping_interval=15,
        ping_timeout=20,
        open_timeout=15,
    ) as websocket:
        log("Connected to the server. Waiting for requests.")
        state["connected"] = True
        async for message in websocket:
            if isinstance(message, str):
                reply = await answer(message, tally_url)
                if reply is not None:
                    await websocket.send(reply)


async def run_forever(server: str, key: str, tally_url: str) -> None:
    """Keeps a connection open for ever: backs off after a failure, and reconnects at once after a clean end."""
    from websockets.exceptions import InvalidStatus

    failures = 0
    while True:
        state = {"connected": False}
        try:
            await run_once(server, key, tally_url, state)
            log("The server closed the connection. Reconnecting.")
            failures = 0
            await asyncio.sleep(1)
            continue
        except InvalidStatus as error:
            if error.response.status_code in (401, 403):
                log(f"The server refused the connection (HTTP {error.response.status_code}): check the device key.")
                await asyncio.sleep(REFUSED_WAIT_SECONDS)
                continue
            log(f"The server answered HTTP {error.response.status_code}.")
        except (OSError, TimeoutError, EOFError) as error:
            log(f"Cannot reach the server ({type(error).__name__}).")
        except Exception as error:  # a dropped connection, a protocol error: reconnect either way
            log(f"The connection ended ({type(error).__name__}).")
        failures = 0 if state["connected"] else failures + 1
        delay = min(MAX_BACKOFF_SECONDS, 2 ** min(failures, 5)) + random.uniform(0, 1)  # jitter
        log(f"Trying again in {delay:.0f} s.")
        await asyncio.sleep(delay)


def main() -> None:
    parser = argparse.ArgumentParser(description="Bolo Connector: relays the server's requests to the local TallyPrime.")
    parser.add_argument("--server", required=True, help="wss://YOUR-SERVICE.run.app/ws/connector")
    parser.add_argument("--tally-url", default="http://localhost:9000", help="Tally on this PC (default %(default)s)")
    args = parser.parse_args()

    key = os.environ.get("BOLO_DEVICE_KEY", "")
    if not key:
        raise SystemExit("Set the environment variable BOLO_DEVICE_KEY first (the key is never taken from the command line).")
    check_server_url(args.server)
    check_tally_url(args.tally_url)
    keep_the_key_out_of_library_logs()
    log("Bolo Connector started (the key is set; Tally is on this PC).")
    try:
        asyncio.run(run_forever(args.server, key, args.tally_url))
    except KeyboardInterrupt:
        log("Stopped.")
        sys.exit(0)


if __name__ == "__main__":
    main()
