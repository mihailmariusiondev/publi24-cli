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
- `uv`, Python >=3.11.5; dependencies `beautifulsoup4`, `cli-session` (curl_cffi and yt-dlp come with it).

## Gotchas
- Tests run with sockets disabled (`--disable-socket`) on synthetic responses.
- `PUBLI24_MAX_AGE` and `PUBLI24_MIN_INTERVAL`: environment first, then `${XDG_CONFIG_HOME:-~/.config}/publi24/config`. Cache, state and history use the other XDG dirs under `publi24/`.
- Public reads are GETs, robots.txt obeyed for every route, anonymous until `auth-import` saves a session; then they go through `account.send_saved` (Cloudflare challenges anonymous ones); exit 5 means blocked, stop and honor the cooldown.
- `publi24/account.py` is the only authenticated code, on `cli-session` (pinned commit in `pyproject.toml`): the session is Chrome's publi24.ro cookies (`auth-import`; `${XDG_DATA_HOME}/publi24/cookies.json`, 0600) sent with that Chrome's TLS fingerprint, UA and Client Hints, through the public reads' lock, `clock.json` and cooldown. A GET answered logged-out or with a challenge re-reads the profile's cookies once and repeats once, only if Chrome's own-ads page shares an ad id with `ads.json` (the ids `my-ads` saw; no cookie carries an account id); a write is never repeated; the same cookies in Chrome mean the cooldown, exit 5. `auth-import` is also the deliberate account switch. `publi24/editform.py` replays the edit page's `$('#id').val()` script to rebuild the browser's form submission. Writes preview unless `--confirm`; never send one to test.
- `--live` (doctor, drift, selftest) and `scripts/differential.py` hit the real site: manual only.
