"""Command line for public real-estate listings and local history."""
import argparse
from contextlib import redirect_stdout
import csv
import difflib
import hashlib
from importlib.resources import files
from io import StringIO
import json
import math
from pathlib import Path
import re
import signal
import sqlite3
import sys
from tempfile import TemporaryDirectory
import traceback
from urllib.parse import parse_qs, urlencode

from cli_session.cli import hint

from . import account, history
from .http import Client, Failure, ORIGIN, ROBOTS, SETTINGS, VERSION, checked, config, read_json
from .listings import DEALS, KINDS, detail_page, search_page, slug
from .schema import validate


EXIT = {0: "OK, empty or not found", 1: "Local failure", 2: "Invalid usage",
        3: "Upstream requires authentication", 4: "Upstream unavailable or unverified",
        5: "Blocked, cooling down or robots denied", 6: "Write sent, outcome unconfirmed"}
NEXT = {1: "Check local paths and configuration with publi24 doctor.",
        2: "Run publi24 --help or publi24 COMMAND --help.",
        3: "Use a public listing or search URL.",
        4: "Check Publi24 availability before retrying the read.",
        5: "Stop. Check publi24 doctor for robots policy and cooldown.",
        6: "Read the ad or conversation back before sending again."}
FIXTURES = files("publi24").joinpath("fixtures")
# Romania's 319 towns (municipii and orase) -> county slug, from Wikidata; null = a name two towns share
TOWNS = json.loads(files("publi24").joinpath("towns.json").read_text())
SORTS = {"newest": ("date", "desc"), "price-asc": ("price", "asc"), "price-desc": ("price", "desc")}  # orderby, ordered


BUDGET, BUDGET_ALL = 20, 200  # CONTRACT rule 16: network requests per run, then stop with next_cursor
PAGE_ROWS = 20  # assumed rows per search page (no capture of the page size exists), only for the --dry-run estimate
ARGV = []  # the arguments being parsed: a usage error's next_step quotes them with the typo fixed


class Parser(argparse.ArgumentParser):
    def __init__(self, **kwargs):
        super().__init__(allow_abbrev=False, **kwargs)

    def parse_args(self, args=None, namespace=None):
        ARGV[:] = sys.argv[1:] if args is None else args
        return super().parse_args(args, namespace)

    def error(self, message):
        failure = Failure(2, message)
        failure.next_step = hint(parser(), ARGV, message)
        raise failure


def fields(value):
    return [f for f in value.split(",") if f]


def project(rows, wanted):
    known = {key for row in rows for key in row}
    for field in wanted:
        if rows and field not in known:
            close = difflib.get_close_matches(field, sorted(known), 1, 0.6)
            failure = Failure(2, f"unknown field {field!r} in --fields")
            failure.next_step = (f"Did you mean {close[0]!r}? " if close else "") + "The fields of this command's rows: " + ", ".join(sorted(known)) + "."
            raise failure
    return [{field: row.get(field) for field in wanted} for row in rows]


def nonnegative(value):
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected a finite nonnegative number") from exc
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError("expected a finite nonnegative number")
    return int(parsed) if parsed.is_integer() else parsed


def positive(value):
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected a positive integer") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return parsed


def kind(value):
    return {"apartment": "apartments", "house": "houses"}.get(value, value)


def guid(value):
    if not re.fullmatch(account.GUID, value):
        raise argparse.ArgumentTypeError("expected an ad id like the one my-ads prints")
    return value


WRITES = {"reply", "edit-ad", "photo-add", "photo-remove", "photo-order", "ad-action"}
READS = set(account.ONE) | set(account.PAGED) | {"counters"}
ACCOUNT = WRITES | READS | {"auth-import", "auth-status", "my-ads", "ad", "stats", "inbox"}


def pagination(value):
    if not re.fullmatch(r"[1-9][0-9]{0,7}:[0-9]{1,4}", value):
        raise argparse.ArgumentTypeError("expected a page:offset cursor returned by search")
    return tuple(int(part) for part in value.split(":"))


