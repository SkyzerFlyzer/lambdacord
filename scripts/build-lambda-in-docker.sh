#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  build-lambda-in-docker.sh [--mode build|checks|deps|coverage] <lambda-src>...

Modes:
  build   Build, llvm-strip, and zip the Lambda bootstrap.
  checks  Run clang-tidy, clang-check, and cppcheck.
  coverage  Build an instrumented, unstripped Lambda package.
  deps    Generate include dependencies for the selected Lambdas.
EOF
}

MODE="build"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mode)
      MODE="${2:-}"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      break
      ;;
  esac
done

if [[ "${MODE}" == "deps" && $# -gt 1 ]]; then
  pids=()
  result=0
  for source_dir in "$@"; do
    LAMBDA_PACKAGE_NAME= "$0" --mode deps "${source_dir}" &
    pids+=("$!")
    if [[ ${#pids[@]} -ge 3 ]]; then
      wait "${pids[0]}" || result=1
      pids=("${pids[@]:1}")
    fi
  done
  for pid in ${pids[@]+"${pids[@]}"}; do
    wait "${pid}" || result=1
  done
  exit "${result}"
fi

SRC_DIR="${1:-/lambda-src}"

if [[ ! -d "${SRC_DIR}" ]]; then
  echo "Source directory does not exist: ${SRC_DIR}" >&2
  exit 1
fi

if [[ "${MODE}" != "build" && "${MODE}" != "checks" && "${MODE}" != "deps" && "${MODE}" != "coverage" ]]; then
  echo "Unsupported mode: ${MODE}" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAMBDA_NAME="$(basename "${SRC_DIR}")"
LAMBDA_PACKAGE_NAME="${LAMBDA_PACKAGE_NAME:-${LAMBDA_NAME}}"
if [[ "${SRC_DIR}" == /workspace/modules/nitrado-core/lambdas/oauth-* ||
      "${SRC_DIR}" == /workspace/modules/nitrado-core/lambdas/token-refresher ]]; then
  LAMBDA_PACKAGE_NAME="nitrado-${LAMBDA_NAME}"
fi
BUILD_ROOT="${SRC_DIR}/.lambda-build"
DIST_DIR="${SRC_DIR}/dist"
if [[ "${MODE}" == "coverage" ]]; then
  PACKAGED_LAMBDAS_DIR="${PACKAGED_LAMBDAS_DIR:-/workspace/packaged-lambdas}/coverage"
else
  PACKAGED_LAMBDAS_DIR="${PACKAGED_LAMBDAS_DIR:-${DIST_DIR}}"
fi
ARCHIVE_PATH="${PACKAGED_LAMBDAS_DIR}/${LAMBDA_PACKAGE_NAME}.zip"
TEMP_BOOTSTRAP_PATH="${BUILD_ROOT}/bootstrap"
BUILD_DIR="${BUILD_ROOT}/build"

find_llvm_tool() {
  local tool_name="$1"
  local tool_path

  for tool_path in "${tool_name}-20" "${tool_name}"; do
    if command -v "${tool_path}" >/dev/null 2>&1; then
      command -v "${tool_path}"
      return 0
    fi
  done

  echo "Unable to locate ${tool_name} or ${tool_name}-20 in PATH." >&2
  exit 1
}

SOURCE_FILES=()
while IFS= read -r source_file; do
  [[ -n "${source_file}" ]] && SOURCE_FILES+=("${source_file}")
done < <(
  find "${SRC_DIR}" -type f \( -name '*.cpp' -o -name '*.cc' -o -name '*.cxx' \) \
    ! -path "${BUILD_ROOT}/*" \
    ! -path "${DIST_DIR}/*" \
    | sort
)

if [[ ${#SOURCE_FILES[@]} -eq 0 ]]; then
  echo "No C++ source files found in ${SRC_DIR}" >&2
  exit 1
fi

cleanup() {
  rm -rf "${BUILD_ROOT}"
}

trap cleanup EXIT

generate_cmake() {
  local cmake_file="${BUILD_ROOT}/CMakeLists.txt"
  mkdir -p "${BUILD_ROOT}" "${PACKAGED_LAMBDAS_DIR}"

  {
    cat <<EOF
cmake_minimum_required(VERSION 3.20)
project(${LAMBDA_NAME} LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_CXX_FLAGS_RELEASE "-Os -DNDEBUG")
set(CMAKE_EXE_LINKER_FLAGS_RELEASE "-static -Wl,--gc-sections")
set(CMAKE_FIND_LIBRARY_SUFFIXES ".a")
set(BUILD_SHARED_LIBS OFF)
set(CURL_USE_STATIC_LIBS ON)
set(OPENSSL_USE_STATIC_LIBS ON)

find_package(aws-lambda-runtime REQUIRED)
find_package(AWSSDK REQUIRED COMPONENTS lambda dynamodb ssm)
find_package(OpenSSL REQUIRED)
find_package(ZLIB REQUIRED)
find_package(PkgConfig REQUIRED)
pkg_check_modules(CURL REQUIRED IMPORTED_TARGET libcurl)
pkg_check_modules(SODIUM REQUIRED IMPORTED_TARGET libsodium)
find_path(MARIADB_INCLUDE_DIR mysql.h PATHS /opt/lambda-static/include/mysql NO_DEFAULT_PATH)
find_library(MARIADB_LIBRARY NAMES mariadbclient PATHS /opt/lambda-static/lib64 NO_DEFAULT_PATH)
find_package(nlohmann_json 3.12.0 REQUIRED)

add_executable(${LAMBDA_NAME}
EOF

    local source_file escaped_source_file
    for source_file in ${SOURCE_FILES[@]+"${SOURCE_FILES[@]}"}; do
      escaped_source_file="${source_file//\"/\\\"}"
      printf "    \"%s\"\n" "${escaped_source_file}"
    done

    cat <<EOF
)

target_include_directories(${LAMBDA_NAME} PRIVATE
    "${SRC_DIR}"
    "${SRC_DIR}/include"
    "/workspace/src/include"
)

target_compile_definitions(${LAMBDA_NAME} PRIVATE
    CURL_STATICLIB
)

target_compile_options(${LAMBDA_NAME} PRIVATE
    -Wall
    -Wextra
    -Wpedantic
    $<$<NOT:$<STREQUAL:${MODE},coverage>>:-Werror>
    -ffunction-sections
    -fdata-sections
    \$<$<CONFIG:Release>:-flto=auto>
    \$<$<CONFIG:Debug>:-O0 -g -fno-omit-frame-pointer>
)

target_link_options(${LAMBDA_NAME} PRIVATE
    -static
    -Wl,--gc-sections
    \$<$<CONFIG:Release>:-flto=auto>
)

target_link_libraries(${LAMBDA_NAME} PRIVATE
    AWS::aws-lambda-runtime
    \${AWSSDK_LINK_LIBRARIES}
    nlohmann_json::nlohmann_json
    PkgConfig::CURL
    OpenSSL::SSL
    OpenSSL::Crypto
    ZLIB::ZLIB
    PkgConfig::SODIUM
)

# TODO: Avoid hard-coded module paths in framework build scripts.
if("${SRC_DIR}" MATCHES "/modules/fivem/")
  if(NOT MARIADB_INCLUDE_DIR OR NOT MARIADB_LIBRARY)
    message(FATAL_ERROR "FiveM Lambdas require the static MariaDB Connector/C builder dependency")
  endif()
  message(STATUS "FiveM MariaDB Connector/C enabled")
  target_compile_definitions(${LAMBDA_NAME} PRIVATE FIVEM_WITH_MYSQL)
  target_include_directories(${LAMBDA_NAME} PRIVATE \${MARIADB_INCLUDE_DIR})
  target_link_libraries(${LAMBDA_NAME} PRIVATE \${MARIADB_LIBRARY} dl m)
endif()
EOF
  } > "${cmake_file}"
}

configure_build() {
  local build_type="$1"
  local extra_cxx_flags="${2:-}"
  local extra_exe_linker_flags="${3:-}"

  rm -rf "${BUILD_DIR}"

  local compiler=g++
  if [[ "${MODE}" == "coverage" ]]; then compiler=clang++-20; fi
  cmake -S "${BUILD_ROOT}" -B "${BUILD_DIR}" \
    -DCMAKE_CXX_COMPILER="${compiler}" \
    -DCMAKE_BUILD_TYPE="${build_type}" \
    -DCMAKE_EXPORT_COMPILE_COMMANDS=ON \
    -DCMAKE_PREFIX_PATH="/opt/lambda-static;/opt/lambda-install" \
    -DOPENSSL_ROOT_DIR=/opt/lambda-static \
    -DCURL_USE_STATIC_LIBS=ON \
    -DCMAKE_CXX_FLAGS="${extra_cxx_flags}" \
    -DCMAKE_EXE_LINKER_FLAGS="${extra_exe_linker_flags}"
}

build_target() {
  cmake --build "${BUILD_DIR}" --parallel
}

binary_path() {
  printf '%s\n' "${BUILD_DIR}/${LAMBDA_NAME}"
}

run_build_mode() {
  local llvm_strip
  local bin_path

  generate_cmake
  if [[ "${MODE}" == "coverage" ]]; then
    configure_build "Debug" "--gcc-install-dir=$(dirname "$(g++ -print-file-name=libstdc++.a)") -O0 -g -fprofile-instr-generate -fcoverage-mapping -mllvm -runtime-counter-relocation" "-fprofile-instr-generate"
  else
    configure_build "Release"
  fi
  build_target

  bin_path="$(binary_path)"
  if [[ ! -f "${bin_path}" ]]; then
    echo "Expected binary was not produced: ${bin_path}" >&2
    exit 1
  fi

  if [[ "${MODE}" != "coverage" ]]; then
    llvm_strip="$(find_llvm_tool llvm-strip)"
    "${llvm_strip}" --strip-all "${bin_path}"
  fi
  cp "${bin_path}" "${TEMP_BOOTSTRAP_PATH}"
  chmod 755 "${TEMP_BOOTSTRAP_PATH}"
  touch -t 198001010000 "${TEMP_BOOTSTRAP_PATH}"

  (
    cd "${BUILD_ROOT}"
    rm -f "${ARCHIVE_PATH}"
    zip -X -q -9 "${ARCHIVE_PATH}" bootstrap
  )

  echo "Created ${ARCHIVE_PATH}"
}

run_checks_mode() {
  local compile_commands="${BUILD_DIR}/compile_commands.json"

  generate_cmake
  configure_build "Release"

  if [[ ! -f "${compile_commands}" ]]; then
    echo "compile_commands.json was not generated." >&2
    exit 1
  fi

  python3 /workspace/scripts/static/run-checks.py "${BUILD_DIR}" "${LAMBDA_PACKAGE_NAME}" "${SRC_DIR}" ${SOURCE_FILES[@]+"${SOURCE_FILES[@]}"}
}

case "${MODE}" in
  deps)
    generate_cmake
    configure_build "Release"
    mkdir -p "${PACKAGED_LAMBDAS_DIR}/deps"
    python3 /workspace/scripts/lib/write-lambda-deps.py "${BUILD_DIR}/compile_commands.json" "${PACKAGED_LAMBDAS_DIR}/deps/${LAMBDA_PACKAGE_NAME}.json"
    ;;
  build|coverage)
    run_build_mode
    ;;
  checks)
    run_checks_mode
    ;;
esac
