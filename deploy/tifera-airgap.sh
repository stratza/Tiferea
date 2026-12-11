#!/usr/bin/env bash
# TifEra air-gapped install: collect everything on a machine with internet
# access, carry one archive across the gap, install from it with no network.
#
#   connected:  ./tifera-airgap.sh bundle [--platform linux/arm64]
#               -> tifera-airgap-<version>-linux-<arch>.tar.gz (+ .sha256)
#   air gap:    tar xzf tifera-airgap-<version>-linux-<arch>.tar.gz
#               cd tifera-airgap-<version>-linux-<arch>
#               ./tifera-airgap.sh up --registry registry.internal:5000
#
# A bundle holds the TifEra image, the helper image used by debug containers
# and the node shell, the manifest, the Helm chart, this script and
# SHA256SUMS. At runtime TifEra pulls nothing else: kubectl, xterm.js and the
# fonts are baked into its image.
#
# Needs bash 3.2+ (macOS works). Run "./tifera-airgap.sh help" for every option.
set -euo pipefail

DEFAULT_VERSION="0.5.0"
DEFAULT_REPO="stratza/tiferea"
# Default of TIFERA_DEBUG_IMAGE and TIFERA_NODE_SHELL_IMAGE.
DEFAULT_HELPER="busybox:1.36"

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SCRIPT_PATH="$SCRIPT_DIR/$(basename "${BASH_SOURCE[0]}")"
BUNDLE_DIR=""
TMP_ROOT=""

if [[ -t 2 ]]; then BOLD=$'\033[1m'; YEL=$'\033[33m'; RED=$'\033[31m'; OFF=$'\033[0m'
else BOLD=""; YEL=""; RED=""; OFF=""; fi

