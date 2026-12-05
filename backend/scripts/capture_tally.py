"""
Saves what the real Tally sends for its customer and stock-item masters, with EVERY field, through the connector.

Why: to find out which field holds a customer's credit limit and which holds an item's selling price, without guessing.
The answers are saved as files and become test fixtures, the way the earlier probes did for vouchers. (An answer from
Tally is the only source for these: the official docs have no sample for them.)

Starts ONLY the /ws/connector endpoint (no database, no Gemini), waits for the connector on the Windows PC, asks,
saves, and exits. Run it from the backend folder, with the connector running on the Windows PC (the same way as
scripts/check_connector.py):

    python -m scripts.capture_tally --port 8001 --out ~/tally_capture

The files contain real business data (names, balances, rates): keep them out of git. Prints file names and sizes only.
"""

import argparse
import asyncio
import sys
import uuid
from datetime import date
from pathlib import Path

import uvicorn
from fastapi import FastAPI

import config
from integrations.tally import TallyIntegration
from routes.connector_routes import router as connector_router
from scripts.check_connector import WAIT_FOR_CONNECTOR_SECONDS, wait_for_connector
from services.connector_service import ConnectorService
from utils.errors import TallyResponseError, TallyUnavailableError

# What to capture: (file name, Tally object type, the fields to fetch or None for every native field).
# The first two are everything Tally holds (large: only for finding field names). The others are named requests of the
# size the app will really make: they show whether Tally returns the field in that form.
CAPTURES = (
    ("ledgers_all_fields.xml", "Ledger", None),
    ("stock_items_all_fields.xml", "StockItem", None),
    ("ledgers_named.xml", "Ledger", "Name, Parent, ClosingBalance, CreditLimit"),
    ("stock_items_named_a.xml", "StockItem", "Name, Parent, BaseUnits, ClosingBalance, StandardPriceList"),
    (
        "stock_items_named_b.xml",
        "StockItem",
        "Name, Parent, BaseUnits, ClosingBalance, StandardPriceList.Date, StandardPriceList.Rate",
    ),
)


def capture_request(name: str, object_type: str, fields: str | None) -> str:
    """A collection request like TallyIntegration's: the named fields, or every native field when fields is None."""
    period_from = TallyIntegration._tally_date(date.fromisoformat(config.TALLY_PERIOD_FROM))
    period_to = TallyIntegration._tally_date(date.fromisoformat(config.TALLY_PERIOD_TO))
    what = "<NATIVEMETHOD>*.*</NATIVEMETHOD>" if fields is None else f"<FETCH>{fields}</FETCH>"
    return (
        "<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>"
        f"<ID>{name}</ID></HEADER><BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"
        f'<SVFROMDATE TYPE="Date">{period_from}</SVFROMDATE><SVTODATE TYPE="Date">{period_to}</SVTODATE>'
        f"{TallyIntegration._company_tag()}</STATICVARIABLES><TDL><TDLMESSAGE>"
        f'<COLLECTION NAME="{name}" ISMODIFY="No"><TYPE>{object_type}</TYPE>{what}</COLLECTION>'
        "</TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>"
    )


async def run(host: str, port: int, out: Path) -> int:
    if not ConnectorService.is_configured():
        print(f"CONNECTOR_DEVICE_KEY is not set in backend/.env, or shorter than {config.CONNECTOR_KEY_MIN_LENGTH}.")
        return 2
    config.TALLY_VIA_CONNECTOR = True

    app = FastAPI()
    app.include_router(connector_router)
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning", lifespan="off"))
    serving = asyncio.create_task(server.serve())
    while not server.started and not serving.done():
        await asyncio.sleep(0.1)
    if serving.done():
        serving.result()
        return 2

    print(f"Waiting up to {WAIT_FOR_CONNECTOR_SECONDS} s for the connector at ws://<this PC>:{port}/ws/connector")
    code = 0
    try:
        if not await wait_for_connector():
            print("No connector attached. Is bolo_connector.py running on the Windows PC?")
            return 1
        out.mkdir(parents=True, exist_ok=True)
        tally = TallyIntegration(request_id=str(uuid.uuid4()))
        for file_name, object_type, fields in CAPTURES:
            try:
                text = await tally._send("POST", capture_request(f"BoloCapture{object_type}", object_type, fields))
            except (TallyUnavailableError, TallyResponseError) as error:
                print(f"  FAIL  {file_name}: {error}")
                code = 1
                continue
            (out / file_name).write_text(text, encoding="utf-8")
            print(f"  saved {out / file_name} ({len(text)} characters)")
    finally:
        server.should_exit = True
        await serving
    print("DONE: send me the folder." if code == 0 else "SOME CAPTURES FAILED")
    return code


def main() -> None:
    parser = argparse.ArgumentParser(description="Save every field of Tally's ledger and stock-item masters.")
    parser.add_argument("--host", default="0.0.0.0", help="address to listen on (default %(default)s)")
    parser.add_argument("--port", type=int, default=8001, help="port to listen on (default %(default)s)")
    parser.add_argument("--out", type=Path, default=Path.home() / "tally_capture", help="folder for the files")
    args = parser.parse_args()
    sys.exit(asyncio.run(run(args.host, args.port, args.out.expanduser())))


if __name__ == "__main__":
    main()
