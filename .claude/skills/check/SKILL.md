---
name: check
description: Run TifEra's local pre-PR checks (pytest, ruff, frontend JS syntax, RBAC/version consistency), the same gates CI runs minus helm and the Docker image job. Use before committing or when asked to verify/test changes.
---

Run from the repo root, in this order, and report results faithfully (paste failures):

1. Ensure deps are importable: `python -c "import fastapi, kubernetes, yaml, pytest, httpx"`.
   If that fails, tell the user and suggest a venv (repo root `.venv` exists on this machine):
   `python -m venv .venv && .venv/Scripts/pip install --require-hashes -r backend/requirements.lock && .venv/Scripts/pip install pytest httpx ruff`
   (POSIX: `.venv/bin/pip`). Don't install into the global interpreter without asking.
2. Tests: `PYTHONPATH=backend python -m pytest backend/tests -q`
3. Lint: `python -m ruff check backend .github/scripts` (config in `ruff.toml`).
4. Frontend syntax:
   `fail=0; for f in backend/static/js/*.js; do node --input-type=module --check < "$f" || { echo "FAIL $f"; fail=1; }; done; echo fail=$fail`
5. Consistency: `PYTHONPATH=backend python .github/scripts/check_rbac.py deploy/tifera.yaml`
   and `python .github/scripts/check_versions.py` (CI also compares the rendered Helm chart).
6. If the diff adds a route/WebSocket, it must be listed with its role in
   `backend/tests/test_app.py::EXPECTED_ROLES` / `EXPECTED_WS` (the test fails otherwise).
7. Remind about a `CHANGELOG.md` entry under `## [Unreleased]` for user-visible changes.

`helm lint`/`helm template` and the Docker image job (outside-cluster refusal) can't run here unless `helm`/`docker` are available.
