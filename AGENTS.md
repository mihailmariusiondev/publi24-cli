# Publi24 CLI

- Read-only client for public Romanian real-estate listings. Keep website requests to allowed public GETs.
- `publi24/` contains the CLI, HTTP client, parsers, local SQLite history and bundled fixtures. `tests/` uses synthetic responses. `scripts/` holds release and verification tooling.
- Build with `uv build`. Set up with `uv sync --locked` and run the offline suite with `uv run --locked pytest`.
- Regenerate the README help with `uv run --locked python scripts/command-inventory.py` when CLI help changes.
- Never commit personal data. Put user configuration in `$XDG_CONFIG_HOME/publi24/config` (defaults to `~/.config/publi24/config`) or in environment variables.
