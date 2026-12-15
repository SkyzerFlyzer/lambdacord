#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: scripts/build-lambda.sh <lambda-folder>

Builds a C++ AWS Lambda in Docker using an Amazon Linux 2023 environment,
strips the resulting bootstrap binary, and writes a deployable zip to:
  packaged-lambdas/<lambda-name>.zip

Environment variables:
  LAMBDA_ARCH=arm64|x86_64          Lambda architecture. Default: arm64
  LAMBDA_BUILDER_IMAGE=<tag>        Docker image tag. Default derived from arch
  LAMBDA_SKIP_IMAGE_BUILD=1         Reuse an existing builder image
  LAMBDA_BUILD_MODE=coverage       Build an instrumented package under coverage/
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

if [[ $# -ne 1 ]]; then
  usage >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
LAMBDA_DIR_INPUT="$1"
PACKAGED_LAMBDAS_DIR="${REPO_ROOT}/packaged-lambdas"

if [[ ! -d "${LAMBDA_DIR_INPUT}" ]]; then
  echo "Lambda folder does not exist: ${LAMBDA_DIR_INPUT}" >&2
  exit 1
fi

LAMBDA_DIR="$(cd "${LAMBDA_DIR_INPUT}" && pwd)"
LAMBDA_ARCH="${LAMBDA_ARCH:-arm64}"
BUILD_MODE="${LAMBDA_BUILD_MODE:-build}"
SCENARIO_LABEL=()
if [[ -n "${LAMBDACORD_SCENARIO_PID:-}" ]]; then
  SCENARIO_LABEL=(--label "lambdacord.scenario.pid=${LAMBDACORD_SCENARIO_PID}"
                  --label "lambdacord.scenario.host=${LAMBDACORD_SCENARIO_HOST}"
                  --label "lambdacord.scenario.start=${LAMBDACORD_SCENARIO_START}")
fi
if [[ "${BUILD_MODE}" != build && "${BUILD_MODE}" != coverage ]]; then
  echo "Unsupported build mode: ${BUILD_MODE}" >&2
  exit 1
fi

if [[ "${LAMBDA_DIR}" != "${REPO_ROOT}"/* ]]; then
  echo "Lambda folder must be inside the repository: ${LAMBDA_DIR}" >&2
  exit 1
fi

LAMBDA_DIR_RELATIVE="${LAMBDA_DIR#${REPO_ROOT}/}"
LAMBDA_PACKAGE_NAME="$(basename "${LAMBDA_DIR}")"

case "${LAMBDA_DIR_RELATIVE}" in
  # TODO: Avoid hard-coded module paths in framework build scripts.
  modules/nitrado-core/lambdas/oauth-*|modules/nitrado-core/lambdas/token-refresher)
    LAMBDA_PACKAGE_NAME="nitrado-${LAMBDA_PACKAGE_NAME}"
    ;;
esac

case "${LAMBDA_ARCH}" in
  arm64)
    DOCKER_PLATFORM="linux/arm64"
    ;;
  x86_64)
    DOCKER_PLATFORM="linux/amd64"
    ;;
  *)
    echo "Unsupported LAMBDA_ARCH: ${LAMBDA_ARCH}. Use arm64 or x86_64." >&2
    exit 1
    ;;
esac

IMAGE_TAG="${LAMBDA_BUILDER_IMAGE:-lambdacord-lambda-builder:${LAMBDA_ARCH}}"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is required but was not found in PATH." >&2
  exit 1
fi

if [[ "${LAMBDA_SKIP_IMAGE_BUILD:-0}" != "1" ]]; then
  docker buildx build \
    --load \
    --platform "${DOCKER_PLATFORM}" \
    --tag "${IMAGE_TAG}" \
    --file "${REPO_ROOT}/docker/lambda-builder/Dockerfile" \
    "${REPO_ROOT}"
fi

mkdir -p "${PACKAGED_LAMBDAS_DIR}"
if [[ "${BUILD_MODE}" == coverage ]]; then
  PACKAGED_LAMBDAS_DIR="${PACKAGED_LAMBDAS_DIR}/coverage"
  mkdir -p "${PACKAGED_LAMBDAS_DIR}"
fi

if [[ "${LAMBDA_DEPS_READY:-0}" != "1" ]]; then
  docker run --rm ${SCENARIO_LABEL[@]+"${SCENARIO_LABEL[@]}"} --platform "${DOCKER_PLATFORM}" \
    -e LAMBDA_PACKAGE_NAME="${LAMBDA_PACKAGE_NAME}" \
    -e PACKAGED_LAMBDAS_DIR=/workspace/packaged-lambdas \
    -v "${REPO_ROOT}:/workspace" \
    -v "${REPO_ROOT}/scripts/build-lambda-in-docker.sh:/opt/lambda-builder/build-lambda-in-docker.sh:ro" "${IMAGE_TAG}" \
    /opt/lambda-builder/build-lambda-in-docker.sh --mode deps "/workspace/${LAMBDA_DIR_RELATIVE}"
fi
BUILD_KEY="$(python3 "${REPO_ROOT}/scripts/lib/build-key.py" "${LAMBDA_PACKAGE_NAME}" "${LAMBDA_ARCH}" "${BUILD_MODE}")"
KEY_PATH="${PACKAGED_LAMBDAS_DIR}/${LAMBDA_PACKAGE_NAME}.zip.key"
if [[ "${LAMBDA_NO_CACHE:-0}" != "1" && -f "${PACKAGED_LAMBDAS_DIR}/${LAMBDA_PACKAGE_NAME}.zip" && -f "${KEY_PATH}" ]] && [[ "$(cat "${KEY_PATH}")" == "${BUILD_KEY}" ]]; then
  echo "Reusing ${LAMBDA_PACKAGE_NAME}.zip"
  exit 0
fi

rm -f "${KEY_PATH}"
docker run --rm ${SCENARIO_LABEL[@]+"${SCENARIO_LABEL[@]}"} \
  --platform "${DOCKER_PLATFORM}" \
  -e LAMBDA_ARCH="${LAMBDA_ARCH}" \
  -e LAMBDA_PACKAGE_NAME="${LAMBDA_PACKAGE_NAME}" \
  -e PACKAGED_LAMBDAS_DIR="/workspace/packaged-lambdas" \
  -v "${REPO_ROOT}:/workspace" \
  -v "${REPO_ROOT}/scripts/build-lambda-in-docker.sh:/opt/lambda-builder/build-lambda-in-docker.sh:ro" \
  "${IMAGE_TAG}" \
  /opt/lambda-builder/build-lambda-in-docker.sh --mode "${BUILD_MODE}" "/workspace/${LAMBDA_DIR_RELATIVE}"

printf '%s\n' "${BUILD_KEY}" > "${KEY_PATH}"