log()  { printf '%s==>%s %s\n' "$BOLD" "$OFF" "$*" >&2; }
warn() { printf '%swarning:%s %s\n' "$YEL" "$OFF" "$*" >&2; }
die()  { printf '%serror:%s %s\n' "$RED" "$OFF" "$*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || die "$1 is required${2:+ $2}"; }
need_arg() { [[ $# -ge 2 && -n $2 ]] || die "$1 needs a value"; }

cleanup() { if [[ -n $TMP_ROOT ]]; then rm -rf "$TMP_ROOT"; fi; }
trap cleanup EXIT
tmp_dir() {
  if [[ -z $TMP_ROOT ]]; then TMP_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/tifera-airgap.XXXXXX"); fi
  printf '%s\n' "$TMP_ROOT"
}

usage() {
  cat <<EOF
TifEra air-gapped installer (TifEra $DEFAULT_VERSION)

Usage: tifera-airgap.sh <command> [options]

On a machine with internet access:
  bundle    pull (or build) the images and collect them with the manifest,
            the Helm chart and checksums into
            tifera-airgap-<version>-linux-<arch>.tar.gz

Inside the air gap, from the extracted bundle:
  verify    check every file against SHA256SUMS
  load      push the images to a registry, or import them into the nodes
  install   apply the manifest (default) or install the Helm chart
  up        verify + load + install in one go
  render    print the manifest that install would apply

  version   print the TifEra version this script defaults to
  help      show this help

bundle options:
  --version X.Y.Z      TifEra version (default $DEFAULT_VERSION)
  --platform LIST      linux/amd64, linux/arm64 or both, comma-separated;
                       one bundle per platform (default linux/amd64)
  --image REF          TifEra image (default ghcr.io/<owner>/tifera:<version>)
  --build              build the image from this repository checkout instead
  --no-pull            take --image from the local image store as it is
  --helper REF         image for debug containers and the node shell
                       (default $DEFAULT_HELPER)
  --no-helper          leave it out (no debug containers or node shell offline)
  --source auto|local|release
                       manifest and chart from this checkout (local), from the
                       GitHub release (release), or local when the checkout is
                       at --version (auto, the default)
  --repo OWNER/NAME    GitHub repository for downloads (default $DEFAULT_REPO)
  --tool auto|docker|podman|skopeo
  --out DIR            where to write the bundle (default: current directory)
  --keep               keep the bundle directory next to the archive

load options (one of --registry or --import):
  --registry HOST[:PORT][/PATH]
                       push as <registry>/tifera:<version> and <registry>/busybox:1.36
  --insecure           registry without TLS (podman and skopeo; docker reads
                       insecure-registries from its daemon config)
  --tool auto|docker|podman|skopeo
  --import TARGET      import into a container runtime instead:
                         k3s, containerd       this node only: repeat on every node
                         kind[=CLUSTER], k3d[=CLUSTER], minikube[=PROFILE], docker

install options:
  --registry HOST...   use the images from this registry (as pushed by load)
  --helm               install the bundled Helm chart instead of the manifest
  --namespace NS       Helm only; the manifest always uses namespace tifera
  --release NAME       Helm release name (default tifera)
  -f, --values FILE    extra Helm values file (repeatable)
  --set KEY=VALUE      extra Helm value (repeatable)
  --context NAME       kubeconfig context for kubectl and helm
  --no-wait            don't wait for the rollout
  --dry-run            print what would be applied and change nothing

render options: --registry HOST..., or --manifest FILE --image REF [--helper REF]
verify, load, install, up, render: --bundle DIR (default: this script's directory)

Examples:
  ./tifera-airgap.sh bundle --platform linux/amd64,linux/arm64
  ./tifera-airgap.sh up --registry registry.internal:5000
  ./tifera-airgap.sh up --import k3s                  # single-node k3s
  ./tifera-airgap.sh up --registry harbor.corp/ops --helm -f my-values.yaml
EOF
}

# --- helpers ---------------------------------------------------------------

sha256_file() { if command -v sha256sum >/dev/null 2>&1; then sha256sum "$@"; else shasum -a 256 "$@"; fi; }
sha256_check() { if command -v sha256sum >/dev/null 2>&1; then sha256sum -c "$1"; else shasum -a 256 -c "$1"; fi; }

fetch() { # url dest
  if command -v curl >/dev/null 2>&1; then curl -fsSL --retry 3 -o "$2" "$1" || die "download failed: $1"
  elif command -v wget >/dev/null 2>&1; then wget -q -O "$2" "$1" || die "download failed: $1"
  else die "curl or wget is required to download $1"; fi
}

as_root() {
  if [[ $(id -u) == 0 ]]; then "$@"; else need sudo "to run $1 as root"; sudo "$@"; fi
}

host_arch() {
  case $(uname -m) in x86_64|amd64) echo amd64 ;; aarch64|arm64) echo arm64 ;; *) uname -m ;; esac
}

# Tags only: a digest would not survive the re-tagging into a registry.
valid_ref() {
  [[ $1 =~ ^[A-Za-z0-9][A-Za-z0-9._/:-]*$ ]] || die "not an image reference (name:tag, no digest): $1"
}

norm_registry() {
  local r=${1%/}
  r=${r#https://}; r=${r#http://}
  [[ $r =~ ^[A-Za-z0-9][A-Za-z0-9.-]*(:[0-9]+)?(/[a-z0-9._-]+)*$ ]] ||
    die "not a registry: $1 (expected HOST[:PORT][/PATH])"
  printf '%s\n' "$r"
}

# registry + "ghcr.io/stratza/tifera:0.5.0" -> registry/tifera:0.5.0
retarget() { printf '%s/%s\n' "$1" "${2##*/}"; }

ref_repo() { local last=${1##*/}; if [[ $last == *:* ]]; then printf '%s\n' "${1%:*}"; else printf '%s\n' "$1"; fi; }
ref_tag()  { local last=${1##*/}; if [[ $last == *:* ]]; then printf '%s\n' "${last##*:}"; else echo latest; fi; }

# Fully qualified name, for skopeo (no short-name resolution).
qualify() {
  local first=${1%%/*}
  if [[ $1 != */* ]]; then printf 'docker.io/library/%s\n' "$1"
  elif [[ $first != *.* && $first != *:* && $first != localhost ]]; then printf 'docker.io/%s\n' "$1"
  else printf '%s\n' "$1"; fi
}

pick_tool() { # requested, allowed...
  local want=$1 t; shift
  if [[ $want != auto ]]; then
    for t in "$@"; do
      if [[ $t == "$want" ]]; then need "$t"; printf '%s\n' "$t"; return 0; fi
    done
    die "--tool must be one of: auto $*"
  fi
  for t in "$@"; do
    if command -v "$t" >/dev/null 2>&1; then printf '%s\n' "$t"; return 0; fi
  done
  die "one of these is required: $*"
}

load_bundle() {
  [[ -n $BUNDLE_DIR ]] || BUNDLE_DIR=$SCRIPT_DIR
  BUNDLE_DIR=$(cd "$BUNDLE_DIR" 2>/dev/null && pwd) || die "no such directory: $BUNDLE_DIR"
  [[ -f $BUNDLE_DIR/bundle.env ]] ||
    die "no bundle.env in $BUNDLE_DIR: run this from an extracted bundle, or pass --bundle DIR"
  B_VERSION=""; B_PLATFORM=""; B_TIFERA=""; B_HELPER=""; B_MANIFEST=""; B_CHART=""
  local k v
  # Parsed, not sourced: the file is data.
  while IFS='=' read -r k v || [[ -n $k ]]; do
    case $k in
      BUNDLE_VERSION) B_VERSION=$v ;;
      BUNDLE_PLATFORM) B_PLATFORM=$v ;;
      TIFERA_IMAGE) B_TIFERA=$v ;;
      HELPER_IMAGE) B_HELPER=$v ;;
      MANIFEST) B_MANIFEST=$v ;;
      CHART) B_CHART=$v ;;
    esac
  done < "$BUNDLE_DIR/bundle.env"
  [[ -n $B_VERSION && -n $B_PLATFORM && -n $B_TIFERA && -n $B_MANIFEST ]] ||
    die "$BUNDLE_DIR/bundle.env is incomplete"
  valid_ref "$B_TIFERA"
  if [[ -n $B_HELPER ]]; then valid_ref "$B_HELPER"; fi
}

