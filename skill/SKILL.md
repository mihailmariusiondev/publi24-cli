---
name: publi24-cli
description: Search public Romanian real-estate listings on Publi24, read listing details, export datasets and compare local price snapshots.
---

# Publi24 CLI

Check `command -v publi24`. If missing, install the CLI from its checkout
with `python3 -m pip install .` or `uv tool install .`. Start with `publi24 doctor --json` to see paths,
configuration names, cached robots policy and cooldown. The tool needs no
account or credentials. Run `publi24 --help` for the command list and each
command's `--help` for flags.

```sh
publi24 search --city Brașov --rooms 2 --limit 10 --json   # a town finds its county; villages need --county
publi24 search --city Brașov --deal rent --sort newest --json
publi24 search --deal rent --county Brașov --max-price 700 --format csv
publi24 snapshot --county Brașov --city Brașov --json
```

Use the URL from a result with `publi24 detail "$LISTING_URL" --json`. Use
`--all` when an exhaustive search is needed and `--details` to fetch a
detail page per result. Use `diff` with the snapshot's filters to compare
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
