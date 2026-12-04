# Publi24 CLI

Search public Romanian real-estate listings, read details and compare locally
observed asking prices. This unofficial client uses anonymous HTTPS GETs.

## Install

From the checkout on Linux or macOS with Python 3.11.5 or newer:

```sh
git clone https://github.com/mihailmariusiondev/publi24-cli.git && cd publi24-cli
python3 -m pip install .
```

With [uv](https://docs.astral.sh/uv/), use `uv tool install .` for an isolated
installation. Run `publi24 --version` and `publi24 selftest` to verify it.

## Examples

```sh
publi24 doctor --json
publi24 search --city Brașov --deal rent --limit 3 --json
publi24 detail "$LISTING_URL" --format jsonl
publi24 snapshot --city Brașov --deal rent --json
publi24 diff --city Brașov --deal rent --format jsonl
publi24 history "$LISTING_ID" --format csv
```

Take the URL and ID from a search result. Search defaults to apartment sales
and at most 20 rows. Town names infer their county using the bundled Wikidata
table. Supply `--county` for villages, communes and ambiguous town names.
`--all` follows pagination. `--cursor` takes `next_cursor` from JSON with the
original filters. Site ordering and counts can differ from the exported rows.

Search uses the displayed price and selected currency. Standalone detail reports
the listing's original currency. Room and surface filters can fetch detail
pages when cards omit a value. `--details` fetches one detail page per row.
A vanished listing is marked `detail_status: "not_found"`.

Run the same snapshot periodically to build comparisons. Snapshots save in a
local SQLite transaction after a complete fetch. Diff and history are offline.
A missing ID was absent in the latest observed results. Repriced rows compare
numeric prices and currencies. Snapshots from older versions may contain
different prices because earlier parsers read structured data or misread
comma-grouped prices.

## Configuration

Environment variables override `config` at
`${XDG_CONFIG_HOME:-~/.config}/publi24/config`. Copy [config.example](config.example)
there if you want to set values. Cache, cooldown and history use the XDG cache,
state and data directories. `doctor --json` shows their resolved paths and the
cached robots policy. `doctor --live` fetches robots.txt.

The client obeys the site's robots rules, spaces requests and stops on a block.
It records the cooldown locally and uses Retry-After when supplied. On exit 5,
check offline doctor before making another request.

## Output

`--json` emits one schema-version-2 envelope with `ok`, `outcome`, `exit_code`,
`data` and `error`. `--format jsonl` or `--format csv` emits listing or change
rows. CSV encodes arrays and objects as JSON. Rows carry a source URL and
retrieval time. `valid_from_local` holds the site's “Valabil din” display.
`created_at_estimate` is inferred from the ad number when plausible.

Required listing field failures identify the command and field and exit 4.
Missing or malformed optional fields appear in `data.warnings` by default.
Use `--strict-drift` when you need optional-field warnings to fail the command.
`drift` inspects bundled fixtures offline. `drift --live` checks one public page.
`raw` accepts only supported routes in the [endpoint inventory](publi24/endpoints.json).

- 0 — Success, empty search, missing listing or insufficient snapshots
- 1 — Local configuration or storage failure
- 2 — Invalid usage
- 3 — Upstream authentication required
- 4 — Upstream unavailable or response shape unverified
- 5 — Robots denial, access block, challenge or active cooldown

## Command reference

Run `publi24 COMMAND --help` for flag descriptions.

<!-- cli-help:start -->

```text
usage: publi24 [-h] [--version] [--json]
       {search,detail,snapshot,diff,history,doctor,drift,raw,selftest} ...
```

**`search`** — Find public listings with a bounded result by default.

```text
usage: publi24 search [-h] [--json] [--format {jsonl,csv}] [--fresh] [--soft-drift |
       --strict-drift] [--deal {sale,rent}] [--kind {apartments,houses,land}] [--county
       COUNTY] [--city CITY] [--min-price MIN_PRICE] [--max-price MAX_PRICE] [--currency
       {eur,ron}] [--rooms ROOMS] [--min-surface MIN_SURFACE] [--max-surface MAX_SURFACE]
       [--floor FLOOR] [--seller {private,agency}] [--limit LIMIT | --all] [--cursor CURSOR]
       [--sort {newest,price-asc,price-desc}] [--details]
```

**`detail`** — Read one public listing by URL.

```text
usage: publi24 detail [-h] [--json] [--format {jsonl,csv}] [--fresh] [--soft-drift |
       --strict-drift] url
```

**`snapshot`** — Observe all matching listings and save a local SQLite snapshot.

```text
usage: publi24 snapshot [-h] [--json] [--format {jsonl,csv}] [--soft-drift | --strict-drift]
       [--deal {sale,rent}] [--kind {apartments,houses,land}] [--county COUNTY] [--city CITY]
       [--min-price MIN_PRICE] [--max-price MAX_PRICE] [--currency {eur,ron}] [--rooms ROOMS]
       [--min-surface MIN_SURFACE] [--max-surface MAX_SURFACE] [--floor FLOOR] [--seller
       {private,agency}] [--details]
```

**`diff`** — Compare the last two local snapshots for a search.

```text
usage: publi24 diff [-h] [--json] [--format {jsonl,csv}] [--deal {sale,rent}] [--kind
       {apartments,houses,land}] [--county COUNTY] [--city CITY] [--min-price MIN_PRICE]
       [--max-price MAX_PRICE] [--currency {eur,ron}] [--rooms ROOMS] [--min-surface
       MIN_SURFACE] [--max-surface MAX_SURFACE] [--floor FLOOR] [--seller {private,agency}]
```

**`history`** — Read local observations for a listing ID.

```text
usage: publi24 history [-h] [--json] [--format {jsonl,csv}] id
```

**`doctor`** — Show local configuration and cached robots policy.

```text
usage: publi24 doctor [-h] [--json] [--live]
```

**`drift`** — Validate parser shapes against packaged fixtures offline; --live checks one data page.

```text
usage: publi24 drift [-h] [--json] [--live] [--soft-drift | --strict-drift] [--url URL]
```

**`raw`** — Return the body of an allowed public GET route.

```text
usage: publi24 raw [-h] [--json] [--fresh] url
```

**`selftest`** — Check read commands offline or run a paced public smoke test with --live.

```text
usage: publi24 selftest [-h] [--json] [--live]
```

<!-- cli-help:end -->

## Development

```sh
uv sync --locked
uv run --locked pytest
uv run --locked python scripts/command-inventory.py --check
```

Update this command reference with `uv run --locked python scripts/command-inventory.py`.
The test suite disables sockets and uses synthetic fixtures. For a paced smoke
test against public pages, run `publi24 selftest --live`.

See the [changelog](CHANGELOG.md), [MIT license](LICENSE) and
[security reporting instructions](SECURITY.md).