# Rewrite the TifEra image line, and point the debug/node-shell image at the
# helper when it is not the default. Fails unless both anchors are found once.
render_manifest() { # file image helper
  local file=$1 image=$2 helper=$3 n
  local img_re='^[[:space:]]*image:[[:space:]]*[^[:space:]]*tifera:[^[:space:]]+[[:space:]]*$'
  n=$(grep -cE "$img_re" "$file" || true)
  [[ $n == 1 ]] || die "expected one TifEra image line in $file, found $n"
  awk -v img="$image" -v helper="$helper" -v defhelper="$DEFAULT_HELPER" -v re="$img_re" '
    $0 ~ re { sub(/image:.*/, "image: " img); print; next }
    /^[[:space:]]*- name: TIFERA_NODE_NAME[[:space:]]*$/ { ind = substr($0, 1, index($0, "-") - 1); pending = 1 }
    { print }
    pending && /fieldPath:[[:space:]]*spec\.nodeName/ {
      pending = 0; anchored++
      if (helper != "" && helper != defhelper) {
        printf "%s- name: TIFERA_DEBUG_IMAGE\n%s  value: \"%s\"\n", ind, ind, helper
        printf "%s- name: TIFERA_NODE_SHELL_IMAGE\n%s  value: \"%s\"\n", ind, ind, helper
      }
    }
    END { if (anchored != 1) exit 3 }
  ' "$file" || die "could not find the TIFERA_NODE_NAME env entry in $file"
}

# --- bundle ------------------------------------------------------------------

save_image() { # tool ref platform file pull(0|1)
  local tool=$1 ref=$2 plat=$3 file=$4 pull=$5 got help q
  case $tool in
    docker|podman)
      if [[ $pull == 1 ]]; then "$tool" pull --platform "$plat" "$ref" >&2; fi
      got=$("$tool" image inspect --format '{{.Os}}/{{.Architecture}}' "$ref" 2>/dev/null) ||
        die "$ref is not in the local $tool image store"
      [[ $got == "$plat" ]] || die "$ref is $got in the local image store, not $plat"
      if [[ $tool == podman ]]; then
        podman save --format docker-archive -o "$file" "$ref"
      else
        # Newer docker can save one platform of a multi-platform image.
        help=$(docker save --help 2>&1 || true)
        if [[ $help == *--platform* ]]; then docker save --platform "$plat" -o "$file" "$ref"
        else docker save -o "$file" "$ref"; fi
      fi
      ;;
    skopeo)
      q=$(qualify "$ref")
      skopeo copy --override-os linux --override-arch "${plat#linux/}" \
        "docker://$q" "docker-archive:$file:$q" >&2
      ;;
  esac
}

write_readme() { # version platform image helper
  cat <<EOF
TifEra $1 air-gapped bundle ($2)

  images/tifera.tar       $3
EOF
  if [[ -n $4 ]]; then
    printf '  images/helper.tar       %s (debug containers, node shell)\n' "$4"
  fi
  cat <<EOF
  manifests/tifera.yaml   plain manifest
  chart/tifera-$1.tgz     Helm chart
  tifera-airgap.sh        installer
  SHA256SUMS              checksums of all of the above

Install from this directory. You need kubectl (or helm with --helm), plus
docker, podman or skopeo to push to a registry:

  ./tifera-airgap.sh up --registry registry.internal:5000

Single-node k3s without a registry (it asks for sudo to import):

  ./tifera-airgap.sh up --import k3s

Step by step: verify, load, install. Every option: ./tifera-airgap.sh help
Then: kubectl -n tifera port-forward svc/tifera 8080:80, open
http://localhost:8080 and create the admin account right away.
EOF
}

