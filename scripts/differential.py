#!/usr/bin/env python3
"""Compare CLI results with independent reads of public HTML. Write evidence under /tmp."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from publi24.http import Client, Failure, ORIGIN, ROBOTS, read_json

PLACES = ("Predeal", "Sinaia", "Azuga", "Bușteni", "Râșnov")


def run_cli(*args):
    result = subprocess.run(["publi24", "--json", *args], text=True, capture_output=True, check=False)
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{args[0]} emitted no JSON envelope (exit {result.returncode}): {result.stderr.strip()}") from exc
    if result.returncode:
        raise RuntimeError(f"{args[0]} exit {result.returncode}: {data['error']}")
    return data["data"]


def display_money(text):
    match = re.fullmatch(r"([0-9\s.,]+)\s+(EUR|RON|USD|GBP|CHF)(?:\s.*)?", text)
    if not match:
        return None, None
    amount = re.sub(r"\s", "", match[1])
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+", amount):
        amount = amount.replace(",", "")
    return float(amount.replace(",", ".")), match[2]


def website_cards(html):
    for card in html.select(".article-item[data-articleid]"):
        link = card.select_one(".article-title a[href]")
        price = card.select_one(".article-price .new-price") or card.select_one(".article-price")
        if link:
            url = urljoin(ORIGIN, link["href"])
            if not url.startswith(ORIGIN + "/") or not re.search(r"/[a-z0-9]{32}\.html$", url):
                continue
            amount, currency = display_money(price.get_text(" ", strip=True)) if price else (None, None)
            yield {"url": url, "id": Path(url).stem, "title": link.get_text(" ", strip=True),
                   "price": amount, "currency": currency}


def website_detail(html, url):
    price = html.select_one(".detail-title .product-price")
    parts = price.find_all("span", recursive=False) if price else []
    amount, currency = display_money(" ".join(part.get_text(" ", strip=True) for part in parts[:2]))
    return {"id": Path(url).stem, "title": html.select_one(".detail-title h1").get_text(" ", strip=True),
            "price": amount, "currency": currency}


def fields(actual, expected, prefix, mismatches):
    count = 0
    for key, value in expected.items():
        count += 1
        if actual.get(key) != value:
            mismatches.append({"item": prefix, "field": key, "cli": actual.get(key), "web": value})
    return count


def label(minutes):
    return time.strftime("%Y-%m-%dT%H:%M", time.gmtime(minutes * 60))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New directory under /tmp")
    phase = parser.add_mutually_exclusive_group()
    phase.add_argument("--additional-only", action="store_true", help="Run snapshot, diff, history and drift comparisons")
    phase.add_argument("--drift-only", metavar="LISTING_URL", help="Recheck a discovered detail page for build variation")
    options = parser.parse_args()
    output = options.output.resolve()
    if not output.is_relative_to("/tmp") or output == Path("/tmp"):
        parser.error("output must be a new directory under /tmp")
    output.mkdir(mode=0o700)
    client = Client(300, min_interval=10.1)
    reports = []
    target = None

    def verify(name, args, web_url, compare, *, capture_cli_page=False):
        minute = int(time.time() // 60)
        budget = 25
        if time.time() % 60 > budget:
            time.sleep(61 - time.time() % 60)
            minute = int(time.time() // 60)
        actual = run_cli(*args)
        url = web_url or actual["source_url"]
        cli_page = read_json(client.cached(url)) if capture_cli_page else None
        web = client.fetch(url, force=True)
        end_minute = int((time.time() if name == "doctor" else web["time"]) // 60)
        if web["status"] != 200 or minute != end_minute:
            raise RuntimeError(f"{name}: HTTP {web['status']} or comparison crossed UTC minutes")
        mismatches = []
        count = compare(actual, web, mismatches, cli_page) if capture_cli_page else compare(actual, web, mismatches)
        capture = {"cli": actual, "web": web}
        if cli_page:
            capture["cli_page"] = cli_page
        (output / f"{name}.json").write_text(json.dumps(capture, ensure_ascii=False))
        result = {"task": name, "minute_utc": label(minute), "fields": count, "mismatches": mismatches}
        reports.append(result)
        (output / "report.json").write_text(json.dumps(reports, ensure_ascii=False, indent=2))
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return actual

    def compare_search(actual, web, mismatches, limit=3):
        html = BeautifulSoup(web["body"], "html.parser")
        by_id = {}
        for row in website_cards(html):
            by_id.setdefault(row["id"], row)
        total = int(html.select_one("meta[name=search-result-total-items]")["content"])
        # On an empty search Publi24 displays suggestions from unrelated towns.
        expected = list(by_id.values())[:limit] if total else []
        count = fields(actual, {"site_reported_total": total}, "search", mismatches)
        count += fields({"rows": len(actual["rows"])}, {"rows": len(expected)}, "search", mismatches)
        for index, (got, want) in enumerate(zip(actual["rows"], expected)):
            count += fields(got, want, index, mismatches)
        return count

    def compare_doctor(actual, web, mismatches):
        lines = [line.split("#", 1)[0].strip() for line in web["body"].splitlines()]
        wildcard = lines.index("User-agent: *") + 1
        rules = []
        for line in lines[wildcard:]:
            if line.lower().startswith("user-agent:"):
                break
            if line.startswith(("Allow:", "Disallow:")):
                rules.append(line.partition(":"))
        expected = [{"path": value.strip(), "allowed": directive == "Allow"} for directive, _, value in rules]
        return fields(actual["robots"], {"source_url": ROBOTS, "status": "available", "rules": expected},
                      "robots", mismatches)

    def verify_drift(target):
        def bundle(body):
            html = BeautifulSoup(body, "html.parser")
            src = html.select_one('script[src*="/bundles/detailadjs?"]')["src"]
            return re.search(r"[?&]v=([^&]+)", src)[1], re.search(r"[?&]av=([\d.]+)", src)[1]

        def compare_drift(actual, web, mismatches, cli_page):
            asset, build = bundle(web["body"])
            data = actual["live"]
            count = fields(data, {"kind": "detail", "site_build": build, "source_url": web["source_url"]},
                           "live drift", mismatches)
            if mismatches and cli_page and hashlib.sha256(cli_page["body"].encode()).hexdigest() == data["body_sha256"]:
                cli_asset, cli_build = bundle(cli_page["body"])
                for mismatch in mismatches:
                    if mismatch["field"] == "site_build" and cli_asset == asset and cli_build == data["site_build"]:
                        mismatch["presentation"] = "Separate public responses served different av values for the same bundle asset."
            return count

        verify("drift", ["drift", "--live", "--url", target], target, compare_drift, capture_cli_page=True)

    if options.drift_only:
        verify_drift(options.drift_only)
        return int(any("presentation" not in mismatch for result in reports for mismatch in result["mismatches"]))

    if not options.additional_only:
        for city in PLACES:
            data = verify(f"search-{city}", ["search", "--city", city, "--deal", "rent", "--limit", "3", "--fresh"],
                          None, compare_search)
            if data["rows"] and target is None:
                target = data["rows"][0]["url"]
        if target is None:
            raise RuntimeError("No live listing was discovered")
        verify("detail", ["detail", target, "--fresh"], target,
               lambda actual, web, mismatches: fields(actual["rows"][0],
                   website_detail(BeautifulSoup(web["body"], "html.parser"), target), "detail", mismatches))
        verify("raw", ["raw", ROBOTS, "--fresh"], ROBOTS,
               lambda actual, web, mismatches: fields(actual, {key: web[key] for key in ("source_url", "status", "body")},
                                                     "raw", mismatches))
        verify("doctor", ["doctor", "--live"], ROBOTS, compare_doctor)

    scope = ["--city", "Predeal", "--deal", "rent"]
    first = verify("snapshot-first", ["snapshot", *scope], None,
                   lambda actual, web, matches: compare_search(actual, web, matches, limit=None))
    second = verify("snapshot-second", ["snapshot", *scope], None,
                    lambda actual, web, matches: compare_search(actual, web, matches, limit=None))

    def website_snapshot(name):
        capture = json.loads((output / f"{name}.json").read_text())["web"]
        return {row["id"]: row for row in website_cards(BeautifulSoup(capture["body"], "html.parser"))}

    before = website_snapshot("snapshot-first")
    after = website_snapshot("snapshot-second")

    def compare_diff(actual, web, mismatches):
        current = {row["id"]: row for row in website_cards(BeautifulSoup(web["body"], "html.parser"))}
        expected = {}
        for ident in before.keys() | after.keys():
            old, new = before.get(ident), after.get(ident)
            if old and new and (old["price"], old["currency"]) == (new["price"], new["currency"]):
                continue
            expected[ident] = "repriced" if old and new else "new" if new else "removed"
        actual_rows = {row["id"]: row["change"] for row in actual["rows"]}
        return fields({"changes": actual_rows,
                       "latest": actual["snapshots"][0]["snapshot_id"],
                       "previous": actual["snapshots"][1]["snapshot_id"], "latest_page": after},
                      {"changes": expected, "latest": second["snapshot_id"],
                       "previous": first["snapshot_id"], "latest_page": current},
                      "local diff derived from two public pages", mismatches)

    verify("diff", ["diff", *scope], second["source_url"], compare_diff)
    if not after:
        raise RuntimeError("No listing was available to verify history")
    ident = next(iter(after))

    def compare_history(actual, web, mismatches):
        by_id = {row["id"]: row for row in website_cards(BeautifulSoup(web["body"], "html.parser"))}
        latest = actual["rows"][-1]
        return fields(latest, {key: by_id[ident][key] for key in ("id", "title", "price", "currency")},
                      "latest local observation", mismatches)

    verify("history", ["history", ident], second["source_url"], compare_history)

    verify_drift(after[ident]["url"])
    return int(any("presentation" not in mismatch for result in reports for mismatch in result["mismatches"]))


if __name__ == "__main__":
    # Audit state remains under /tmp. The CLI and independent fetch share its request clock.
    for name in ("XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME"):
        if not Path(os.environ.get(name, "/")).resolve().is_relative_to("/tmp"):
            raise SystemExit(f"Set {name} to an isolated path under /tmp")
    os.environ["PUBLI24_MIN_INTERVAL"] = "10.1"
    try:
        raise SystemExit(main())
    except (Failure, RuntimeError) as exc:
        raise SystemExit(str(exc)) from exc
