# TifEra backend image.
# In-cluster-only: running this image outside Kubernetes (e.g. `docker run`)
# exits non-zero within 5 s with an actionable error.

# Base images are pinned by digest (multi-arch index); Dependabot bumps them.
#
# kubectl for the in-cluster console (Rancher-style), pinned and verified
# against checksums committed here (from dl.k8s.io/.../kubectl.sha256). To
# build another version pass KUBECTL_VERSION *and* both KUBECTL_SHA256_*
# build-args; a version without matching checksums fails the build.
FROM curlimages/curl:8.11.0@sha256:83a505ba2ba62f208ed6e410c268b7b9aa48f0f7b403c8108b9773b44199dbba AS kubectl
ARG TARGETARCH
ARG KUBECTL_VERSION=v1.37.4
ARG KUBECTL_SHA256_AMD64=dbb78632a3ce9f64c5dbe98bf4200d3063ef67f806745cdf95caf0e1497f4ca8
ARG KUBECTL_SHA256_ARM64=266da77a984d697e61062c7e37ddfee81b95804913ea7e564a9188a04784d871
RUN set -eux; \
    arch="${TARGETARCH:-amd64}"; \
    case "$arch" in \
      amd64) want="$KUBECTL_SHA256_AMD64" ;; \
      arm64) want="$KUBECTL_SHA256_ARM64" ;; \
      *) echo "unsupported architecture: $arch" >&2; exit 1 ;; \
    esac; \
    curl -fsSLo /tmp/kubectl "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${arch}/kubectl"; \
    echo "${want}  /tmp/kubectl" | sha256sum -c -; \
    chmod +x /tmp/kubectl

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

LABEL org.opencontainers.image.title="TifEra" \
      org.opencontainers.image.description="In-cluster-only Kubernetes operations console" \
      org.opencontainers.image.vendor="Stratza Labs" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.source="https://github.com/stratza/tiferea"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp

WORKDIR /app

# requirements.lock: every transitive dependency pinned with hashes, compiled
# from requirements.txt (see CONTRIBUTING.md "Dependencies").
COPY requirements.lock ./
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

COPY --from=kubectl /tmp/kubectl /usr/local/bin/kubectl

COPY tifera ./tifera
COPY static ./static

# Named, non-root account for UID/GID 65532 (matches the pod securityContext's
# runAsUser/runAsGroup). A bare numeric UID has no /etc/passwd entry, which
# makes some tools misbehave ("I have no name!", failed getpwuid lookups) -
# notably inside the in-cluster kubectl console's interactive bash shell.
# Home is /tmp: the image root is read-only at runtime.
RUN groupadd -g 65532 tifera \
    && useradd -u 65532 -g 65532 -d /tmp -s /usr/sbin/nologin -c "TifEra" tifera

USER tifera:tifera
EXPOSE 8080

ENTRYPOINT ["python", "-m", "tifera"]