cmd_bundle() {
  local version=$DEFAULT_VERSION platforms=linux/amd64 image="" helper=$DEFAULT_HELPER
  local build=0 pull=1 source=auto repo=$DEFAULT_REPO tool=auto out=. keep=0
  while (($#)); do
    case $1 in
      --version)   need_arg "$@"; version=$2; shift 2 ;;
      --platform)  need_arg "$@"; platforms=$2; shift 2 ;;
      --image)     need_arg "$@"; image=$2; shift 2 ;;
      --build)     build=1; shift ;;
      --no-pull)   pull=0; shift ;;
      --helper)    need_arg "$@"; helper=$2; shift 2 ;;
      --no-helper) helper=""; shift ;;
      --source)    need_arg "$@"; source=$2; shift 2 ;;
      --repo)      need_arg "$@"; repo=$2; shift 2 ;;
      --tool)      need_arg "$@"; tool=$2; shift 2 ;;
      --out)       need_arg "$@"; out=$2; shift 2 ;;
      --keep)      keep=1; shift ;;
      -h|--help)   usage; exit 0 ;;
      *) die "bundle: unknown option $1 (see: $0 help)" ;;
    esac
  done
  [[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.]+)?$ ]] || die "--version must look like X.Y.Z"
  [[ $repo =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || die "--repo must be OWNER/NAME"
  case $source in auto|local|release) ;; *) die "--source must be auto, local or release" ;; esac
  tool=$(pick_tool "$tool" docker podman skopeo)
  if [[ $build == 1 && $tool == skopeo ]]; then die "--build needs docker or podman"; fi
  if [[ $pull == 0 && $tool == skopeo ]]; then die "--no-pull needs docker or podman (skopeo has no image store)"; fi
  if [[ -z $image ]]; then
    if [[ $build == 1 && $tool == podman ]]; then image="localhost/tifera:$version"
    elif [[ $build == 1 ]]; then image="tifera:$version"
    else image="ghcr.io/$(printf '%s' "${repo%%/*}" | tr '[:upper:]' '[:lower:]')/tifera:$version"; fi
  fi
  valid_ref "$image"
  if [[ -n $helper ]]; then valid_ref "$helper"; fi
  need tar; need gzip

  # Use this checkout when it is at the requested version.
  local root="" use_local=0 vre=${version//./\\.}
  if [[ -f $SCRIPT_DIR/tifera.yaml && -f $SCRIPT_DIR/helm/tifera/Chart.yaml ]]; then
    root=$(cd "$SCRIPT_DIR/.." && pwd)
  fi
  if [[ $source != release && -n $root ]] &&
     grep -qE "^[[:space:]]+image: tifera:${vre}[[:space:]]*$" "$root/deploy/tifera.yaml" &&
     grep -qE "^version: \"?${vre}\"?[[:space:]]*$" "$root/deploy/helm/tifera/Chart.yaml"; then
    use_local=1
  fi
  if [[ $source == local && $use_local == 0 ]]; then
    die "--source local: this script is not in a checkout of version $version"
  fi
  if [[ $build == 1 && $use_local == 0 ]]; then
    die "--build needs a repository checkout of version $version (run deploy/tifera-airgap.sh)"
  fi

  mkdir -p "$out"; out=$(cd "$out" && pwd)
  local tmp; tmp=$(tmp_dir)
  if [[ $use_local == 1 ]]; then
    log "Manifest and chart from this checkout ($root)"
    cp "$root/deploy/tifera.yaml" "$tmp/tifera.yaml"
    if command -v helm >/dev/null 2>&1; then
      helm package "$root/deploy/helm/tifera" -d "$tmp" >/dev/null
    else
      tar -czf "$tmp/tifera-$version.tgz" -C "$root/deploy/helm" tifera
    fi
  else
    local base="https://github.com/$repo/releases/download/v$version"
    log "Manifest and chart from $base"
    fetch "$base/tifera-$version.yaml" "$tmp/tifera.yaml"
    fetch "$base/tifera-$version.tgz" "$tmp/tifera-$version.tgz"
  fi
  [[ -s $tmp/tifera.yaml && -s $tmp/tifera-$version.tgz ]] || die "manifest or chart missing"
  render_manifest "$tmp/tifera.yaml" "$image" "$helper" > /dev/null   # fail now, not offline

  local plat arch name dir list made=()
  IFS=',' read -r -a list <<< "$platforms"
  for plat in "${list[@]}"; do
    plat=$(printf '%s' "$plat" | tr -d '[:space:]')
    case $plat in linux/amd64|linux/arm64) ;; *) die "unsupported platform '$plat' (linux/amd64, linux/arm64)" ;; esac
    arch=${plat#linux/}
    name="tifera-airgap-$version-linux-$arch"
    dir="$out/$name"
    rm -rf "$dir" "$out/$name.tar.gz" "$out/$name.tar.gz.sha256"
    mkdir -p "$dir/images" "$dir/manifests" "$dir/chart"

    log "[$plat] TifEra image $image"
    if [[ $build == 1 ]]; then
      "$tool" build --platform "$plat" -t "$image" "$root/backend" >&2
      save_image "$tool" "$image" "$plat" "$dir/images/tifera.tar" 0
    else
      save_image "$tool" "$image" "$plat" "$dir/images/tifera.tar" "$pull"
    fi
    if [[ -n $helper ]]; then
      log "[$plat] helper image $helper"
      save_image "$tool" "$helper" "$plat" "$dir/images/helper.tar" 1
    fi

    cp "$tmp/tifera.yaml" "$dir/manifests/tifera.yaml"
    cp "$tmp/tifera-$version.tgz" "$dir/chart/tifera-$version.tgz"
    cp "$SCRIPT_PATH" "$dir/tifera-airgap.sh"
    chmod +x "$dir/tifera-airgap.sh"
    {
      printf 'BUNDLE_VERSION=%s\n' "$version"
      printf 'BUNDLE_PLATFORM=%s\n' "$plat"
      printf 'TIFERA_IMAGE=%s\n' "$image"
      printf 'HELPER_IMAGE=%s\n' "$helper"
      printf 'MANIFEST=manifests/tifera.yaml\n'
      printf 'CHART=chart/tifera-%s.tgz\n' "$version"
      printf 'CREATED=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    } > "$dir/bundle.env"
    write_readme "$version" "$plat" "$image" "$helper" > "$dir/README.txt"
    (cd "$dir" && find . -type f | sed 's#^\./##' | LC_ALL=C sort |
      while IFS= read -r f; do sha256_file "$f"; done) > "$tmp/SHA256SUMS"
    mv "$tmp/SHA256SUMS" "$dir/SHA256SUMS"

    log "[$plat] packing $name.tar.gz"
    tar -czf "$out/$name.tar.gz" -C "$out" "$name"
    (cd "$out" && sha256_file "$name.tar.gz" > "$name.tar.gz.sha256")
    if [[ $keep == 0 ]]; then rm -rf "$dir"; fi
    made+=("$out/$name.tar.gz")
  done

  log "Done:"
  local f
  for f in "${made[@]}"; do
    printf '  %s  (%s)\n' "$f" "$(du -h "$f" | cut -f1)" >&2
  done
  cat >&2 <<EOF

Carry the .tar.gz (and its .sha256) into the air gap, then:
  sha256sum -c <archive>.sha256
  tar xzf <archive> && cd <archive without .tar.gz>
  ./tifera-airgap.sh up --registry <your registry>     # or: up --import k3s
EOF
}

# --- verify / load / install ---------------------------------------------------

cmd_verify() {
  while (($#)); do
    case $1 in
      --bundle) need_arg "$@"; BUNDLE_DIR=$2; shift 2 ;;
      -h|--help) usage; exit 0 ;;
      *) die "verify: unknown option $1 (see: $0 help)" ;;
    esac
  done
  load_bundle
  [[ -f $BUNDLE_DIR/SHA256SUMS ]] || die "no SHA256SUMS in $BUNDLE_DIR"
  log "Verifying $(basename "$BUNDLE_DIR")"
  local out
  if ! out=$(cd "$BUNDLE_DIR" && sha256_check SHA256SUMS 2>&1); then
    printf '%s\n' "$out" | grep -v ': OK$' >&2 || true
    die "checksum mismatch: the bundle is damaged or was altered - copy it again"
  fi
  log "All $(wc -l < "$BUNDLE_DIR/SHA256SUMS" | tr -d ' ') files intact (TifEra $B_VERSION, $B_PLATFORM)"
}

push_image() { # tool file ref dst insecure
  local tool=$1 file=$2 ref=$3 dst=$4 insecure=$5 loaded
  case $tool in
    docker|podman)
      loaded=$("$tool" load -i "$file" | sed -n 's/^Loaded image[^:]*: *//p' | tail -n 1)
      [[ -n $loaded ]] || loaded=$ref
      "$tool" tag "$loaded" "$dst"
      if [[ $tool == podman && $insecure == 1 ]]; then podman push --tls-verify=false "$dst"
      else "$tool" push "$dst"; fi
      ;;
    skopeo)
      if [[ $insecure == 1 ]]; then skopeo copy --dest-tls-verify=false "docker-archive:$file" "docker://$dst"
      else skopeo copy "docker-archive:$file" "docker://$dst"; fi
      ;;
  esac
}

