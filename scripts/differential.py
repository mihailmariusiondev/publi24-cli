#!/usr/bin/env python3
"""Compare what the CLI says of live pages with a second, independent parser: search cards, one listing, robots.txt."""
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from publi24.http import Client, ORIGIN, ROBOTS, read_json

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
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", amount):
        amount = re.sub("[.,]", "", amount)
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


def website_rules(body):
    lines = [line.split("#", 1)[0].strip() for line in body.splitlines()]
    rules = []
    for line in lines[lines.index("User-agent: *") + 1:]:
        if line.lower().startswith("user-agent:"):
            break
        if line.startswith(("Allow:", "Disallow:")):
            directive, _, value = line.partition(":")
            rules.append({"path": value.strip(), "allowed": directive == "Allow"})
    return rules


def main():
    client = Client(300)
    mismatches, count, target = [], 0, None

    def page(url):  # the very page the CLI has just read
        return BeautifulSoup(read_json(client.cached(url))["body"], "html.parser")

    for city in PLACES:
        data = run_cli("search", "--city", city, "--deal", "rent", "--limit", "3", "--fresh")
        html = page(data["source_url"])
        by_id = {}
        for row in website_cards(html):
            by_id.setdefault(row["id"], row)
        total = int(html.select_one("meta[name=search-result-total-items]")["content"])
        # On an empty search Publi24 displays suggestions from unrelated towns.
        expected = list(by_id.values())[:3] if total else []
        count += fields({"total": data["site_reported_total"], "rows": len(data["rows"])},
                        {"total": total, "rows": len(expected)}, city, mismatches)
        for got, want in zip(data["rows"], expected):
            count += fields(got, want, want["url"], mismatches)
            target = target or want["url"]
    if target is None:
        raise RuntimeError("No live listing was discovered")
    row = run_cli("detail", target, "--fresh")["rows"][0]
    count += fields(row, website_detail(page(target), target), target, mismatches)
    robots = run_cli("doctor", "--live")["robots"]
    count += fields(robots, {"rules": website_rules(read_json(client.cached(ROBOTS))["body"])}, "robots", mismatches)
    print(json.dumps({"fields": count, "mismatches": mismatches}, ensure_ascii=False, indent=2))
    return int(bool(mismatches))


if __name__ == "__main__":
    # Its cache, clock and history stay apart from the user's.
    for name in ("XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME"):
        if not Path(os.environ.get(name, "/")).resolve().is_relative_to("/tmp"):
            raise SystemExit(f"Set {name} to an isolated path under /tmp")
    os.environ["PUBLI24_MIN_INTERVAL"] = "10.1"
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