NOTES = r"""Using it:
- `doctor --json` first: paths, config names, cached robots policy, cool-down. Public commands need no account. Keep runs sequential and small; exit 5: stop and look at doctor.
- `search --city Brașov --rooms 2 --limit 10 --json` (a town finds its county; a village needs --county; --fields title,price). A run has a request cap (higher with --all and for snapshot, detail pages included): truncated with next_cursor, pass it to --cursor. --dry-run prints the estimate. Use --details only when needed (without it a rooms or surface filter skips cards that omit the value).
- `diff` takes the snapshot's filters; `history` takes a listing ID and reads local observations. valid_from_local is the site's "Valabil din"; created_at_estimate is inferred from the ad number; snapshot prices are those seen when taken.
- `drift` checks fixtures offline, --live only when one live page is worth it. `selftest` offline, --live a paced public read. Missing or malformed optional fields warn (--soft-drift); --strict-drift fails on them; a required field failure names command and field.
- olx, storia and imobiliare take the same --city, --deal, --kind, --limit and --max-price; there add --currency EUR, only publi24 defaults to it.

Your account:
- `auth-import` first (reads the cookie file of a logged-in Chrome profile, starts no browser), then `auth-status` offline; later logins are read again by themselves.
- `my-ads` (--list inactive|waiting|rejected): its id goes to ad, stats --days N, edit-ad and the photo-* commands; its public_id to `inbox --ad` and `reply --ad`. `ad ID` holds the photo list (there is no photo-list). docs/COVERAGE.md lists every site page and what has no command. Reading the messages inside one conversation is not implemented.
- Every write prints the exact request and sends only with --confirm: show the preview to the user first. `edit-ad` takes --price and --description or --description-file; with --confirm it reads the form back (verified; exit 6 when it cannot). Check a write with `detail URL --fresh`.
- A block (403, 429, challenge) answering a confirmed write is exit 6: it may have been applied, read it back after the cool-down. Exit 5 on an account command: stop, open publi24.ro once in that Chrome; the CLI re-reads the cookies after the cool-down. Exit 3: the login ended or Chrome holds another account: log in again there (auth-import switches accounts on purpose).

Errors and scripts:
- Read ok, outcome, exit_code and next_step, not the message text. Exit 6: run the check in next_step, never resend first. In a pipe use `set -o pipefail`; never `| head -c` the JSON: use jq or --limit."""


