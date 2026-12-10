---
name: release
description: Prepare a TifEra release X.Y.Z - bump the version in all four places, roll the CHANGELOG Unreleased section, and verify. Use when the user asks to bump the version or cut/prepare a release.
disable-model-invocation: true
---

Arguments: target version `X.Y.Z` (ask if not given). Current version: `grep __version__ backend/tifera/__init__.py`.

1. Bump every occurrence of the old version:
   - `backend/tifera/__init__.py` → `__version__ = "X.Y.Z"`
   - `deploy/helm/tifera/Chart.yaml` → `version: X.Y.Z` and `appVersion: "X.Y.Z"`
   - `deploy/tifera.yaml` → `image: tifera:X.Y.Z`
   - `README.md` → version badge and every quickstart / air-gapped command
   Then `git grep -n "<old version>"` and make sure nothing relevant remains
   (CHANGELOG history and SECURITY.md's supported-minor table are expected exceptions — update SECURITY.md only on a minor bump).
2. `CHANGELOG.md`: move items under `## [Unreleased]` into a new `## [X.Y.Z] - YYYY-MM-DD`
   heading (today's date, exact format — release.yml extracts it with awk). The file often has
   no `## [Unreleased]` heading between releases; if so, write the new section directly above the previous release.
   Update the link references at the bottom: `[Unreleased]: …compare/vX.Y.Z...HEAD` and add
   `[X.Y.Z]: …compare/v<old>...vX.Y.Z`.
3. Run the `check` skill steps; `python .github/scripts/check_versions.py X.Y.Z` must pass
   (release.yml runs the same check and fails the release on mismatch, and also requires the
   `## [X.Y.Z] - ` CHANGELOG heading). Optionally bump kubectl in `backend/Dockerfile`
   (`KUBECTL_VERSION` + both `KUBECTL_SHA256_*` from dl.k8s.io `.../kubectl.sha256`).
4. Show the diff summary. Commit only if the user asks; never create or push the tag
   (`git tag vX.Y.Z && git push origin vX.Y.Z`) without explicit confirmation — pushing the tag publishes to GHCR.
