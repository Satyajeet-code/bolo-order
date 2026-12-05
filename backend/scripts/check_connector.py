"""
Checks the link to the Bolo Connector and Tally, before the whole app is involved.

Starts ONLY the /ws/connector endpoint (no database, no Gemini), waits for the connector on the Windows PC to attach,
asks Tally for its stock items, ledgers and Sales Orders through it, prints how many came back, and exits.

Run from the backend folder (the settings are read from backend/.env: CONNECTOR_DEVICE_KEY must be set):

    python -m scripts.check_connector --port 8001

Prints counts and timings only, never names, quantities or order contents. Exit code 0 when every check passed.
"""

import argparse
import asyncio
import sys
import time
import uuid

import uvicorn
from fastapi import FastAPI

import config
from integrations.connector_hub import connector_hub
from integrations.tally import TallyIntegration
from routes.connector_routes import router as connector_router
from services.connector_service import ConnectorService
from utils.errors import TallyResponseError, TallyUnavailableError

WAIT_FOR_CONNECTOR_SECONDS = 180


async def wait_for_connector() -> bool:
    deadline = time.monotonic() + WAIT_FOR_CONNECTOR_SECONDS
    while time.monotonic() < deadline:
        if connector_hub.connected:
            return True
        await asyncio.sleep(0.5)
    return False


async def check(label: str, call) -> bool:
    started = time.monotonic()
    try:
        result = await call()
    except (TallyUnavailableError, TallyResponseError) as error:
        print(f"  FAIL  {label}: {error}")
        return False
    print(f"  ok    {label}: {result} ({time.monotonic() - started:.2f} s)")
    return True


async def run(host: str, port: int) -> int:
    if not ConnectorService.is_configured():
        print(f"CONNECTOR_DEVICE_KEY is not set in backend/.env, or shorter than {config.CONNECTOR_KEY_MIN_LENGTH}.")
        return 2
    config.TALLY_VIA_CONNECTOR = True  # this check always goes through the connector

    app = FastAPI()
    app.include_router(connector_router)
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning", lifespan="off"))
    serving = asyncio.create_task(server.serve())
    while not server.started and not serving.done():
        await asyncio.sleep(0.1)
    if serving.done():
        serving.result()  # raises, for example when the port is already in use
        return 2

    print(f"Waiting up to {WAIT_FOR_CONNECTOR_SECONDS} s for the connector at ws://<this PC>:{port}/ws/connector")
    try:
        if not await wait_for_connector():
            print(
                "No connector attached. Is bolo_connector.py running on the Windows PC, with the same key and address?"
            )
            return 1
        print("Connector attached. Asking Tally through it:")

        tally = TallyIntegration(request_id=str(uuid.uuid4()))
        results = [
            await check("Tally is running", lambda: tally.ping()),
            await check("stock items", lambda: _count(tally.get_stock_items())),
            await check("ledgers", lambda: _count(tally.get_ledger_balances())),
            await check("Sales Orders of the year", lambda: _count(tally.list_orders())),
        ]
    finally:
        server.should_exit = True
        await serving

    print("ALL CHECKS PASSED" if all(results) else "SOME CHECKS FAILED")
    return 0 if all(results) else 1


async def _count(call) -> str:
    return f"{len(await call)} found"


def main() -> None:
    parser = argparse.ArgumentParser(description="Check the link to the Bolo Connector and Tally.")
    parser.add_argument(
        "--host", default="0.0.0.0", help="address to listen on (default %(default)s: reachable on the LAN)"
    )
    parser.add_argument("--port", type=int, default=8001, help="port to listen on (default %(default)s)")
    args = parser.parse_args()
    sys.exit(asyncio.run(run(args.host, args.port)))


if __name__ == "__main__":
    main()