def parser():
    p = Parser(prog="publi24", description="Read public real-estate listings and compare local observations.", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=NOTES)
    p.add_argument("--version", action="version", version=VERSION)
    p.add_argument("--json", action="store_true", help="Emit one JSON envelope. Accepted before or after the command.")
    sub = p.add_subparsers(dest="command", required=True)
    commands = {
        "search": "Find public listings with a bounded result by default.",
        "detail": "Read one public listing by URL.",
        "snapshot": "Observe all matching listings and save a local SQLite snapshot.",
        "diff": "Compare the last two local snapshots for a search.",
        "history": "Read local observations for a listing ID.",
        "doctor": "Show local configuration and cached robots policy.",
        "drift": "Validate parser shapes against packaged fixtures offline; --live checks one data page.",
        "raw": "Return the body of an allowed public GET route.",
        "selftest": "Check read commands offline or run a paced public smoke test with --live.",
        "auth-import": "Copy the Publi24 login cookies from a logged-in Chrome profile's files (one-time; no browser is started).",
        "auth-status": "Show the saved session offline: login expiry, cookie names, user agent.",
        "my-ads": "List your own ads with status, days left, views, phone reveals and message counts.",
        "ad": "Read one own ad's edit form values and photo list.",
        "stats": "Per-day statistics of one own ad: views, search appearances, favorites, phone reveals.",
        "inbox": "List your message conversations (inbox, sent, or one ad's).",
        "profile": "Your account profile (name, county, city, phone, notification flags).",
        "phones": "The phone numbers saved on your account.",
        "notification-settings": "Your e-mail, push and newsletter notification settings.",
        "credits": "Your credit balance.",
        "loyalty": "Your loyalty points and activity streak.",
        "missions": "Your loyalty missions of the day.",
        "billing-addresses": "Your saved billing addresses.",
        "cards": "Your saved payment cards (masked).",
        "courier-ads": "Your ads that can be sent by courier.",
        "notifications": "Your notification list, newest first.",
        "saved-searches": "Your saved searches (search agents).",
        "followed-users": "The sellers you follow.",
        "transactions": "Your credit transaction history.",
        "counters": "Cheap counters: active ads, new messages, unread notifications, auto-reposts, job counters.",
        "reply": "Preview or send a message in an existing conversation (needs --confirm to send).",
        "edit-ad": "Preview or apply a new price and/or description on an own ad (needs --confirm to send).",
        "ad-action": "Preview or apply deactivate, activate, remove or auto-renew on an own ad (needs --confirm to send).",
        "photo-add": "Preview or upload one photo to an own ad (needs --confirm to send).",
        "photo-remove": "Preview or delete one photo of an own ad (needs --confirm to send).",
        "photo-order": "Preview or set the photo order of an own ad (needs --confirm to send).",
    }
    for name, help_text in commands.items():
        command = sub.add_parser(name, help=help_text, description=help_text)
        command.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit one JSON envelope.")
        if name in {"search", "detail", "snapshot", "diff", "history", "my-ads", "inbox"}:
            command.add_argument("--format", choices=("jsonl", "csv"), help="Export rows without a JSON envelope.")
        if name in {"search", "snapshot", "history", "my-ads", "inbox"} | set(account.ONE) | set(account.PAGED):
            command.add_argument("--fields", type=fields, metavar="A,B", help="Keep only these keys of each row (for example title,price).")
        if name in {"search", "detail", "raw"}:
            command.add_argument("--fresh", action="store_true", help="Bypass cached responses.")
        if name in {"doctor", "drift", "selftest"}:
            command.add_argument("--live", action="store_true", help="Check the public site.")
        if name in {"search", "snapshot", "detail", "drift"}:
            policy = command.add_mutually_exclusive_group()
            policy.add_argument("--soft-drift", action="store_true",
                                help="Warn on missing or malformed optional fields (default).")
            policy.add_argument("--strict-drift", action="store_true",
                                help="Exit 4 on optional field warnings as well.")
        if name in {"search", "snapshot", "diff"}:
            command.add_argument("--deal", "--transaction", choices=DEALS, default="sale", help="Transaction type (default: sale).")
            command.add_argument("--kind", "--property", "--estate", "--category", type=kind, choices=KINDS, default="apartments", help="Property type (default: apartments).")
            command.add_argument("--county", help="Romanian county (judet) name or URL slug; optional with a town --city.")
            command.add_argument("--city", help="Locality name or URL slug. A town (municipiu/oras) finds its own county; "
                                                "a village or commune needs --county.")
            command.add_argument("--min-price", "--price-min", type=nonnegative, help="Minimum price in the site's selected currency.")
            command.add_argument("--max-price", "--price-max", type=nonnegative, help="Maximum price in the site's selected currency.")
            command.add_argument("--currency", choices=("eur", "ron"), help="Native search display/filter currency (default EUR).")
            command.add_argument("--rooms", type=positive, help="Exact room count.")
            command.add_argument("--min-surface", "--surface-min", type=nonnegative, help="Minimum usable surface (land area for land).")
            command.add_argument("--max-surface", "--surface-max", type=nonnegative, help="Maximum usable surface (land area for land).")
            command.add_argument("--floor", help="Floor number or site label, e.g. 0, 2, demisol.")
            command.add_argument("--seller", choices=("private", "agency"), help="Person or company as categorized by the site.")
        if name == "search":
            limit = command.add_mutually_exclusive_group()
            limit.add_argument("--limit", "--amount", "--count", "--max", type=positive, help="Maximum returned rows (default: 20).")
            limit.add_argument("--all", "--all-pages", action="store_true", help="Make extra requests through the last page. Use only when every result is requested.")
            command.add_argument("--cursor", type=pagination, help="Resume from next_cursor.")
            command.add_argument("--sort", choices=tuple(SORTS), help="Publi24's own order (default: the site's, newest first).")
        if name in {"search", "snapshot"}:
            command.add_argument("--details", action="store_true", help="GET one detail page per returned listing, inside the request budget "
                                                                        "(20 per run, 200 with --all or snapshot). Also needed to filter on a rooms or surface the search card omits.")
            command.add_argument("--dry-run", action="store_true", help="Send nothing; print the estimated and the maximum request count.")
        if name in {"detail", "raw"}:
            command.add_argument("url", help="Absolute public Publi24 URL.")
        if name == "history":
            command.add_argument("id", help="Listing ID from search or detail.")
        if name in WRITES:
            command.add_argument("--confirm", action="store_true", help="Send the request. Without it only a preview is shown.")
            command.add_argument("--dry-run", action="store_true", help="Only the preview, even with --confirm.")
        if name == "ad-action":
            command.add_argument("--reason", choices=account.DEACTIVATE_REASONS, default=account.DEACTIVATE_REASONS[2],
                                 help="Why a deactivation happens (the site asks; default: Alt motiv).")
        if name in {"ad", "stats", "edit-ad", "photo-add", "photo-remove", "photo-order", "ad-action"}:
            command.add_argument("ad_id", type=guid, help="Own ad id (the `id` that my-ads prints).")
        if name == "ad-action":
            command.add_argument("action", choices=account.AD_ACTIONS)
        if name in account.PAGED:
            command.add_argument("--page", "--cursor", type=positive, default=1, help="Page number; next_cursor is the next one.")
            command.add_argument("--limit", "--amount", "--count", "--max", type=positive, default=10, help="Rows per page (default: 10).")
        if name == "my-ads":
            command.add_argument("--list", dest="which", choices=tuple(account.LISTS), default="active", help="Which list (default: active).")
        if name == "stats":
            command.add_argument("--days", type=positive, default=30, help="Days of history (default: 30).")
        if name == "inbox":
            command.add_argument("--sent", action="store_true", help="Sent messages instead of the inbox.")
            command.add_argument("--unread", action="store_true", help="Only unread conversations.")
            command.add_argument("--ad", help="Only conversations about this ad (the `public_id` from my-ads).")
        if name == "reply":
            command.add_argument("inbox_id", help="Conversation id (the `id` of an inbox row).")
            command.add_argument("--ad", required=True, help="The ad's `public_id`.")
            command.add_argument("--title", required=True, help="The ad title, as the conversation shows it.")
            command.add_argument("--text", required=True, help="Message text.")
        if name == "edit-ad":
            command.add_argument("--price", type=nonnegative, help="New price in the ad's currency.")
            text = command.add_mutually_exclusive_group()
            text.add_argument("--description", help="New description text.")
            text.add_argument("--description-file", help="Read the new description from this file.")
        if name == "photo-add":
            command.add_argument("file", help="A .jpg, .jpeg, .png or .webp file.")
        if name == "photo-remove":
            command.add_argument("picture_id", type=positive, help="Picture id from `ad`.")
        if name == "photo-order":
            command.add_argument("--order", required=True, type=lambda v: [positive(x) for x in v.split(",")],
                                 help="Every picture id from `ad`, comma separated, in the new order.")
        if name == "drift":
            command.add_argument("--url", help="Public search or detail URL for --live (defaults to an apartment search).")
    return p


