# publi24-cli
Read public Publi24 real-estate listings and keep local price snapshots (SQLite) to diff; plus own-account ads, stats, inbox, edits and photos.
Skill: `skill/SKILL.md`

## Commands
| Task | Command |
|------|---------|
| Test | `uv sync --locked --python 3.12 && uv run --locked pytest` |
| Test one | `uv run --locked pytest tests/test_publi24.py -k <name>` |
| README command table | `uv run --locked python scripts/command-inventory.py` (`--check` is what CI runs) |
| Build | `uv build` |

## Runtime
- `uv`, Python >=3.11.5; dependency `beautifulsoup4`.

## Gotchas
- Tests run with sockets disabled (`--disable-socket`) on synthetic responses.
- `PUBLI24_MAX_AGE` and `PUBLI24_MIN_INTERVAL`: environment first, then `${XDG_CONFIG_HOME:-~/.config}/publi24/config`. Cache, state and history use the other XDG dirs under `publi24/`.
- Public reads are anonymous GETs, robots.txt obeyed for every route; exit 5 means blocked, stop and honor the cooldown.
- `publi24/account.py` is the only authenticated code: the session is Chrome's publi24.ro cookies copied once by `auth-import` (yt-dlp reads the profile file; `${XDG_DATA_HOME}/publi24/cookies.txt`, 0600) plus that Chrome's UA, over plain urllib with the same clock and cooldown. Cloudflare's clearance cookie travels with it; a challenge ends in exit 5, the fix is to open publi24.ro in that Chrome and re-import. `publi24/editform.py` replays the edit page's `$('#id').val()` script to rebuild the browser's form submission. Writes preview unless `--confirm`; never send one to test.
- `--live` (doctor, drift, selftest) and `scripts/differential.py` hit the real site: manual only.
