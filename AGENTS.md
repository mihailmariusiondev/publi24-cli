# publi24-cli
Read public Publi24 real-estate listings and keep local price snapshots (SQLite) to diff.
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
- Anonymous GETs only, robots.txt obeyed; exit 5 means blocked, stop and honor the cooldown.
- `--live` (doctor, drift, selftest) and `scripts/differential.py` hit the real site: manual only.