def query(args):
    county = args.county
    if args.city and not county:
        county = TOWNS.get(slug(args.city), "")
        if not county:
            raise Failure(2, f"--city {args.city}: " + ("several towns share this name" if slug(args.city) in TOWNS
                                                         else "not a town (municipiu/oras) in the bundled list") + "; add --county")
    locations = [slug(value) for value in (county, args.city) if value is not None]
    if locations == ["bucuresti", "bucuresti"]:  # Bucharest is its own county page
        locations = locations[:1]
    if not all(locations):
        raise Failure(2, "County and city must contain letters or digits")
    url = f"{ORIGIN}/anunturi/imobiliare/{DEALS[args.deal]}/{KINDS[args.kind]}/"
    if locations:
        url += "/".join(locations) + "/"
    for low, high in ((args.min_price, args.max_price), (args.min_surface, args.max_surface)):
        if low is not None and high is not None and low > high:
            raise Failure(2, "Minimum cannot exceed maximum")
    floor = None
    if args.floor is not None:
        floor = slug(args.floor).replace("-", " ")
        if re.fullmatch(r"-\d+", args.floor.strip()):
            raise Failure(2, "Use the site's floor label for a basement")
        if floor.isdigit():
            floor = "etaj " + floor if int(floor) else "parter"
        if not floor:
            raise Failure(2, "Floor label must contain letters or digits")
    params = {"minprice": args.min_price, "maxprice": args.max_price, "currency": args.currency,
              "storey": floor, "commercial": {"agency": "true", "private": "false"}.get(args.seller)}
    if getattr(args, "sort", None):
        params["orderby"], params["ordered"] = SORTS[args.sort]
    params = {key: value for key, value in params.items() if value is not None}
    if params:
        url += "?" + urlencode(params)
    scope = json.dumps([url, args.rooms, args.min_surface, args.max_surface], separators=(",", ":"))
    return url, scope, locations


def in_range(value, lower, upper):
    if lower is None and upper is None:
        return True
    return value is not None and (lower is None or value >= lower) and (upper is None or value <= upper)


