# Heart3

> **Languages:** [English](README.md) · [Русский](README.ru.md)

Local multi-platform dating assistant with screen and browser vision, configurable
scoring, a three-node chat agent, Thompson Sampling bandits, Google Calendar and a
Telegram bot. The full Russian documentation is in [README.ru.md](README.ru.md).

**Site:** https://ssrjkk.github.io/twinby-swipe-bot/  
**Source:** https://github.com/ssrjkk/twinby-swipe-bot

## Screenshot

![Heart3](docs/screenshots/landing.jpg)

## Быстрый старт

Полная инструкция: [README.ru.md](README.ru.md).

## Tests

`pytest` runs the full suite (140 tests), 53 of them are collected as a
standard-library set via `python -m unittest discover -s tests -p "test_stdlib_*.py"`,
and 37 of those run without a single third-party package
(`python scripts/check_stdlib_purity.py`). The remaining 16 sit in
`test_stdlib_e2e.py` and `test_stdlib_environments.py`, which import Pillow and the
FastAPI stack. CI checks all three numbers against the real suite
(`python scripts/check_docs_claims.py`) and fails below the pinned coverage threshold.

## Operating modes

- `ui_vision` — Android ADB or Android/iOS Appium; screenshots are analyzed by a VLM.
- `web_vision` — Playwright with a persistent browser profile.
- `api` — experimental declarative REST client generated from a real HAR profile.

The registry contains platform specifications, but live API compatibility is not
guaranteed. API mode requires a verified HAR capture for the target service.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[test]"

pytest -v
heart3 setup
heart3 doctor
heart3 run
```

On Windows, activate `.venv\Scripts\activate`. If Smart App Control blocks the
generated `heart3.exe`, run the CLI through the virtualenv Python module instead.

Browser mode needs `.[web-browser]` and `playwright install chromium`. The chat agent
needs `.[langgraph]`; Calendar integration needs `.[calendar]`.

## Control panel and security

The service exposes a landing page and `/dashboard` on port 8080. Binding outside
loopback requires `WEB_API_TOKEN`; the token is accepted only in the `X-API-Token`
header (never in a query string), the live feed uses a single-use 30-second ticket
from `GET /api/v1/ws-ticket`, and writes from a foreign `Origin` get `403`. CORS
origins must be explicit. API keys are masked to their last four characters. `.env` writes end up
owner-only: mode `0600` on POSIX, and on Windows, where `os.chmod` is decorative, the inherited
access entries are dropped with `icacls /inheritance:r` and full control is granted to the current
account alone. `heart3 doctor` prints `ENV_ACL=owner-only` (or `ENV_ACL=SHARED`) to show the verdict.

Telegram mode requires both `TG_BOT_TOKEN` and a positive `TG_ADMIN_ID`.

## Documentation

- [Russian README](README.ru.md)
- [Integration guide](AGENT_INTEGRATION_GUIDE.md)
- [Security policy](SECURITY.md)

## License

MIT — see [LICENSE](LICENSE).

**Made by [ssrjkk](https://github.com/ssrjkk).**