import_image() { # target file
  local target=$1 file=$2 name
  case $target in
    k3s)        need k3s; as_root k3s ctr -n k8s.io images import "$file" ;;
    containerd) need ctr; as_root ctr -n k8s.io images import "$file" ;;
    kind|kind=*)
      need kind; name=${target#kind}; name=${name#=}
      kind load image-archive "$file" --name "${name:-kind}" ;;
    k3d|k3d=*)
      need k3d; name=${target#k3d}; name=${name#=}
      k3d image import "$file" -c "${name:-k3s-default}" ;;
    minikube|minikube=*)
      need minikube; name=${target#minikube}; name=${name#=}
      if [[ -n $name ]]; then minikube image load "$file" -p "$name"; else minikube image load "$file"; fi ;;
    docker)     need docker; docker load -i "$file" ;;
  esac
}

cmd_load() {
  local registry="" target="" tool=auto insecure=0
  while (($#)); do
    case $1 in
      --registry) need_arg "$@"; registry=$2; shift 2 ;;
      --import)   need_arg "$@"; target=$2; shift 2 ;;
      --tool)     need_arg "$@"; tool=$2; shift 2 ;;
      --insecure) insecure=1; shift ;;
      --bundle)   need_arg "$@"; BUNDLE_DIR=$2; shift 2 ;;
      -h|--help)  usage; exit 0 ;;
      *) die "load: unknown option $1 (see: $0 help)" ;;
    esac
  done
  load_bundle
  [[ -n $registry || -n $target ]] || die "load: pass --registry HOST[:PORT][/PATH] or --import TARGET"
  [[ -z $registry || -z $target ]] || die "load: --registry and --import exclude each other"

  local entries=("tifera.tar|$B_TIFERA") entry file ref dst
  if [[ -n $B_HELPER ]]; then entries+=("helper.tar|$B_HELPER"); fi
  for entry in "${entries[@]}"; do
    [[ -f $BUNDLE_DIR/images/${entry%%|*} ]] || die "missing images/${entry%%|*} in the bundle"
  done

  if [[ -n $registry ]]; then
    registry=$(norm_registry "$registry")
    tool=$(pick_tool "$tool" docker podman skopeo)
    if [[ $tool == docker && $insecure == 1 && $registry != localhost* && $registry != 127.0.0.1* ]]; then
      warn "docker ignores --insecure: list $registry under insecure-registries in /etc/docker/daemon.json"
    fi
    for entry in "${entries[@]}"; do
      file="$BUNDLE_DIR/images/${entry%%|*}"; ref=${entry#*|}
      dst=$(retarget "$registry" "$ref")
      log "Pushing $ref -> $dst ($tool)"
      push_image "$tool" "$file" "$ref" "$dst" "$insecure"
    done
    log "Images are in $registry. Next: $0 install --registry $registry"
  else
    case $target in
      k3s|containerd|kind|kind=*|k3d|k3d=*|minikube|minikube=*|docker) ;;
      *) die "--import must be k3s, containerd, kind[=CLUSTER], k3d[=CLUSTER], minikube[=PROFILE] or docker" ;;
    esac
    if [[ $(host_arch) != "${B_PLATFORM#linux/}" ]]; then
      warn "this machine is $(host_arch), the bundle is $B_PLATFORM"
    fi
    for entry in "${entries[@]}"; do
      file="$BUNDLE_DIR/images/${entry%%|*}"; ref=${entry#*|}
      log "Importing $ref ($target)"
      import_image "$target" "$file"
    done
    case $target in
      k3s|containerd)
        warn "imported on this node only: run 'load --import $target' on every node that may run TifEra or a debug container, or use --registry" ;;
    esac
    log "Images imported. Next: $0 install"
  fi
}

