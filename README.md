# `youtube-studio-mcp`

Lightweight local **Model Context Protocol (MCP)** server (`stdio`, **100% Python 3.13 standard library**, zero third-party runtime dependencies) for managing YouTube channels safely with a hard approval gate on write operations.

## Highlights

- **Zero external dependencies:** built solely on Python stdlib (`urllib`, `json`, `http.server`, `unittest`).
- **32 MCP tools:** 20 read-only / analytics / health tools + 12 write operations guarded behind an explicit confirmation gate (`potwierdzenie`), keeping destructive actions out of scope (zero delete tools).
- **Local macOS Keychain storage:** OAuth tokens are stored in Keychain (`auth_store.py`), never in plaintext files inside the repo.
- **Built-in quota guard (`quota.py`):** tracks daily YouTube Data API v3 unit usage before executing calls.
- **Multi-channel isolation:** supports separate channel profiles configured via environment variables (`YT_EMAIL_OSOBISTY`, `YT_EMAIL_MODELARNIA`) or `--konto` CLI flags.
- **Hardened GitHub Actions CI:** minimal `permissions: contents: read`, `persist-credentials: false`, explicit `timeout-minutes`, SHA-pinned actions.

## Configuration

1. Create your own Desktop OAuth client in Google Cloud Console with `YouTube Data API v3` and `YouTube Analytics API v2` enabled.
2. Save the client JSON outside the repo (default: `~/.config/mcp-youtube-studio/client.json`).
3. Authorize a channel profile:
   ```bash
   python3 autoryzuj.py --kanal osobisty --konto you@example.com
   ```
   Or run `./setup.sh`.

## Running Tests & Security Lint

```bash
python3 -m unittest discover -s testy -v
ruff check --select S,B .
```

## Disclaimer

This is a sanitized public showcase snapshot of a personal single-owner local MCP utility. Channel addresses and local environment metadata have been parameterized.

## License

MIT License - Copyright (c) 2026 Mateusz Piernikarczyk (`@Piernikon`). See [LICENSE](LICENSE).
