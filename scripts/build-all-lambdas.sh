#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: scripts/build-all-lambdas.sh [--list] [--repo-root <dir>] [--module-path <path>]...

Builds the five framework router Lambdas plus every installed module Lambda.
When one or more --module-path options are provided, only Lambdas declared by
those modules are added to the framework build. A path may name a module
directory or its module.manifest.json file and may be relative to the repo root.

Options:
  --list                Print Lambda paths without building.
  --repo-root <dir>     Use this repository tree.
  --module-path <path>  Include this module. Repeat to include several modules.
  -h, --help            Show this help.
EOF
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
LAMBDA_ARCH="${LAMBDA_ARCH:-arm64}"
LAMBDA_BUILDER_IMAGE="${LAMBDA_BUILDER_IMAGE:-lambdacord-lambda-builder:${LAMBDA_ARCH}}"
MODULE_PATHS=()
LIST_ONLY=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --list)
      LIST_ONLY=1
      shift
      ;;
    --repo-root)
      if [[ -z "${2:-}" ]]; then
        echo "--repo-root requires a value" >&2
        exit 1
      fi
      REPO_ROOT="$(cd "$2" && pwd)"
      shift 2
      ;;
    --module-path)
      if [[ -z "${2:-}" ]]; then
        echo "--module-path requires a value" >&2
        exit 1
      fi
      MODULE_PATHS+=("$2")
      shift 2
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

LAMBDA_LIST="$(python3 -c '
from pathlib import Path
import sys

repo_root = Path(sys.argv[1])
sys.path.insert(0, sys.argv[2])
from discord_modules import lambda_dirs

for path in lambda_dirs(repo_root, sys.argv[3:] or None):
    print(path.relative_to(repo_root))
' "${REPO_ROOT}" "${SCRIPT_DIR}/lib" ${MODULE_PATHS[@]+"${MODULE_PATHS[@]}"})"

if [[ "${LIST_ONLY}" == "1" ]]; then
  printf '%s\n' "${LAMBDA_LIST}"
  exit 0
fi

case "${LAMBDA_ARCH}" in
  arm64) DOCKER_PLATFORM="linux/arm64" ;;
  x86_64) DOCKER_PLATFORM="linux/amd64" ;;
  *) echo "Unsupported LAMBDA_ARCH: ${LAMBDA_ARCH}. Use arm64 or x86_64." >&2; exit 1 ;;
esac

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is required but was not found in PATH." >&2
  exit 1
fi

LAMBDA_DIRS=()
while IFS= read -r lambda_dir; do
  [[ -n "${lambda_dir}" ]] && LAMBDA_DIRS+=("${lambda_dir}")
done <<< "${LAMBDA_LIST}"

if [[ "${LAMBDA_SKIP_IMAGE_BUILD:-0}" != "1" ]]; then
  docker buildx build \
    --load \
    --platform "${DOCKER_PLATFORM}" \
    --tag "${LAMBDA_BUILDER_IMAGE}" \
    --file "${REPO_ROOT}/docker/lambda-builder/Dockerfile" \
    "${REPO_ROOT}"
fi

DEP_DIRS=()
for lambda_dir in ${LAMBDA_DIRS[@]+"${LAMBDA_DIRS[@]}"}; do
  DEP_DIRS+=("/workspace/${lambda_dir}")
done
docker run --rm --platform "${DOCKER_PLATFORM}" \
  -e PACKAGED_LAMBDAS_DIR=/workspace/packaged-lambdas \
  -v "${REPO_ROOT}:/workspace" \
  -v "${REPO_ROOT}/scripts/build-lambda-in-docker.sh:/opt/lambda-builder/build-lambda-in-docker.sh:ro" "${LAMBDA_BUILDER_IMAGE}" \
  /opt/lambda-builder/build-lambda-in-docker.sh --mode deps ${DEP_DIRS[@]+"${DEP_DIRS[@]}"}

for lambda_dir in ${LAMBDA_DIRS[@]+"${LAMBDA_DIRS[@]}"}; do
  LAMBDA_ARCH="${LAMBDA_ARCH}" \
  LAMBDA_BUILDER_IMAGE="${LAMBDA_BUILDER_IMAGE}" \
  LAMBDA_SKIP_IMAGE_BUILD=1 \
  LAMBDA_DEPS_READY=1 \
  "${REPO_ROOT}/scripts/build-lambda.sh" "${REPO_ROOT}/${lambda_dir}"
done
