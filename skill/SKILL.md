---
name: publi24-cli
description: "Publi24.ro via the publi24 CLI: search listings, price snapshots, my ads, inbox, stats, credits."
---

# Publi24 CLI

Use the installed `publi24` command (`command -v publi24`; a mise pin of this
repo, never run from a checkout). Start with `publi24 doctor --json` to see paths,
configuration names, cached robots policy and cooldown. The public commands need no
account or credentials. Run `publi24 --help` for the command list and each
command's `--help` for flags.

```sh
publi24 search --city Brașov --rooms 2 --limit 10 --json   # a town finds its county; villages need --county
publi24 search --city Brașov --deal rent --sort newest --json
publi24 search --deal rent --county Brașov --max-price 700 --format csv
publi24 search --city Brașov --fields title,price --json   # keep only these keys of each row
publi24 snapshot --county Brașov --city Brașov --json
```

Use the URL from a result with `publi24 detail "$LISTING_URL" --json`. A run
stops after 20 requests (200 with `--all` and for `snapshot`, detail pages
included) and returns `next_cursor` with `truncated`: repeat with `--cursor`
to continue; `--dry-run` prints the estimate. Use `--details` only when the
detail fields are needed (a rooms or surface filter skips cards that omit the value
unless `--details` is given). Use `diff` with the snapshot's filters to compare
two runs. `history` takes a listing ID and reads local observations.

The tool sends public GETs only. Keep runs sequential and small. On exit
5 stop and inspect offline doctor for robots or cooldown. Use
`publi24 drift --json` to check the installed fixtures offline. Use
`drift --live` only when verifying one live data page is warranted.
Use `publi24 selftest` for an offline smoke test and `selftest --live` for
a paced public read smoke test. Search, snapshot and detail check the
listing schema on every use. Missing and malformed optional fields produce
warnings by default (`--soft-drift`). Required field failures name the command
and field. `--strict-drift` also fails on optional warnings.

`valid_from_local` is Publi24's **Valabil din** display.
`created_at_estimate` is an inference from the ad number. Local snapshots
record observed prices from the time the snapshots are taken.

## Your own account

`publi24 auth-import` first (a logged-in Chrome profile's cookie file is read, no
browser is started; later logins are re-read automatically), then `auth-status` offline. `my-ads` lists ads (`--list
inactive|waiting|rejected`); its `id` goes to `ad`, `stats --days N`, `edit-ad`
and the `photo-*` commands, its `public_id` to `inbox --ad` and `reply --ad`.
Account pages read as `profile`, `counters`, `notifications`, `saved-searches`, `followed-users`, `credits`, `transactions`, `loyalty`, `missions`, `billing-addresses`, `cards`, `phones`, `notification-settings`, `courier-ads` (`docs/COVERAGE.md` lists every site page and what has no command). `ad-action ID deactivate|activate|remove|auto-renew` changes an ad's status. Every write prints the exact request and sends only with `--confirm`: show the
preview to the user first. `edit-ad` takes `--price` and `--description` or
`--description-file`; with `--confirm` it reads the form back (`verified`; exit 6 when it cannot be confirmed).
A block (403, 429, challenge) that answers a confirmed write is exit 6: it may have been applied, read it back after the cooldown.
Exit 5 on an account command is a block: stop, open publi24.ro once in that
Chrome so its cookies refresh; the CLI re-reads them itself after the cooldown.
Exit 3 means the login ended or Chrome holds another account: log in again in
that Chrome (`auth-import` switches accounts on purpose). Not implemented: reading the messages inside one conversation.

## Traps

- Pipes: `set -o pipefail` first, or the exit code you see is the pipe's, not the CLI's. Never `| head -c N` on JSON (it cuts the envelope mid-object): use `--json | jq '...'` or the limit flag (`--limit N`).
- Exit codes: 0 ok or preview, 1 local failure, 2 usage (fix the arguments), 3 not logged in or session expired, 4 upstream failed or response drift, 5 blocked or cool-down (stop and report, never loop), 6 write sent but not confirmed (`write_happened: "unknown"`: run the check in `next_step`, never resend first). Read `ok`, `outcome`, `exit_code` and the `next_step` hint of the JSON envelope, not the message text.
- Search: `publi24 search --city Brașov --deal rent --kind apartments --max-price 500 --json`. olx, storia and imobiliare accept the same `--city`, `--deal`, `--kind apartments|houses|land`, `--limit` and `--max-price`; there add `--currency EUR`, because only publi24 defaults to it. For any other flag run that CLI's `search --help`.
- Own ads: `publi24 my-ads --json`, `publi24 ad AD_ID --json` (it holds the photo list; there is no `photo-list`). Read a write back with `publi24 detail URL --fresh --json` (`--fresh` skips the cache). Writes preview until `--confirm`.