def fetch(client, url, *, force=False):
    return validate(client.fetch(url, force=force), "response")


def with_detail(client, row, warnings):
    updated, _ = detail_page(fetch(client, row["url"]), warnings)
    if updated is None:
        return {**row, "detail_status": "not_found", "detail_retrieved_utc": None}
    validate(updated, "detail", warnings)
    preserve = {"source_url", "retrieved_utc"}
    if row["price"] is not None:
        preserve.update(("price", "currency"))
    return {**row, **{key: value for key, value in updated.items() if value is not None
                      and key not in preserve},
            "detail_status": "ok", "detail_source_url": updated["source_url"],
            "detail_retrieved_utc": updated["retrieved_utc"]}


def search(client, args, url, locations, warnings):
    result = {"source_url": url, "rows": [], "pages": 0, "detail_pages": 0,
              "next_cursor": None, "truncated": False, "unverified": 0, "site_reported_total": None, "site_build": None}
    rows = result["rows"]
    page, offset = getattr(args, "cursor", None) or (1, 0)
    every = args.command == "snapshot" or args.all
    limit = None if every else args.limit or 20
    budget = BUDGET_ALL if every else BUDGET
    result["max_requests"] = budget
    start = client.requests
    next_url = url + (("&" if "?" in url else "?") + f"pag={page}" if page > 1 else "")
    seen = set()
    surface = "land_m2" if args.kind == "land" else "usable_m2"
    filters_surface = args.min_surface is not None or args.max_surface is not None
    filters_price = args.min_price is not None or args.max_price is not None
    currency = (args.currency or "eur").upper()
    while next_url:
        if client.requests - start >= budget:
            result["next_cursor"] = f"{page}:{offset}"
            break
        parts, base = checked(next_url, "search"), checked(url, "search")
        params = parse_qs(parts.query)
        if (parts.path != base.path or {k: v for k, v in params.items() if k != "pag"} != parse_qs(base.query)
                or params.get("pag", ["1"]) != [str(page)]):
            raise Failure(4, "search.next_url changed the search filters or repeated a page", "drift")
        response = fetch(client, next_url)
        if response["status"] != 200:
            raise Failure(4, "Search page unavailable. Check the site's location/category slugs.")
        data = search_page(response, warnings)
        for row in data["rows"]:
            validate(row, "search", warnings)
        if data["page"] != page or offset > len(data["rows"]):
            raise Failure(4, "The requested page or offset is no longer available")
        result["pages"] += 1
        result["site_reported_total"] = data["total"]
        result["site_build"] = data["site_build"] or result["site_build"]
        next_url = data["next_url"]
        for index, row in enumerate(data["rows"][offset:], offset):
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            expected = zip(locations, (row["county"], row["city"]), strict=False)  # a county alone, or no place, names fewer than two
            if any(actual and slug(actual) != wanted for wanted, actual in expected):
                continue
            if filters_price and (row["currency"] != currency
                                  or not in_range(row["price"], args.min_price, args.max_price)):
                continue
            if args.rooms is not None and row["rooms"] not in (args.rooms, None):
                continue
            if args.seller and row["seller_type"] not in (args.seller, None):
                continue
            needs_detail = ((args.rooms is not None and row["rooms"] is None) or
                            (filters_surface and row[surface] is None))
            if needs_detail and not args.details:  # the card cannot confirm the filter and a detail read is not asked for
                result["unverified"] += 1
                continue
            if not needs_detail and not in_range(row[surface], args.min_surface, args.max_surface):
                continue
            if args.details:
                if client.requests - start >= budget:
                    result["next_cursor"] = f"{page}:{index}"
                    break
                result["detail_pages"] += 1
                row = with_detail(client, row, warnings)
            if args.rooms is not None and row["rooms"] != args.rooms:
                continue
            if not in_range(row[surface], args.min_surface, args.max_surface):
                continue
            if args.seller and row["seller_type"] not in (args.seller, None):
                continue
            if args.seller and row["seller_type"] is None:
                row["seller_type"] = args.seller
            rows.append(row)
            if limit and len(rows) == limit:
                if index + 1 < len(data["rows"]):
                    result["next_cursor"] = f"{page}:{index + 1}"
                elif next_url:
                    result["next_cursor"] = f"{page + 1}:0"
                return result
        if result["next_cursor"]:  # the budget ran out inside this page
            break
        page, offset = page + 1, 0
    return result