preflight() { # extra kubectl args (e.g. --context X)
  if ! command -v kubectl >/dev/null 2>&1; then
    warn "kubectl not found: skipping the cluster checks"; return 0
  fi
  kubectl "$@" version --request-timeout=15s >/dev/null 2>&1 ||
    die "kubectl cannot reach the cluster (check your kubeconfig or --context)"
  local want=${B_PLATFORM#linux/} archs a classes
  archs=$(kubectl "$@" get nodes -o jsonpath='{range .items[*]}{.status.nodeInfo.architecture}{"\n"}{end}' 2>/dev/null | sort -u || true)
  for a in $archs; do
    if [[ $a != "$want" ]]; then
      warn "the cluster has $a nodes; this bundle is $want only - pods placed there fail to start (pin TifEra with a nodeSelector, or add an $a bundle)"
    fi
  done
  classes=$(kubectl "$@" get storageclass \
    -o jsonpath='{range .items[*]}{.metadata.annotations.storageclass\.kubernetes\.io/is-default-class}{"\n"}{end}' 2>/dev/null || true)
  if [[ $'\n'$classes$'\n' != *$'\ntrue\n'* ]]; then
    warn "no default StorageClass: TifEra's 1Gi PVC stays Pending until one exists (Helm: persistence.storageClass)"
  fi
}

chart_fullname() { # release
  if [[ $1 == *tifera* ]]; then printf '%s\n' "$1"; else printf '%s-tifera\n' "$1"; fi
}

cmd_install() {
  local registry="" helm=0 ns="" release=tifera ctx="" wait=1 dry=0 helm_only=0
  local values=() sets=()
  while (($#)); do
    case $1 in
      --registry)  need_arg "$@"; registry=$2; shift 2 ;;
      --helm)      helm=1; shift ;;
      --namespace) need_arg "$@"; ns=$2; shift 2 ;;
      --release)   need_arg "$@"; release=$2; shift 2 ;;
      -f|--values) need_arg "$@"; [[ -f $2 ]] || die "no such file: $2"; values+=("$2"); helm_only=1; shift 2 ;;
      --set)       need_arg "$@"; sets+=("$2"); helm_only=1; shift 2 ;;
      --context)   need_arg "$@"; ctx=$2; shift 2 ;;
      --no-wait)   wait=0; shift ;;
      --dry-run)   dry=1; shift ;;
      --bundle)    need_arg "$@"; BUNDLE_DIR=$2; shift 2 ;;
      -h|--help)   usage; exit 0 ;;
      *) die "install: unknown option $1 (see: $0 help)" ;;
    esac
  done
  load_bundle
  local image=$B_TIFERA helper=$B_HELPER kc=() svc
  if [[ -n $registry ]]; then
    registry=$(norm_registry "$registry")
    image=$(retarget "$registry" "$image")
    if [[ -n $helper ]]; then helper=$(retarget "$registry" "$helper"); fi
  fi
  if [[ -n $ctx ]]; then kc=(--context "$ctx"); fi

  if [[ $helm == 1 ]]; then
    [[ $release =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]] || die "--release must be a DNS label"
    [[ -n $B_CHART && -f $BUNDLE_DIR/$B_CHART ]] || die "the bundle has no Helm chart"
    ns=${ns:-tifera}
    local args=(--namespace "$ns"
      --set-string "image.repository=$(ref_repo "$image")"
      --set-string "image.tag=$(ref_tag "$image")")
    if [[ -n $helper ]]; then
      args+=(--set-string "config.debugImage=$helper" --set-string "nodeShell.image=$helper")
    fi
    local v
    for v in ${values[@]+"${values[@]}"}; do args+=(--values "$v"); done
    for v in ${sets[@]+"${sets[@]}"}; do args+=(--set "$v"); done
    if [[ -n $ctx ]]; then args+=(--kube-context "$ctx"); fi
    need helm
    if [[ $dry == 1 ]]; then
      helm template "$release" "$BUNDLE_DIR/$B_CHART" "${args[@]}"
      return 0
    fi
    preflight ${kc[@]+"${kc[@]}"}
    if [[ $wait == 1 ]]; then args+=(--wait --timeout 5m); fi
    log "helm upgrade --install $release (namespace $ns, image $image)"
    helm upgrade --install "$release" "$BUNDLE_DIR/$B_CHART" --create-namespace "${args[@]}"
    svc=$(chart_fullname "$release")
  else
    [[ -z $ns || $ns == tifera ]] || die "the manifest always installs into namespace tifera: add --helm for another namespace"
    [[ $helm_only == 0 ]] || die "--values and --set are Helm options: add --helm"
    local rendered; rendered="$(tmp_dir)/tifera.yaml"
    render_manifest "$BUNDLE_DIR/$B_MANIFEST" "$image" "$helper" > "$rendered"
    if [[ $dry == 1 ]]; then cat "$rendered"; return 0; fi
    need kubectl
    preflight ${kc[@]+"${kc[@]}"}
    log "kubectl apply (namespace tifera, image $image)"
    kubectl ${kc[@]+"${kc[@]}"} apply -f "$rendered"
    if [[ $wait == 1 ]]; then
      kubectl ${kc[@]+"${kc[@]}"} -n tifera rollout status deployment/tifera --timeout=300s
    fi
    ns=tifera; svc=tifera
  fi

  log "TifEra $B_VERSION is installed in namespace $ns."
  cat >&2 <<EOF
