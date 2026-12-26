# Publi24 CLI

Search public Romanian real-estate listings, read details and compare locally
observed asking prices. This unofficial client uses HTTPS GETs, anonymous until
`publi24 auth-import` saves a session, which public reads then use too. It also
manages your own ads, statistics, photos and messages with the login cookies of
your own Chrome, over plain HTTP; it never starts or drives a browser.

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
`--all` follows pagination. Every run stops after 20 network requests (search
pages and detail pages together), or 200 with `--all` or for `snapshot`, and
returns `next_cursor` with `truncated`; `--cursor` takes `next_cursor` from
JSON with the original filters. Cached pages cost nothing. `--dry-run` sends
nothing and prints `estimated_requests` and `max_requests` (the estimate
assumes 20 rows per page: no capture of the page size exists). Site ordering
and counts can differ from the exported rows.

Search uses the displayed price and selected currency. Standalone detail reports
the listing's original currency. Room and surface filters read the cards only: a row whose
card omits the value is skipped and counted in `unverified`; add `--details`
to read its detail page (inside the request budget). `--details` fetches one
detail page per row.
A vanished listing is marked `detail_status: "not_found"`.

Run the same snapshot periodically to build comparisons. Snapshots save in a
local SQLite transaction after a complete fetch; one that the 200-request
budget cuts comes back `truncated` with `snapshot_id: null` and is not saved
(narrow the filters). Diff and history are offline.
A missing ID was absent in the latest observed results. Repriced rows compare
numeric prices and currencies. Snapshots from older versions may contain
different prices because earlier parsers read structured data or misread
comma-grouped prices.

## Your own account

```sh
publi24 auth-import            # copies the publi24.ro cookies from a logged-in Chrome profile's files
publi24 my-ads --json          # status, days left, views, phone reveals, messages
publi24 stats "$AD_ID" --days 30 --json
publi24 inbox --json           # --sent, --unread, --ad PUBLIC_ID
publi24 edit-ad "$AD_ID" --price 1200 --description-file text.txt    # preview only
publi24 edit-ad "$AD_ID" --price 1200 --confirm                      # sends
publi24 photo-add "$AD_ID" photo.jpg | photo-remove "$AD_ID" PICTURE_ID | photo-order "$AD_ID" --order ID,ID
publi24 reply CONVERSATION_ID --ad PUBLIC_ID --title "Ad title" --text "Hello"
```

`auth-import` reads Chrome's cookie file (through `cli-session`) from the profile in
`PUBLI24_CHROME_PROFILE`, which must hold a login. Requests then use that Chrome's cookies and headers (built from the profile's version file, or
`PUBLI24_USER_AGENT`). A logged-out read refreshes the session from Chrome once and is repeated once, never a write; the swap happens only when Chrome's
own-ads page lists an ad this CLI has seen on the saved account (`auth-import` resets
that, so it is also how to switch accounts). If Chrome has no newer session the command starts the cooldown (exit 5); open
publi24.ro once in that Chrome and retry after the cooldown.
Redirects to the login page that Chrome's cookies do not fix end in exit 3. Every write (`edit-ad`, `reply`, `photo-add`,
`photo-remove`, `photo-order`) prints the exact request and sends nothing unless
`--confirm` is given. `edit-ad` rebuilds the site's own form submission (price and
description changed, everything else as the page holds it) and reads the form back
afterwards; it and `ad-action` exit 6 when the read-back fails or does not show the change. A write answered 403, 429 or with a challenge
starts the cooldown and exits 6 too (it may have been applied): read it back once the cooldown ends. Known limits: `inbox` lists rows but conversation pages
(read one thread) are not implemented, because no conversation was ever available
to observe; `reply` follows the site's own script and was never observed on a
live thread; `ad` pages beyond the first of a long list are not followed.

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
rows. Every `rows` list comes with `truncated` and `next_cursor` (null when there is nothing to resume). CSV encodes arrays and objects as JSON. Rows carry a source URL and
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
- 5 — Robots denial, access block, challenge or active cooldown (a block that answers a write is 6)
- 6 — Write sent, outcome unconfirmed: `next_step` names the read that settles it; never resend first

## Command reference

Run `publi24 COMMAND --help` for flag descriptions.

<!-- cli-help:start -->

```text
usage: publi24 [-h] [--version] [--json]
       {search,detail,snapshot,diff,history,doctor,drift,raw,selftest,auth-import,auth-status,my-ads,ad,stats,inbox,profile,phones,notification-settings,credits,loyalty,missions,billing-addresses,cards,courier-ads,notifications,saved-searches,followed-users,transactions,counters,reply,edit-ad,ad-action,photo-add,photo-remove,photo-order}
       ...
```

**`search`** — Find public listings with a bounded result by default.

```text
usage: publi24 search [-h] [--json] [--format {jsonl,csv}] [--fields A,B] [--fresh]
       [--soft-drift | --strict-drift] [--deal {sale,rent}] [--kind {apartments,houses,land}]
       [--county COUNTY] [--city CITY] [--min-price MIN_PRICE] [--max-price MAX_PRICE]
       [--currency {eur,ron}] [--rooms ROOMS] [--min-surface MIN_SURFACE] [--max-surface
       MAX_SURFACE] [--floor FLOOR] [--seller {private,agency}] [--limit LIMIT | --all]
       [--cursor CURSOR] [--sort {newest,price-asc,price-desc}] [--details] [--dry-run]
```

**`detail`** — Read one public listing by URL.

```text
usage: publi24 detail [-h] [--json] [--format {jsonl,csv}] [--fresh] [--soft-drift |
       --strict-drift] url
```