def doctor(client, config_path, settings, live):
    if live:
        fetch(client, ROBOTS, force=True)
    return {"tool_version": VERSION, "python_version": sys.version.split()[0],
            "config_path": str(config_path), "config_names": sorted(settings),
            "supported_config_names": list(SETTINGS), "secret_names": [],
            "auth_source": "chrome-cookies" if account.status()["cookie_names"] else "none",
            "cache_path": str(client.cache), "state_path": str(client.state),
            "history_path": str(history.database()), "max_age_seconds": client.max_age,
            "robots": client.robots_status(), "clock": read_json(client.clock), "exit_codes": EXIT}


def fixture(name):
    return {"source_url": fixture_urls()[name], "status": 200,
            "retrieved_utc": "2026-01-01T00:00:00+00:00",
            "body": FIXTURES.joinpath(name + ".html").read_text(encoding="utf-8")}


def fixture_urls():
    return json.loads(FIXTURES.joinpath("urls.json").read_text(encoding="utf-8"))


class FixtureClient(Client):
    def fetch(self, url, *, force=False):
        checked(url)
        expected = fixture_urls()
        if url == ROBOTS:
            return {"source_url": ROBOTS, "status": 200, "time": 0,
                    "retrieved_utc": "2026-01-01T00:00:00+00:00", "body": "User-agent: *\nAllow: /\n"}
        if url == expected["detail"]:
            return fixture("detail")
        if url == expected["search"]:
            return fixture("search")
        if url == expected["search"] + "?pag=2":
            result = fixture("search")
            result["source_url"] = url
            result["body"] = result["body"].replace('class="current"><a>1', 'class="current"><a>2')
            return result
        raise Failure(4, "Offline selftest has no fixture for this route")


def drift(args, client, warnings):
    if args.url and not args.live:
        raise Failure(2, "--url requires --live")
    shapes = fixture_urls()
    result = {"fixtures": {}, "live": None}
    for name in shapes:
        source = fixture(name)
        rows = search_page(source, warnings)["rows"] if name == "search" else [detail_page(source, warnings)[0]]
        for row in rows:
            validate(row, name, warnings)
        result["fixtures"][name] = "ok"
    if args.live:
        url = args.url or ORIGIN + "/anunturi/imobiliare/de-vanzare/apartamente/"
        parts = checked(url)
        name = "detail" if parts.path.endswith(".html") else "search"
        checked(url, name)
        response = fetch(client, url, force=True)
        if response["status"] != 200:
            raise Failure(4, "Live drift requires an active listing or search page")
        if name == "search":
            data = search_page(response, warnings)
            rows, build = data["rows"], data["site_build"]
        else:
            row, build = detail_page(response, warnings)
            rows = [row]
        for item in rows:
            validate(item, name, warnings)
        result["live"] = {"source_url": url, "retrieved_utc": response["retrieved_utc"],
                          "kind": name, "site_build": build, "body_sha256": hashlib.sha256(
                              response["body"].encode()).hexdigest()}
    return result


def selftest(live):
    rows = []
    stopped = False
    with TemporaryDirectory(prefix="publi24-selftest-") as directory:
        path = Path(directory) / "history.sqlite3"

        def check(name, *flags, reason=None):
            nonlocal stopped
            if reason or stopped:
                rows.append({"command": name, "status": "n.a.", "reason": reason or "Stopped after a site block"})
                return {}
            stdout = StringIO()
            with redirect_stdout(stdout):
                code = main([name, *flags, "--json"], min_interval=10.1, history_path=path,
                            client_type=Client if live else FixtureClient)
            result = json.loads(stdout.getvalue())
            rows.append({"command": name, "status": "fail" if code else "ok",
                         "reason": result["error"]["message"] if code else result["outcome"]})
            stopped = code == 5
            return result["data"] or {}

        check("doctor", *(("--live",) if live else ()))
        scope = ("--city", "Predeal", "--deal", "rent") if live else ("--city", "Brașov")
        search_data = check("search", *scope, "--limit", "1", "--fresh")
        matches = search_data.get("rows", [])
        url = matches[0]["url"] if matches else None
        check("detail", *((url, "--fresh") if url else ()),
              reason=None if url else "Search discovered no active listing")
        drift_url = url or search_data.get("source_url")
        check("drift", *(("--live", "--url", drift_url) if live and drift_url else ()))
        check("raw", ROBOTS)
        snapshot = check("snapshot", *scope)
        check("diff", *scope)
        observations = snapshot.get("rows", [])
        if observations:
            check("history", observations[0]["id"])
        else:
            check("history", reason="No listing ID was observed in the temporary snapshot")
    return {"live": live, "rows": rows}


