# Changelog

## Unreleased

- A full count is waited for up to 150 s with no lock held; past that the command ends with `busy` (exit 5, `error.reason` «busy»), nothing sent. It waited without limit, holding the lock.
- Every request is added to the shared count of the site (`cli_session.pacing.Count`), with cli-session 0.2.0.
- An unreadable list of the account's ad ids is an error: it was read as empty, and then any account's Chrome login would pass a renewal.
- A cooldown started by a challenge or a 403 names its request (`challenge at GET /path`), also in the later commands it stops.
- A 403 or 429 whose page is cut half-way also stops an anonymous read and starts the cool-down (it was a retryable connection failure).
- `detail` reads "1.234" views as 1234 (it gave 1.234).
- `search`, `snapshot` and `diff` take the sibling tools' names too: `--property`, `--estate`, `--category` and the singular values for `--kind`, `--transaction` for `--deal`; `search` takes `--amount`, `--count`, `--max` and `--all-pages`. They were usage errors.
- Listing rows have no `site_price_history` any more: the site never gave one, so it was always null and always a warning. Snapshots saved before keep theirs.
- A write with `--dry-run` only prints the preview, even with `--confirm`.
- A write without `--confirm` has `outcome: "preview"`, as in the sibling tools; it said `ok`, like one that was sent.
- `doctor` calls the robots policy `stale` only when the next read fetches it again (after a day, not after `PUBLI24_MAX_AGE`).
- `my-ads` with a message count that is not a plain number gives null and a warning, like the other counts; the whole list failed.
- A paged account list that arrives as a bare JSON list is `drift` (exit 4), not an unexpected error with a traceback.
- `counters` answered with a page instead of numbers is `drift` (exit 4) and names the counter, not a local configuration failure.
- A block that says `Retry-After: 0` (or a date already past) still starts a cool-down of one minute at least (it was one second).
- A 403 or 429 whose page was cut half-way starts the cool-down like a whole one: it was a retryable network error, and the next request went out at once.
- Areas and prices are read as printed: `detail` gives 1200 for "1.200 m²" (it gave 1.2) and `my-ads` 99.5 for "99,50 RON" and 1250 for "1.250,00 EUR" (9950 and 125000). "0,125" is 0.125, not 125.
- An account list whose rows key is missing is `drift`, not an empty list. robots.txt is read once a day. `--price-min`, `--price-max`, `--surface-min` and `--surface-max` work as in the sibling tools.
- A confirmed write the site answers with 403, 429 or a challenge exits 6 (`write_happened: "unknown"`, `outcome: "unconfirmed"`, cooldown started), no longer 5 with `write_happened: false`: the change may have been applied. A cooldown or a 5xx backoff that was already running sent nothing and says so (exit 5 or 4, `write_happened: false`). `next_step` names the read to run after the cooldown, also for `reply` and the photo commands.
- Once a confirmed write left, whatever stops the command is exit 6: a full disk, a bug, Ctrl+C, SIGTERM. The last two print the JSON envelope too (exit 1 when nothing was written). `auto-renew` is done only when the site answers `success`.
- Every `rows` list has `truncated` and `next_cursor`; `my-ads` and `inbox` say `truncated` when the site shows a next page, which they do not read.
- A public page cut half-way is a connection failure (exit 4, retryable), no longer a traceback.
- `cli-session` pin moved: a usage error suggests a word only when it is one slip away; an expired Chrome login counts as no login.

- Fix the description read from the edit form: the CRLF after `<textarea>` was taken as text, so no description edit was ever `verified` and a price-only edit sent an extra empty first line. A read-back that no longer parses is unconfirmed (exit 6). For every write, only a 4xx other than 408 or a refusal the site's script knows is `rejected`; a page, an empty answer or a redirect to `reply` and the photo commands is unconfirmed.

- Fix `edit-ad` and `ad-action`: a read-back that failed after the site took the change said `write_happened: false, retryable: true`, and a change the read-back did not show was `ok`. Both exit 6 now with `write_happened: "unknown"` and the read that settles it, as does any write with a lost answer (it was exit 4 and `true`). `ad-action activate`, which the site sends as a GET, is never repeated with newer cookies.