**`snapshot`** — Observe all matching listings and save a local SQLite snapshot.

```text
usage: publi24 snapshot [-h] [--json] [--format {jsonl,csv}] [--fields A,B] [--soft-drift |
       --strict-drift] [--deal {sale,rent}] [--kind {apartments,houses,land}] [--county
       COUNTY] [--city CITY] [--min-price MIN_PRICE] [--max-price MAX_PRICE] [--currency
       {eur,ron}] [--rooms ROOMS] [--min-surface MIN_SURFACE] [--max-surface MAX_SURFACE]
       [--floor FLOOR] [--seller {private,agency}] [--details] [--dry-run]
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
usage: publi24 history [-h] [--json] [--format {jsonl,csv}] [--fields A,B] id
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

**`auth-import`** — Copy the Publi24 login cookies from a logged-in Chrome profile's files (one-time; no browser is started).

```text
usage: publi24 auth-import [-h] [--json]
```

**`auth-status`** — Show the saved session offline: login expiry, cookie names, user agent.

```text
usage: publi24 auth-status [-h] [--json]
```

**`my-ads`** — List your own ads with status, days left, views, phone reveals and message counts.

```text
usage: publi24 my-ads [-h] [--json] [--format {jsonl,csv}] [--fields A,B] [--list
       {active,inactive,waiting,rejected}]
```

**`ad`** — Read one own ad's edit form values and photo list.

```text
usage: publi24 ad [-h] [--json] ad_id
```

**`stats`** — Per-day statistics of one own ad: views, search appearances, favorites, phone reveals.

```text
usage: publi24 stats [-h] [--json] [--days DAYS] ad_id
```

**`inbox`** — List your message conversations (inbox, sent, or one ad's).

```text
usage: publi24 inbox [-h] [--json] [--format {jsonl,csv}] [--fields A,B] [--sent] [--unread]
       [--ad AD]
```

**`profile`** — Your account profile (name, county, city, phone, notification flags).

```text
usage: publi24 profile [-h] [--json] [--fields A,B]
```

**`phones`** — The phone numbers saved on your account.

```text
usage: publi24 phones [-h] [--json] [--fields A,B]
```

**`notification-settings`** — Your e-mail, push and newsletter notification settings.

```text
usage: publi24 notification-settings [-h] [--json] [--fields A,B]
```

**`credits`** — Your credit balance.

```text
usage: publi24 credits [-h] [--json] [--fields A,B]
```

**`loyalty`** — Your loyalty points and activity streak.

```text
usage: publi24 loyalty [-h] [--json] [--fields A,B]
```

**`missions`** — Your loyalty missions of the day.

```text
usage: publi24 missions [-h] [--json] [--fields A,B]
```

**`billing-addresses`** — Your saved billing addresses.

```text
usage: publi24 billing-addresses [-h] [--json] [--fields A,B]
```

**`cards`** — Your saved payment cards (masked).

```text
usage: publi24 cards [-h] [--json] [--fields A,B]
```

**`courier-ads`** — Your ads that can be sent by courier.

```text
usage: publi24 courier-ads [-h] [--json] [--fields A,B]
```

**`notifications`** — Your notification list, newest first.

```text
usage: publi24 notifications [-h] [--json] [--fields A,B] [--page PAGE] [--limit LIMIT]
```

**`saved-searches`** — Your saved searches (search agents).

```text
usage: publi24 saved-searches [-h] [--json] [--fields A,B] [--page PAGE] [--limit LIMIT]
```

**`followed-users`** — The sellers you follow.

```text
usage: publi24 followed-users [-h] [--json] [--fields A,B] [--page PAGE] [--limit LIMIT]
```

**`transactions`** — Your credit transaction history.

```text
usage: publi24 transactions [-h] [--json] [--fields A,B] [--page PAGE] [--limit LIMIT]
```

**`counters`** — Cheap counters: active ads, new messages, unread notifications, auto-reposts, job counters.

```text
usage: publi24 counters [-h] [--json]
```

**`reply`** — Preview or send a message in an existing conversation (needs --confirm to send).

```text
usage: publi24 reply [-h] [--json] [--confirm] [--dry-run] --ad AD --title TITLE --text TEXT
       inbox_id
```

**`edit-ad`** — Preview or apply a new price and/or description on an own ad (needs --confirm to send).

```text
usage: publi24 edit-ad [-h] [--json] [--confirm] [--dry-run] [--price PRICE] [--description
       DESCRIPTION | --description-file DESCRIPTION_FILE] ad_id
```

**`ad-action`** — Preview or apply deactivate, activate, remove or auto-renew on an own ad (needs --confirm to send).

```text
usage: publi24 ad-action [-h] [--json] [--confirm] [--dry-run] [--reason {S-a realizat prin
       Publi24,S-a realizat prin alt portal,Alt motiv}] ad_id
       {deactivate,activate,remove,auto-renew}
```

**`photo-add`** — Preview or upload one photo to an own ad (needs --confirm to send).

```text
usage: publi24 photo-add [-h] [--json] [--confirm] [--dry-run] ad_id file
```

**`photo-remove`** — Preview or delete one photo of an own ad (needs --confirm to send).

```text
usage: publi24 photo-remove [-h] [--json] [--confirm] [--dry-run] ad_id picture_id
```

**`photo-order`** — Preview or set the photo order of an own ad (needs --confirm to send).

```text
usage: publi24 photo-order [-h] [--json] [--confirm] [--dry-run] --order ORDER ad_id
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
