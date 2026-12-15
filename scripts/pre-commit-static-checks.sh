#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
LAMBDA_ARCH="${LAMBDA_ARCH:-arm64}"
LAMBDA_BUILDER_IMAGE="${LAMBDA_BUILDER_IMAGE:-lambdacord-lambda-builder:${LAMBDA_ARCH}}"
DIFF_RANGE="${STATIC_CHECKS_DIFF_RANGE:-}"
ALL=0

usage() {
  cat <<'EOF'
Usage:
  scripts/pre-commit-static-checks.sh [--all | --diff-range <ref>...<ref>] [<lambda-dir>...]

Without arguments, the script discovers staged files (git diff --cached) and
runs checks for affected Lambda dependencies.

With --diff-range (or the STATIC_CHECKS_DIFF_RANGE env var), the affected files
are discovered from the base ref and working changes across installed repos.
This is how CI analyzes a whole PR on a fresh checkout with an empty index.
Everything else about tool selection and behavior is identical.
EOF
}

POSITIONAL_ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --diff-range)
      if [[ $# -lt 2 ]]; then
        echo "--diff-range requires a <ref>...<ref> argument." >&2
        exit 1
      fi
      DIFF_RANGE="$2"
      shift 2
      ;;
    --diff-range=*)
      DIFF_RANGE="${1#*=}"
      shift
      ;;
    --all)
      ALL=1
      shift
      ;;
    *)
      POSITIONAL_ARGS+=("$1")
      shift
      ;;
  esac
done

