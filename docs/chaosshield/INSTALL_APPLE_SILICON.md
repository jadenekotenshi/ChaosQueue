# Installing ChaosShield (Apple Silicon)

## A. Docker (what the project runs today)
```
cp .env.example .env     # set SECRET_KEY, ADMIN_PASSWORD, SHIELD_PLAYER_TOKEN, SHIELD_API_TOKEN
docker compose up -d --build
```
The image installs `ffmpeg` (arm64 native on an Apple Silicon Docker VM) and Python deps. Decoding is
**software** (no VideoToolbox inside the VM). Use `SHIELD_NICE=10`, `SHIELD_THREADS=2`.

## B. Native macOS (hardware decode option)
```
brew install ffmpeg python@3.12
python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
cp .env.example .env     # edit; set DATA_DIR=./data
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```
The app spawns the worker (`python -m app.chaosshield.worker`) itself. To try hardware decode set
`SHIELD_HWACCEL=videotoolbox`. **Accuracy first:** the default is software decode; if you enable
VideoToolbox, re-run the validation checklist, because decoder differences change pixels slightly.

## Dependency management
Pin versions in `requirements.txt` before production (`pip freeze`), re-run the full test suite after
upgrading ffmpeg or numpy: `.venv/bin/python -m pytest`. ffmpeg is invoked only with argument lists,
`-protocol_whitelist file`, a container whitelist, and low priority.

## Do not expose the analysis service
The worker has no network listener. The app is the only interface; keep the app port bound to
localhost (dev) or behind Caddy (prod).
