# Dependency Audit (Milestone 0)

## Python Runtime & Environment
- Python: `3.14.4` (`.venv/bin/python`)
- `requirements.txt` currently specifies:
  - `Flask==3.1.3`
  - `boto3==1.43.111`
  - `pytest==8.4.2`

## Installed Packages in `.venv`
- `boto3 1.43.111`, `botocore 1.43.111`, `s3transfer 0.19.2`, `jmespath 1.1.0`
- `Flask 3.1.3`, `Werkzeug 3.1.9`, `Jinja2 3.1.6`, `click 8.5.0`, `itsdangerous 2.2.0`, `blinker 1.9.0`
- `pytest 8.4.2`, `pluggy 1.6.0`, `iniconfig 2.3.1`, `packaging 26.3`, `Pygments 2.21.0`
- `urllib3 2.8.0`, `certifi 2026.7.22`, `idna 3.20`, `h11 0.16.0`, `wsproto 1.3.2`
- `selenium 4.51.0`, `trio 0.34.0`, `trio-websocket 0.12.2`

## Target Native Engine Dependencies
- Native gateway & persistence can be built with standard library (`http.server` / `asyncio` / `sqlite3` / `xml.etree.ElementTree` / `json` / `hmac` / `hashlib`) or `starlette`/`uvicorn`/`sqlalchemy`/`pydantic` if installed.
- Note: Using Python standard library + `sqlite3` (WAL mode) + `boto3`/`botocore` (already installed) allows immediate zero-external-network native engine execution and testing in offline/restricted environments, while keeping interfaces clean for ASGI/SQLAlchemy expansion.

