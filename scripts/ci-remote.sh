#!/usr/bin/env bash
set -euo pipefail

if [[ -z "${LAMBDACORD_CI_DOCKER_HOST:-}" ]]; then
  echo 'Usage: LAMBDACORD_CI_DOCKER_HOST=<docker host> scripts/ci-remote.sh [ci-local.sh arguments]' >&2
  exit 2
fi
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
TEMP_DIR="$(mktemp -d)"
STAGE_DIR=""
ASIDE_DIR=""
SWAP_DESTINATION=""
CONTAINER=""
TREE_NAME="$(basename "${ROOT}")"
export DOCKER_HOST="${LAMBDACORD_CI_DOCKER_HOST}"
# An old copy whose swap did not finish goes back in place, or stays where the warning says.
restore_aside() {
  if [[ -z "${ASIDE_DIR}" ]]; then return 0; fi
  if [[ -e "${ASIDE_DIR}/previous" && ! -e "${SWAP_DESTINATION}" ]] \
    && ! mv "${ASIDE_DIR}/previous" "${SWAP_DESTINATION}"; then
    echo "Warning: could not restore the previous reports; they remain in ${ASIDE_DIR}/previous." >&2
    ASIDE_DIR=""
    return 1
  fi
  rm -rf "${ASIDE_DIR}"
  ASIDE_DIR=""
}
cleanup() {
  restore_aside || true
  if [[ -n "${CONTAINER}" ]]; then docker rm -f "${CONTAINER}" >/dev/null 2>&1 || true; fi
  if [[ -n "${STAGE_DIR}" ]]; then rm -rf "${STAGE_DIR}"; fi
  rm -rf "${TEMP_DIR}"
}
# The old copy waits outside the staging folder with interrupts ignored, so a failed rename restores it instead of losing it.
swap_in() {
  local fresh="$1" status=0
  trap '' INT TERM
  SWAP_DESTINATION="$2"
  ASIDE_DIR="$(mktemp -d "${ROOT}/packaged-lambdas/.ci-remote-previous.XXXXXX")" || status=1
  if [[ "${status}" == 0 && -e "${SWAP_DESTINATION}" ]] && ! mv "${SWAP_DESTINATION}" "${ASIDE_DIR}/previous"; then
    status=1
  elif [[ "${status}" == 0 ]] && ! mv "${fresh}" "${SWAP_DESTINATION}"; then
    status=1
  fi
  restore_aside || true
  trap 'exit 130' INT
  trap 'exit 143' TERM
  return "${status}"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
cat > "${TEMP_DIR}/entrypoint.sh" <<'ENTRY'
#!/bin/sh
set -eu
finish() {
  status=$?
  trap - EXIT
  if [ -d "/opt/$TREE_NAME/packaged-lambdas" ]; then
    rm -rf /var/lib/docker/lambdacord-ci-cache
    cp -a "/opt/$TREE_NAME/packaged-lambdas" /var/lib/docker/lambdacord-ci-cache || status=1
    rm -rf /var/lib/docker/lambdacord-ci-cache/coverage/report /var/lib/docker/lambdacord-ci-cache/ci-plan.json
  fi
  echo "CI_REMOTE_EXIT=${status}"
  exit "$status"
}
trap finish EXIT
/usr/local/bin/dockerd-entrypoint.sh > /var/log/dockerd.log 2>&1 &
apk add --no-cache bash python3 py3-pytest py3-yaml git coreutils findutils zip unzip curl openssl
attempt=0
until docker info >/dev/null 2>&1; do
  attempt=$((attempt + 1))
  if [ "$attempt" -ge 120 ]; then cat /var/log/dockerd.log >&2; exit 1; fi
  sleep 1
done
git config --global --add safe.directory '*'
# This daemon serves only the single lambdacord-ci container, so every labelled container is a leftover.
leftovers="$(docker ps -aq --filter label=lambdacord.scenario.pid)"
if [ -n "$leftovers" ]; then docker rm -f $leftovers >/dev/null; fi
case "$(docker info --format '{{.Architecture}}')" in
  x86_64) export LAMBDA_ARCH=x86_64 DISCORD_TEST_PLATFORM=linux/amd64 LAMBDA_BUILDER_IMAGE=lambdacord-lambda-builder:x86_64 ;;
  aarch64|arm64) ;;
  *) echo 'Unsupported Docker architecture' >&2; exit 1 ;;
esac
cd "/opt/$TREE_NAME"
if [ -d /var/lib/docker/lambdacord-ci-cache ]; then
  cp -a /var/lib/docker/lambdacord-ci-cache packaged-lambdas
fi
scripts/ci-local.sh "$@"
ENTRY
python3 "${ROOT}/scripts/lib/ci_archive.py" "${ROOT}" "${TEMP_DIR}/tree.tar" "$@" > "${TEMP_DIR}/arguments"
CI_ARGS=()
while IFS= read -r -d '' argument; do CI_ARGS+=("${argument}"); done < "${TEMP_DIR}/arguments"
existing="$(docker ps -aq --filter name=^/lambdacord-ci$)"
if [[ -n "${existing}" ]]; then
  state="$(docker inspect --format '{{.State.Status}}' "${existing}")"
  if [[ "${state}" != exited && "${state}" != dead ]]; then
    echo "Container lambdacord-ci is ${state}; wait for its run or remove it with docker rm -f lambdacord-ci." >&2
    exit 1
  fi
  docker rm "${existing}" >/dev/null
  echo 'Removed stopped container lambdacord-ci.'
