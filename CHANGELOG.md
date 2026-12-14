# Changelog

## Unreleased

- Own-account commands: `auth-import`, `auth-status`, `my-ads`, `ad`, `stats`, `inbox`, `reply`, `edit-ad`, `photo-add`, `photo-remove`, `photo-order`. The session is the owner's Chrome cookies copied once from the profile files (new dependency `yt-dlp`); no browser is started. Writes preview unless `--confirm`.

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