if [[ "${ALL}" == 1 && ( -n "${DIFF_RANGE}" || ${#POSITIONAL_ARGS[@]} -gt 0 ) ]]; then
  echo "--all cannot be combined with a diff range or explicit targets." >&2
  exit 1
fi
if [[ ${#POSITIONAL_ARGS[@]} -gt 0 ]]; then
  set -- "${POSITIONAL_ARGS[@]}"
else
  set --
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is required but was not found in PATH." >&2
  exit 1
fi

CHECK_JOBS="${STATIC_CHECK_JOBS:-$(python3 "${SCRIPT_DIR}/lib/job_count.py" static)}"
if [[ ! "${CHECK_JOBS}" =~ ^[1-9][0-9]*$ ]]; then
  echo "STATIC_CHECK_JOBS must be a positive integer." >&2
  exit 1
fi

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

SELECTED_TARGETS=()
SCENARIO_CHANGES=0
package_name_for_target() {
  local target="$1"
  local package_name
  package_name="$(basename "${target}")"
  case "${target#${REPO_ROOT}/}" in
    modules/nitrado-core/lambdas/oauth-*|modules/nitrado-core/lambdas/token-refresher) package_name="nitrado-${package_name}" ;;
  esac
  printf '%s\n' "${package_name}"
}
if [[ $# -gt 0 ]]; then
  for target in "$@"; do
    if [[ ! -d "${target}" ]]; then
      echo "Target directory does not exist: ${target}" >&2
      exit 1
    fi
    SELECTED_TARGETS+=("$(cd "${target}" && pwd)")
  done
else
  selection_file="$(mktemp)"
  targets_file="$(mktemp)"
  trap 'rm -f "${selection_file}" "${targets_file}"' EXIT
  if [[ "${ALL}" == 1 ]]; then
    printf '%s\n' '{"analysis": {}, "scenarios": {}}' > "${selection_file}"
  elif [[ -n "${DIFF_RANGE}" ]]; then
    python3 "${REPO_ROOT}/scripts/affected.py" --base "${DIFF_RANGE%%...*}" --json > "${selection_file}"
  else
    python3 "${REPO_ROOT}/scripts/affected.py" --staged --json > "${selection_file}"
  fi
  python3 - "${REPO_ROOT}" "${selection_file}" "${ALL}" > "${targets_file}" <<'PYCODE'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path[:0] = [str(root / 'scripts/lib'), str(root / 'tests/scenarios')]
from lib.scenario import Catalog
catalog = Catalog()
selected = set(json.loads(Path(sys.argv[2]).read_text())['analysis'])
if sys.argv[3] == '1':
    selected = set(catalog.lambdas)
for path in (root / 'modules').glob('*/tests/scenarios/families.json'):
    for representative, siblings in json.loads(path.read_text()).items():
        if representative not in catalog.lambdas or any(name not in catalog.lambdas for name in siblings):
            raise ValueError(f'{path}: analysis family contains an unknown Lambda')
        if selected.intersection(siblings):
            selected.difference_update(siblings)
            selected.add(representative)
for name, path in catalog.lambdas.items():
    if name in selected:
        print(path)
PYCODE
  while IFS= read -r target; do
    SELECTED_TARGETS+=("${target}")
  done < "${targets_file}"
  if python3 - "${selection_file}" <<'PYCODE'
import json, sys
sys.exit(not bool(json.load(open(sys.argv[1]))['scenarios']))
PYCODE
  then
    SCENARIO_CHANGES=1
  fi
fi

if [[ ${#SELECTED_TARGETS[@]} -eq 0 && ${SCENARIO_CHANGES} -eq 0 ]]; then
  echo "No staged C++ Lambda changes detected; skipping pre-commit checks."
  exit 0
fi

if [[ "${LAMBDA_SKIP_IMAGE_BUILD:-0}" != "1" ]]; then
  docker buildx build \
    --load \
    --platform "${DOCKER_PLATFORM}" \
    --tag "${LAMBDA_BUILDER_IMAGE}" \
    --file "${REPO_ROOT}/docker/lambda-builder/Dockerfile" \
    "${REPO_ROOT}"
fi

SORTED_TARGETS=()
while IFS= read -r line; do
  SORTED_TARGETS+=("${line}")
done < <(printf '%s\n' "${SELECTED_TARGETS[@]-}" | sed '/^$/d' | sort)

needs_discord_local_tests() {
  local target

  if [[ ${SCENARIO_CHANGES} -eq 1 ]]; then
    return 0
  fi

  for target in ${SORTED_TARGETS[@]+"${SORTED_TARGETS[@]}"}; do
    case "${target#${REPO_ROOT}/}" in
      src/lambdas/*)
        return 0
        ;;
      modules/*/lambdas/*)
        return 0
        ;;
    esac
  done

  return 1
}

docker run --rm --platform "${DOCKER_PLATFORM}" \
  -v "${REPO_ROOT}:/workspace" "${LAMBDA_BUILDER_IMAGE}" \
  python3 /workspace/scripts/static/project-checks.py --fixtures

analysis_failed=0
analyze_target() {
  local target="$1" rel_target package_name build_key check_key key_path
  rel_target="${target#${REPO_ROOT}/}"
  package_name="$(package_name_for_target "${target}")"
  docker run --rm --platform "${DOCKER_PLATFORM}" \
    -e LAMBDA_PACKAGE_NAME="${package_name}" \
    -e PACKAGED_LAMBDAS_DIR=/workspace/packaged-lambdas \
    -v "${REPO_ROOT}:/workspace" \
    -v "${REPO_ROOT}/scripts/build-lambda-in-docker.sh:/opt/lambda-builder/build-lambda-in-docker.sh:ro" \
    "${LAMBDA_BUILDER_IMAGE}" \
    /opt/lambda-builder/build-lambda-in-docker.sh --mode deps "/workspace/${rel_target}"
  build_key="$(python3 "${REPO_ROOT}/scripts/lib/build-key.py" "${package_name}" "${LAMBDA_ARCH}" checks)"
  check_key="$(python3 - "${REPO_ROOT}" "${build_key}" <<'PYCODE'
import hashlib, sys
from pathlib import Path
root = Path(sys.argv[1])
digest = hashlib.sha256(sys.argv[2].encode())
paths = [root / '.clang-tidy', root / 'scripts/pre-commit-static-checks.sh', root / 'scripts/affected.py']
paths += [p for p in (root / 'scripts/static').rglob('*') if p.is_file() and '__pycache__' not in p.parts]
for path in sorted(paths):
    digest.update(str(path.relative_to(root)).encode() + b'\0')
    digest.update(hashlib.sha256(path.read_bytes()).digest())
print(digest.hexdigest())
PYCODE
)"
  key_path="${REPO_ROOT}/packaged-lambdas/analysis/${package_name}.key"
  if [[ "${ALL}" != 1 && -f "${key_path}" ]] && [[ "$(cat "${key_path}")" == "${check_key}" ]]; then
    echo "==> Reusing analysis for ${rel_target}"
    return 0
  fi
  echo "==> Running pre-commit checks for ${rel_target}"
  if docker run --rm \
    --platform "${DOCKER_PLATFORM}" \
    -e LAMBDA_ARCH="${LAMBDA_ARCH}" \
    -e LAMBDA_PACKAGE_NAME="$(package_name_for_target "${target}")" \
    -v "${REPO_ROOT}:/workspace" \
    -v "${REPO_ROOT}/scripts/build-lambda-in-docker.sh:/opt/lambda-builder/build-lambda-in-docker.sh:ro" \
    "${LAMBDA_BUILDER_IMAGE}" \
    /opt/lambda-builder/build-lambda-in-docker.sh --mode checks "/workspace/${rel_target}"; then
    mkdir -p "$(dirname "${key_path}")"
    printf '%s\n' "${check_key}" > "${key_path}"
  else
    rm -f "${key_path}"
    return 1
  fi
}

pids=()
for target in ${SORTED_TARGETS[@]+"${SORTED_TARGETS[@]}"}; do
  analyze_target "${target}" &
  pids+=("$!")
  if [[ ${#pids[@]} -ge ${CHECK_JOBS} ]]; then
    wait "${pids[0]}" || analysis_failed=1
    pids=("${pids[@]:1}")
  fi
done
for pid in ${pids[@]+"${pids[@]}"}; do
  wait "${pid}" || analysis_failed=1
done

if [[ ${analysis_failed} -ne 0 ]]; then
  exit 1
fi

if needs_discord_local_tests; then
  DISCORD_TEST_TARGETS=(
    "${REPO_ROOT}/src/lambdas/discord-interactions"
    "${REPO_ROOT}/src/lambdas/discord-application-command-handler"
    "${REPO_ROOT}/src/lambdas/discord-message-component-handler"
    "${REPO_ROOT}/src/lambdas/discord-modal-handler"
    "${REPO_ROOT}/src/lambdas/discord-autocomplete-handler"
  )

  echo "==> Building packaged Discord Lambdas for local valgrind tests"
  for target in ${DISCORD_TEST_TARGETS[@]+"${DISCORD_TEST_TARGETS[@]}"}; do
    LAMBDA_ARCH="${LAMBDA_ARCH}" \
    LAMBDA_BUILDER_IMAGE="${LAMBDA_BUILDER_IMAGE}" \
    LAMBDA_SKIP_IMAGE_BUILD=1 \
    "${REPO_ROOT}/scripts/build-lambda.sh" "${target}"
  done

  echo "==> Running framework scenarios under valgrind"
  DISCORD_TEST_PLATFORM="${DOCKER_PLATFORM}" \
  DISCORD_TEST_RUNTIME_IMAGE="${LAMBDA_BUILDER_IMAGE}" \
  DISCORD_TEST_CONTAINER_CMD="/usr/local/bin/aws-lambda-rie valgrind --quiet --leak-check=full --show-leak-kinds=all --error-exitcode=1 /var/runtime/bootstrap" \
  python3 "${REPO_ROOT}/tests/scenarios/run.py" --scenario "root/framework/*"
fi