def account_command(client, args, warnings):
    name = args.command
    if name == "auth-import":
        return account.import_session(client), "ok"
    if name == "auth-status":
        return account.status(), "ok"
    if name in account.ONE:
        return account.read_one(client, name), "ok"
    if name in account.PAGED:
        return account.read_paged(client, name, args.page, args.limit), "ok"
    if name == "counters":
        return account.counters(client), "ok"
    if name == "my-ads":
        return account.my_ads(client, args.which, warnings), "ok"
    if name == "inbox":
        return account.inbox(client, args.sent, args.unread, args.ad), "ok"
    if name in ("ad", "stats"):
        data = account.ad(client, args.ad_id) if name == "ad" else account.stats(client, args.ad_id, args.days)
        return ({"rows": [data]}, "ok") if data else ({"rows": []}, "not_found")
    if name == "edit-ad":
        if args.price is None and args.description is None and args.description_file is None:
            raise Failure(2, "Give --price and/or --description or --description-file")
        text = args.description
        if args.description_file:
            text = Path(args.description_file).read_text(encoding="utf-8")
        plan = account.edit_plan(client, args.ad_id, args.price, text)
    elif name == "ad-action":
        plan = account.action_plan(client, args.ad_id, args.action, args.reason)
    elif name == "reply":
        plan = account.reply_plan(client, args.inbox_id, args.ad, args.title, args.text)
    elif name == "photo-add":
        plan = account.upload_plan(client, args.ad_id, args.file)
    elif name == "photo-remove":
        plan = account.remove_plan(client, args.ad_id, args.picture_id)
    else:
        plan = account.order_plan(client, args.ad_id, args.order)
    if plan is None:
        return {"rows": []}, "not_found"
    return (account.send(client, plan), "ok") if args.confirm and not args.dry_run else (account.preview(plan), "preview")


def export(rows, output_format, stream):
    if output_format == "jsonl":
        for row in rows:
            print(json.dumps(row, ensure_ascii=False), file=stream)
        return
    keys = list(dict.fromkeys(key for row in rows for key in row))
    if keys:
        writer = csv.DictWriter(stream, fieldnames=keys, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict))
                             else value for key, value in row.items()})