- The anonymous public reads, which do not go through `cli-session`, also refuse to send outside a mise install (the saved-session reads already did).

- `--fields a,b` keeps only those keys of each row on `search`, `snapshot`, `history`, `my-ads`, `inbox`, the paged account lists and the single-read account commands. A snapshot is saved with whole rows. An unknown field is a usage error that lists the real ones.

- Rule 16 request budget: `search` and `snapshot` stop after 20 network requests per run (200 with `--all`, and for `snapshot`), detail pages included, and return `next_cursor` with `truncated`. Room and surface filters no longer fetch detail pages on their own: a card without the value is skipped and counted in `unverified` unless `--details` is given, which reads inside the budget. A snapshot cut by the budget is not saved (`snapshot_id` null, a warning). New `--dry-run` on both prints `estimated_requests` and `max_requests` without a request.

- A mistyped command or flag is a usage envelope (exit 2) that names the bad word and puts the corrected full command in `next_step` (`Did you mean \`publi24 doctor --live\`?`), else the `--help` to run. `cli-session` pin bumped for its `hint()`.

- Account pages as commands (`docs/COVERAGE.md` maps every site feature): `profile`, `phones`, `notification-settings`, `credits`, `loyalty`, `missions`, `billing-addresses`, `cards`, `courier-ads`, `counters`, and the paged lists `notifications`, `saved-searches`, `followed-users`, `transactions` (`--page`, `--limit`, `next_cursor`). New write `ad-action ID deactivate|activate|remove|auto-renew` (previews unless `--confirm`, then reads the lists back).
- A `--confirm` write (`edit-ad`, `reply`, `photo-add`, `photo-remove`, `photo-order`) clears the cached public pages, so a `detail` after it reads the live page instead of an answer cached before the write. The robots policy stays cached.

- Public reads (`search`, `detail`, `snapshot`, `raw`, robots.txt) use the saved session when there is one: the site now needs a session for them.
- Own-account requests use `cli-session`: Chrome's cookies and headers, and the public reads' cooldown file. A logged-out read refreshes the session from Chrome once and repeats once (never a write); the swap is refused when Chrome's own-ads page lists none of the ads this CLI saw. The saved session is now `cookies.json`: run `publi24 auth-import` again.

- Own-account commands: `auth-import`, `auth-status`, `my-ads`, `ad`, `stats`, `inbox`, `reply`, `edit-ad`, `photo-add`, `photo-remove`, `photo-order`. The session is the user's Chrome cookies read from the profile files (dependency `cli-session`); no browser is started. Writes preview unless `--confirm`.

- A state file with an unexpected JSON shape ends in an error envelope instead of a traceback.

- Parse comma-grouped amounts from public prices.
- Require Python 3.11.5 or newer and a patched Soup Sieve.
- Generate the command reference from CLI help and check it in CI.

- Return available listing data and optional-field warnings by default. Use
  `--strict-drift` to fail on optional warnings. Required-field failures,
  including those in selftest, identify the command and field.
- Check the packaged schema against separate recorded public responses.

- Audited command coverage. All existing commands serve user tasks or provide a read-only escape hatch.

- Check search and snapshot price bounds against the current displayed price in the selected currency.
- Use the decoded public heading for detail titles.
- Validate listing shapes on each read and add offline and live `selftest`.
- `--city` alone works for Romania's 319 towns: the county comes from a bundled table (`towns.json`, from Wikidata); villages and shared names still need `--county`.
- `search --sort newest|price-asc|price-desc` sends the site's own `orderby`/`ordered`.

## 0.2.0 (2026-11-29)

- Release files: MIT `LICENSE`, `SECURITY.md`, this changelog, and licence in `pyproject.toml`.

## 0.1.0

- Read-only client with the JSON envelope (schema 2), documented exit codes, offline `doctor`, cool-down on 403/429/challenges and an offline test suite. Earlier history is in git.
