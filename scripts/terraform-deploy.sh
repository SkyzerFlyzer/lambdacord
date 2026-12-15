#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage:
  scripts/terraform-deploy.sh [plan|apply|validate|init|output] [--module-path <path>]... [--skip-build] [--auto-approve] [-- <terraform args>]

Examples:
  scripts/terraform-deploy.sh plan
  scripts/terraform-deploy.sh apply
  scripts/terraform-deploy.sh apply --module-path modules/nitrado-core --module-path modules/ark-survival-ascended
  scripts/terraform-deploy.sh apply --auto-approve
  scripts/terraform-deploy.sh plan --skip-build -- -var-file=my.tfvars

The script:
  1. regenerates root Terraform module wiring from installed modules, or only
     the repeatable --module-path selection
  2. optionally builds the framework and selected module Lambda zip artifacts
  3. runs Terraform from infra/terraform

WARNING: a selected deployment makes the selected paths the complete desired
module set. Modules omitted from an existing Terraform state may be planned for
destruction. Review the plan before applying.
USAGE
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
TERRAFORM_DIR="${REPO_ROOT}/infra/terraform"

ACTION="plan"
SKIP_BUILD=0
AUTO_APPROVE=0
ACCEPT_CHARGES=0
TERRAFORM_ARGS=()
MODULE_PATHS=()

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

if [[ $# -gt 0 && "${1:-}" != --* ]]; then
  ACTION="$1"
  shift
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --skip-build)
      SKIP_BUILD=1
      shift
      ;;
    --auto-approve)
      AUTO_APPROVE=1
      shift
      ;;
    --i-accept-charges)
      ACCEPT_CHARGES=1
      shift
      ;;
    --module-path)
      if [[ -z "${2:-}" ]]; then
        echo "--module-path requires a value" >&2
        exit 1
      fi
      MODULE_PATHS+=("$2")
      shift 2
      ;;
    --)
      shift
      TERRAFORM_ARGS+=("$@")
      break
      ;;
    *)
      TERRAFORM_ARGS+=("$1")
      shift
      ;;
  esac
done

case "${ACTION}" in
  init|validate|plan|apply|output)
    ;;
  *)
    echo "Unsupported action: ${ACTION}" >&2
    usage >&2
    exit 1
    ;;
esac

run_terraform() {
  if ((${#TERRAFORM_ARGS[@]})); then
    terraform -chdir="${TERRAFORM_DIR}" "$@" "${TERRAFORM_ARGS[@]}"
  else
    terraform -chdir="${TERRAFORM_DIR}" "$@"
  fi
}

MODULE_ARGS=()
for module_path in ${MODULE_PATHS[@]+"${MODULE_PATHS[@]}"}; do
  MODULE_ARGS+=(--module-path "${module_path}")
done

if ((${#MODULE_PATHS[@]})); then
  echo "Selected module paths define the complete Terraform module set; omitted modules may be destroyed." >&2
fi

python3 "${REPO_ROOT}/scripts/generate-terraform-modules.py" ${MODULE_ARGS[@]+"${MODULE_ARGS[@]}"}
terraform -chdir="${TERRAFORM_DIR}" fmt -recursive

if [[ "${ACTION}" == "output" ]]; then
  run_terraform output
  exit 0
fi

if [[ "${ACTION}" != "init" && "${SKIP_BUILD}" != "1" ]]; then
  "${REPO_ROOT}/scripts/build-all-lambdas.sh" ${MODULE_ARGS[@]+"${MODULE_ARGS[@]}"}
fi

terraform -chdir="${TERRAFORM_DIR}" init

case "${ACTION}" in
  init)
    ;;
  validate)
    run_terraform validate
    ;;
  plan)
    terraform -chdir="${TERRAFORM_DIR}" validate
    run_terraform plan
    ;;
  apply)
    terraform -chdir="${TERRAFORM_DIR}" validate
    PLAN_DIR="$(mktemp -d)"
    trap 'rm -rf "$PLAN_DIR"' EXIT
    terraform -chdir="${TERRAFORM_DIR}" plan -input=false -out="$PLAN_DIR/deploy.tfplan" ${TERRAFORM_ARGS[@]+"${TERRAFORM_ARGS[@]}"}
    terraform -chdir="${TERRAFORM_DIR}" show -json "$PLAN_DIR/deploy.tfplan" > "$PLAN_DIR/plan.json"
    python3 "${REPO_ROOT}/scripts/lib/free_tier_checks.py" billing "$PLAN_DIR/plan.json" >&2
    if [[ "$ACCEPT_CHARGES" != "1" ]]; then
      if ! "${REPO_ROOT}/scripts/check-free-tier.sh" --static --plan-json "$PLAN_DIR/plan.json"; then
        echo "Free-tier plan check failed; use --i-accept-charges to override." >&2
        exit 1
      fi
    fi
    terraform -chdir="${TERRAFORM_DIR}" show -no-color "$PLAN_DIR/deploy.tfplan" | tail -n 40
    if [[ "$AUTO_APPROVE" != "1" ]]; then
      printf 'Apply this plan? [yes/N] '
      IFS= read -r answer || answer=""
      [[ "$answer" == "yes" ]] || exit 1
    fi
    terraform -chdir="${TERRAFORM_DIR}" apply -input=false "$PLAN_DIR/deploy.tfplan"
    ;;
esac