fi
ENV_ARGS=()
for variable in CI_SCENARIO_JOBS LAMBDA_BUILD_JOBS STATIC_CHECK_JOBS; do
  if [[ -n "${!variable:-}" ]]; then ENV_ARGS+=(-e "${variable}=${!variable}"); fi
done
CONTAINER="$(docker create --name lambdacord-ci -e "TREE_NAME=${TREE_NAME}" --privileged --volume lambdacord-dind:/var/lib/docker ${ENV_ARGS[@]+"${ENV_ARGS[@]}"} --entrypoint /bin/sh docker:27-dind /opt/entrypoint.sh ${CI_ARGS[@]+"${CI_ARGS[@]}"})"
docker cp "${TEMP_DIR}/entrypoint.sh" "${CONTAINER}:/opt/entrypoint.sh"
docker cp - "${CONTAINER}:/opt" < "${TEMP_DIR}/tree.tar"
docker start "${CONTAINER}" >/dev/null
docker logs -f "${CONTAINER}" &
LOG_PID=$!
wait "${LOG_PID}" || true
STATUS="$(docker wait "${CONTAINER}")"
# Freeing the shared name at once keeps a later run from removing this container while reports are copied.
if ! docker rename "${CONTAINER}" "lambdacord-ci-done-$$-${RANDOM}" >/dev/null; then
  echo 'Warning: could not rename the finished lambdacord-ci container.' >&2
fi
FULL_RUN=1
NIGHTLY=0
STATIC_STAGE=0
SCENARIO_STAGE=0
PLAN_STAGE=0
stage_next=0
for argument in ${CI_ARGS[@]+"${CI_ARGS[@]}"}; do
  if [[ "${stage_next}" == 1 ]]; then
    [[ "${argument}" == plan ]] && PLAN_STAGE=1
    [[ "${argument}" == static ]] && STATIC_STAGE=1
    [[ "${argument}" == scenarios ]] && SCENARIO_STAGE=1
    stage_next=0
    continue
  fi
  case "${argument}" in
    --stage) FULL_RUN=0; stage_next=1 ;;
    --stage=*) FULL_RUN=0; [[ "${argument}" == --stage=plan ]] && PLAN_STAGE=1; [[ "${argument}" == --stage=static ]] && STATIC_STAGE=1; [[ "${argument}" == --stage=scenarios ]] && SCENARIO_STAGE=1 ;;
    --nightly) NIGHTLY=1 ;;
  esac
done
mkdir -p "${ROOT}/packaged-lambdas"
STAGE_DIR="$(mktemp -d "${ROOT}/packaged-lambdas/.ci-remote.XXXXXX")"
if [[ "${FULL_RUN}" == 1 || "${STATIC_STAGE}" == 1 ]]; then
  mkdir -p "${STAGE_DIR}/analysis" "${ROOT}/packaged-lambdas/analysis"
  if ! docker cp "${CONTAINER}:/opt/${TREE_NAME}/packaged-lambdas/analysis/." "${STAGE_DIR}/analysis/"; then
    echo 'Warning: could not copy analysis reports.' >&2
    STATUS=1
  elif [[ "${NIGHTLY}" == 1 && "${STATUS}" == 0 ]]; then
    if ! swap_in "${STAGE_DIR}/analysis" "${ROOT}/packaged-lambdas/analysis"; then
      echo 'Warning: could not replace local analysis reports.' >&2
      STATUS=1
    fi
  else
    cp -R "${STAGE_DIR}/analysis/." "${ROOT}/packaged-lambdas/analysis/"
  fi
fi
if [[ "${NIGHTLY}" == 1 && ( "${FULL_RUN}" == 1 || "${SCENARIO_STAGE}" == 1 ) ]]; then
  mkdir -p "${STAGE_DIR}/coverage" "${ROOT}/packaged-lambdas/coverage"
  if ! docker cp "${CONTAINER}:/opt/${TREE_NAME}/packaged-lambdas/coverage/report" "${STAGE_DIR}/coverage/"; then
    echo 'Warning: could not copy coverage report.' >&2
    STATUS=1
  elif ! swap_in "${STAGE_DIR}/coverage/report" "${ROOT}/packaged-lambdas/coverage/report"; then
    echo 'Warning: could not replace the local coverage report.' >&2
    STATUS=1
  fi
fi
if [[ "${FULL_RUN}" == 1 || "${PLAN_STAGE}" == 1 ]]; then
  if ! docker cp "${CONTAINER}:/opt/${TREE_NAME}/packaged-lambdas/ci-plan.json" "${STAGE_DIR}/ci-plan.json" \
    || ! mv "${STAGE_DIR}/ci-plan.json" "${ROOT}/packaged-lambdas/ci-plan.json"; then
    echo 'Warning: could not copy CI plan.' >&2
    STATUS=1
  fi
fi
exit "${STATUS}"