Open it:  kubectl${ctx:+ --context $ctx} -n $ns port-forward svc/$svc 8080:80
          then http://localhost:8080
Create the admin account right away: until then, whoever opens it first claims it.
EOF
}

cmd_render() {
  local registry="" manifest="" image="" helper=$DEFAULT_HELPER
  while (($#)); do
    case $1 in
      --registry) need_arg "$@"; registry=$2; shift 2 ;;
      --manifest) need_arg "$@"; manifest=$2; shift 2 ;;
      --image)    need_arg "$@"; image=$2; shift 2 ;;
      --helper)   need_arg "$@"; helper=$2; shift 2 ;;
      --bundle)   need_arg "$@"; BUNDLE_DIR=$2; shift 2 ;;
      -h|--help)  usage; exit 0 ;;
      *) die "render: unknown option $1 (see: $0 help)" ;;
    esac
  done
  if [[ -n $manifest ]]; then
    [[ -f $manifest ]] || die "no such file: $manifest"
    [[ -n $image ]] || die "render --manifest needs --image"
  else
    load_bundle
    manifest="$BUNDLE_DIR/$B_MANIFEST"; image=$B_TIFERA; helper=$B_HELPER
  fi
  if [[ -n $registry ]]; then
    registry=$(norm_registry "$registry")
    image=$(retarget "$registry" "$image")
    if [[ -n $helper ]]; then helper=$(retarget "$registry" "$helper"); fi
  fi
  valid_ref "$image"
  if [[ -n $helper ]]; then valid_ref "$helper"; fi
  render_manifest "$manifest" "$image" "$helper"
}

