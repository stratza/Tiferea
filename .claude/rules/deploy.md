---
paths:
  - "deploy/**"
  - "backend/Dockerfile"
  - "backend/tifera/incluster.py"
  - ".github/workflows/**"
---

# Deploy / RBAC / release rules

- **Two deployment paths must stay equivalent:** `deploy/tifera.yaml` (plain manifest) and
  `deploy/helm/tifera` (chart). Any change to resources, env, securityContext, probes or RBAC goes in both.
- **RBAC changes come in threes:** ClusterRole in `deploy/tifera.yaml`, `templates/rbac.yaml`
  (respect `rbac.allowPodDelete` / `allowApply` / `allowWorkloadActions` / `allowNodeActions`),
  and `incluster.py::REQUIRED_ACCESS`
  (test verbs the code actually uses: WS exec = `get pods/exec`, SPDY = `create`).
  The namespaced Role `tifera-auth` grants `create secrets` + `get/update` on the auth Secret only
  (name = `TIFERA_AUTH_SECRET`, Helm `config.authSecretName`, default `tifera-auth` - never derive it
  from the release name: a changed name on upgrade = ABSENT state = setup reopened).
  No `pods/attach`/`pods/portforward`. `rbac.allowSecrets` toggles cluster-wide Secret get/list
  (pairs with `TIFERA_LIST_SECRETS`). `.github/scripts/check_rbac.py` enforces agreement in CI.
- Pod hardening is part of the product: non-root UID/GID 65532, read-only rootfs, all caps dropped,
  writable only `/data` (PVC) and `/tmp`. Don't loosen it.
- Service stays `ClusterIP` by default; TifEra terminates no TLS.
- Default resources: requests 100m/192Mi, limits 1/512Mi (memory scales with cluster size).
- Image: `python:3.12-slim` + kubectl from a curl stage, both base images pinned by digest; kubectl
  pinned (`KUBECTL_VERSION`) and verified against `KUBECTL_SHA256_{AMD64,ARM64}` in the Dockerfile.
  Python deps install from `backend/requirements.lock` (`--require-hashes`, uv-compiled). Entry `python -m tifera`.
  CI asserts `docker run` of the image exits non-zero with "must run inside a Kubernetes cluster".
- Release is tag-driven (`release.yml`): needs version synced in `__init__.py`, Chart.yaml
  (`version`+`appVersion`), `deploy/tifera.yaml` image tag `tifera:X.Y.Z` (release sed rewrites `image: tifera:.*`),
  README; and a `## [X.Y.Z] - date` CHANGELOG section (extracted verbatim as release notes).
  `.github/scripts/check_versions.py [X.Y.Z]` checks all of these (CI + release).
- New env vars go in `config.py`, README's config table, Helm `values.yaml` + `templates/deployment.yaml`
  (and, if worth surfacing, a commented hint in `deploy/tifera.yaml`).
- **Optional features ship off and gated in both paths:** node shell (`nodeShell.enabled` renders
  its pod create/delete Role in the release namespace; the plain manifest only documents it in
  comments), SSO (`sso.enabled`, fails the render without issuer/clientId), audit webhook. Their
  secrets (OIDC client secret, webhook URL) go in the chart's `<fullname>-config` Secret or an
  `existingSecret`, never in plain env values.