def main(argv=None, *, min_interval=0, history_path=None, client_type=Client):
    signal.signal(signal.SIGTERM, signal.default_int_handler)  # a stopped write still gets its envelope
    argv = list(sys.argv[1:] if argv is None else argv)
    json_requested = "--json" in argv
    client = None
    data, outcome, error, exit_code = None, "ok", None, 0
    try:
        args = parser().parse_args(argv)
        output_format = getattr(args, "format", None)
        if json_requested and output_format:
            raise Failure(2, "Choose either --json or --format")
        path, settings = config()
        try:
            max_age = int(settings.get("PUBLI24_MAX_AGE", 300))
            interval = float(settings.get("PUBLI24_MIN_INTERVAL", 0))
            if max_age < 0 or not math.isfinite(interval) or interval < 0:
                raise ValueError
        except ValueError as exc:
            raise Failure(1, "PUBLI24_MAX_AGE and PUBLI24_MIN_INTERVAL must be nonnegative seconds "
                          "(integer for PUBLI24_MAX_AGE)") from exc
        client = client_type(max_age, getattr(args, "fresh", False) or args.command == "snapshot",
                             max(min_interval, interval))
        warnings = []
        strict = getattr(args, "strict_drift", False)
        if args.command in {"search", "snapshot", "diff"}:
            url, scope, locations = query(args)
            if args.command == "diff":
                data = {"source_url": url, **history.compare(scope, history_path, warnings=warnings)}
                if len(data["snapshots"]) < 2:
                    outcome = "insufficient_snapshots"
            elif args.dry_run:
                every = args.command == "snapshot" or args.all
                budget = BUDGET_ALL if every else BUDGET
                rows = None if every else args.limit or 20
                data = {"dry_run": True, "max_requests": budget, "rows": [], "estimated_requests": budget if rows is None else
                        min(budget, -(-rows // PAGE_ROWS) + (rows if args.details else 0))}
            else:
                data = search(client, args, url, locations, warnings)
                data["truncated"] = bool(data["next_cursor"])
        elif args.command == "history":
            if not re.fullmatch(r"[a-z0-9]{32}", args.id):
                raise Failure(2, "Use the listing ID returned by search or detail")
            data = {"rows": history.lookup(args.id, history_path)}
            for row in data["rows"]:
                validate(row, "search", warnings)
            if not data["rows"]:
                outcome = "not_found"
        elif args.command == "doctor":
            data = doctor(client, path, settings, args.live)
        elif args.command == "drift":
            data = drift(args, client, warnings)
        elif args.command == "detail":
            checked(args.url, "detail")
            row, build = detail_page(fetch(client, args.url), warnings)
            if row is not None:
                validate(row, "detail", warnings)
            data = {"site_build": build, "rows": [row] if row else []}
            if row is None:
                outcome = "not_found"
        elif args.command == "raw":
            data = dict(fetch(client, args.url))
            data.pop("time")
            if data["status"] != 200:
                outcome = "not_found"
        elif args.command in ACCOUNT:
            data, outcome = account_command(client, args, warnings)
        elif args.command == "selftest":
            data = selftest(args.live)
            if any(row["status"] == "fail" for row in data["rows"]):
                raise Failure(4, "One or more read checks failed. See the selftest rows.", "selftest_failed")
        if strict and warnings:
            raise Failure(4, warnings[0], "drift")
        if args.command == "snapshot" and not args.dry_run:
            if data["truncated"]:  # a partial snapshot would make diff report the unread rest as removed
                data["snapshot_id"] = None
                warnings.append(f"The snapshot needs more than {BUDGET_ALL} requests, so it was not saved. Narrow the filters.")
            else:
                data.update(history.record(scope, data, history_path))
        if getattr(args, "fields", None):  # after the snapshot is saved: the history keeps whole rows
            data["rows"] = project(data["rows"], args.fields)
        if "rows" in data:  # CONTRACT rule 8: every list says whether it was cut
            data = {"truncated": False, "next_cursor": None, **data}
        if warnings:
            data["warnings"] = warnings
        if outcome == "ok" and "rows" in data and not data["rows"]:
            outcome = "empty"
    except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001 - every failure leaves through the envelope
        if not isinstance(exc, Failure):
            why = ("Interrupted" if isinstance(exc, KeyboardInterrupt) else "Local configuration, storage or output failed"
                   if isinstance(exc, (OSError, sqlite3.Error, ValueError, OverflowError)) else f"Unexpected error ({type(exc).__name__})")
            if why.startswith("Unexpected"):
                traceback.print_exc()
            exc = account.unconfirmed(client.wrote[0], why, client.wrote[1]) if client and client.wrote else Failure(1, why)
        exit_code, outcome = exc.exit_code, "unconfirmed" if exc.exit_code == 6 else exc.kind
        message, next_step = str(exc), NEXT[exit_code]
        if outcome == "drift":
            message = f"{args.command}: {message}"
            next_step = "Run publi24 drift --live for a public page, then report the named field if it persists."
        if outcome == "selftest_failed":
            next_step = "See the failed command and reason in the selftest output."
        else:
            data = None
        if exit_code == 5 and args.command in ACCOUNT:
            next_step = account.RELOGIN
        error = {"code": exc.kind, **({"reason": "busy"} if exc.kind == "busy" else {}), "message": message, "retryable": exc.retryable,
                 "write_happened": exc.write_happened, "next_step": exc.next_step or next_step}
    if client:
        data = {"requests": client.requests, "cache_hits": client.cache_hits, **(data or {})}
    if not json_requested and data and "live" in data and "rows" in data:
        print(f"{'COMMAND':<10} {'STATUS':<6} REASON")
        for row in data["rows"]:
            print(f"{row['command']:<10} {row['status']:<6} {row['reason']}")
    elif json_requested or (not error and not output_format and args.command != "raw"):
        print(json.dumps({"schema_version": 2, "ok": error is None, "outcome": outcome,
                          "exit_code": exit_code, "data": data, "error": error}, ensure_ascii=False))
    elif error:
        print(error["message"] + (f". {error['next_step']}" if exit_code == 6 else ""), file=sys.stderr)
    elif args.command == "raw":
        print(data["body"])
    else:
        export(data["rows"], output_format, sys.stdout)
    return exit_code