cmd_up() {
  local load_args=() install_args=()
  while (($#)); do
    case $1 in
      --registry) need_arg "$@"; load_args+=("$1" "$2"); install_args+=("$1" "$2"); shift 2 ;;
      --import|--tool) need_arg "$@"; load_args+=("$1" "$2"); shift 2 ;;
      --insecure) load_args+=("$1"); shift ;;
      --bundle)   need_arg "$@"; BUNDLE_DIR=$2; shift 2 ;;
      --helm|--no-wait) install_args+=("$1"); shift ;;
      --namespace|--release|-f|--values|--set|--context)
                  need_arg "$@"; install_args+=("$1" "$2"); shift 2 ;;
      --dry-run)  die "up changes things by design: use install --dry-run" ;;
      -h|--help)  usage; exit 0 ;;
      *) die "up: unknown option $1 (see: $0 help)" ;;
    esac
  done
  cmd_verify
  cmd_load ${load_args[@]+"${load_args[@]}"}
  cmd_install ${install_args[@]+"${install_args[@]}"}
}

main() {
  local cmd=${1:-help}
  if (($#)); then shift; fi
  case $cmd in
    bundle)  cmd_bundle "$@" ;;
    verify)  cmd_verify "$@" ;;
    load)    cmd_load "$@" ;;
    install) cmd_install "$@" ;;
    up)      cmd_up "$@" ;;
    render)  cmd_render "$@" ;;
    version|--version) printf '%s\n' "$DEFAULT_VERSION" ;;
    help|-h|--help) usage ;;
    *) usage >&2; die "unknown command: $cmd" ;;
  esac
}

main "$@"
