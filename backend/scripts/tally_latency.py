"""
Measures how long TallyPrime takes to answer its XML API. Standalone: it needs only `pip install httpx`.

Run it ON THE WINDOWS PC that runs Tally (this gives Tally's own time, the floor of every tool call):
    python tally_latency.py
Run it from another machine on the same network (adds the network hop):
    python tally_latency.py --url http://<windows-pc-ip>:9000

Tally's HTTP server must be on (F1 Help > Settings > Advanced Configuration, port 9000) and the company open.
Requests used are the ones shown in the official docs: https://help.tallysolutions.com/sample-xml/
For a report the docs do not name (stock summary, outstanding), put your own request in a file: --xml-file my.xml

Options:  --runs 30  --concurrency 1  --company "Name"  --only ledgers,trial_balance,stock_items
"""

import argparse
import asyncio
import time
from pathlib import Path

import httpx


def _envelope(header: str, body: str, company: str | None) -> str:
    company_tag = f"<SVCURRENTCOMPANY>{company}</SVCURRENTCOMPANY>" if company else ""
    return (
        f"<ENVELOPE><HEADER>{header}</HEADER><BODY><DESC><STATICVARIABLES>"
        f"{body}{company_tag}</STATICVARIABLES></DESC></BODY></ENVELOPE>"
    )


def built_in_requests(company: str | None) -> dict[str, str]:
    xml_format = "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"
    return {
        "ledgers": _envelope(
            "<VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>List of Ledgers</ID>",
            xml_format,
            company,
        ),
        "trial_balance": _envelope(
            "<VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Data</TYPE><ID>Trial Balance</ID>",
            xml_format,
            company,
        ),
        "stock_items": _envelope(
            "<VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Data</TYPE><ID>List of Accounts</ID>",
            "<AccountType>Stock Items</AccountType>",
            company,
        ),
    }


def percentile(sorted_values: list[float], p: float) -> float:
    index = min(len(sorted_values) - 1, max(0, round(p / 100 * (len(sorted_values) - 1))))
    return sorted_values[index]


async def one_call(client: httpx.AsyncClient, url: str, xml: str) -> tuple[float, int, bool]:
    """Returns (seconds, response bytes, looks_ok)."""
    started = time.perf_counter()
    response = await client.post(url, content=xml.encode("utf-8"), headers={"Content-Type": "text/xml"})
    elapsed = time.perf_counter() - started
    text = response.content.decode("utf-8", errors="ignore")
    looks_ok = response.status_code == 200 and len(response.content) > 0 and "LINEERROR" not in text
    return elapsed, len(response.content), looks_ok


async def measure(client: httpx.AsyncClient, url: str, name: str, xml: str, runs: int, concurrency: int) -> None:
    first, size, ok = await one_call(client, url, xml)  # the first call is reported apart: it often warms Tally up
    print(f"\n[{name}] first call {first * 1000:.0f} ms, {size} bytes, {'ok' if ok else 'LOOKS WRONG'}")
    if not ok:
        print("   Tally gave an error or nothing. Check that the company is open and the request fits your version.")
        return

    times: list[float] = []
    failures = 0
    gate = asyncio.Semaphore(concurrency)

    async def worker() -> None:
        nonlocal failures
        async with gate:
            elapsed, _, call_ok = await one_call(client, url, xml)
        times.append(elapsed * 1000)
        failures += 0 if call_ok else 1

    wall_started = time.perf_counter()
    await asyncio.gather(*(worker() for _ in range(runs)))
    wall = time.perf_counter() - wall_started

    times.sort()
    print(
        f"   {runs} calls, {concurrency} at a time: p50 {percentile(times, 50):.0f} ms | "
        f"p90 {percentile(times, 90):.0f} ms | p95 {percentile(times, 95):.0f} ms | max {times[-1]:.0f} ms | "
        f"failures {failures} | {runs / wall:.1f} calls/s"
    )


async def main() -> None:
    parser = argparse.ArgumentParser(description="Measure TallyPrime XML API latency")
    parser.add_argument("--url", default="http://localhost:9000")
    parser.add_argument("--runs", type=int, default=30)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--company", default=None, help="exact company name, if more than one company is open")
    parser.add_argument("--only", default=None, help="comma separated names of the requests to run")
    parser.add_argument("--xml-file", action="append", default=[], help="a request of your own (can be repeated)")
    args = parser.parse_args()

    requests = built_in_requests(args.company)
    if args.only:
        requests = {name: requests[name] for name in args.only.split(",") if name in requests}
    for path in args.xml_file:
        requests[Path(path).stem] = Path(path).read_text(encoding="utf-8")

    print(f"Tally at {args.url}: {args.runs} calls per request, {args.concurrency} at a time")
    async with httpx.AsyncClient(timeout=60) as client:
        try:
            for name, xml in requests.items():
                await measure(client, args.url, name, xml, args.runs, args.concurrency)
        except httpx.ConnectError:
            print(f"\nCould not connect to {args.url}. Is Tally open with its HTTP server on (port 9000)?")
            return
    print("\nDone. Send me this output.")


if __name__ == "__main__":
    asyncio.run(main())
