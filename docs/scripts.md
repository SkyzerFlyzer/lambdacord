# Scripts Reference

Scripts must run under macOS `/bin/bash` 3.2; under `set -u`, expand arrays as `${ARR[@]+"${ARR[@]}"}`.

## User scripts

These are the scripts normal project users should reach for:

| Script | Purpose |
|---|---|
| `scripts/build-lambda.sh <lambda-folder>` | Build one C++ Lambda zip from a framework or module Lambda folder. |
| `scripts/build-all-lambdas.sh` | Build the framework Lambdas plus every installed module, or only modules selected with repeatable `--module-path <path>`. Use `--list` to print the Lambda paths without Docker and `--repo-root <dir>` to select a repository tree. Run this before Terraform deploys. |
| `scripts/test-local-discord-lambdas.sh` | Run Lambda scenarios against built zip artifacts; pass runner options to select cases. |
| `python3 tests/scenarios/run.py` | Run JSON Lambda scenarios against built zip artifacts. Select modules with repeatable `--module-path`, filter with `--scenario`, and set parallel workers with `-j`. |
| `scripts/generate-terraform-modules.py` | Regenerate root Terraform module wiring from installed manifests, optionally restricted by repeatable `--module-path <path>`. Use `--repo-root <dir>` to select a repository tree. |
| `scripts/terraform-deploy.sh <action>` | Regenerate module Terraform wiring, optionally build Lambdas, then run Terraform `init`, `validate`, `plan`, `apply`, or `output`. Repeat `--module-path <path>` to make those paths the complete deployed module set. |
| `scripts/check-free-tier.sh` | Read-only free-tier usage and resource checks; run before and after every apply. |
| `scripts/new-lambda.py --module <name> --kind command\|component\|modal\|autocomplete --path "..."` | Scaffold a correctly named module Lambda skeleton, wire its manifest route, and append a schema stub for command kinds. Autocomplete also takes `--option`; `--dry-run` previews without writing. |
| `scripts/register-discord-commands.py` | Merge installed module command schemas and bulk overwrite Discord application commands. Repeat `--module-path <path>` to register only selected modules. `--validate-only` checks manifests, routes, schemas, Lambda folders, and Terraform folders without calling Discord. Use `--repo-root <dir>` to select a repository tree. |
| `scripts/remove-discord-commands.py` | Clear registered Discord commands for a guild or globally (`--global`). |
| `scripts/print-module-route-map.py <kind>` | Print the merged module route map for `commands`, `components`, `modals`, `autocomplete`, `user_commands`, or `message_commands`. Use `--repo-root <dir>` to select a repository tree. |
| `scripts/install-git-hooks.sh` | Install the repository pre-commit hook locally. |

## Helper / internal scripts

Lower-level scripts used by the build system, tests, hooks, or agents:

| Script | Intended use |
|---|---|
| `scripts/build-lambda-in-docker.sh` | Internal build implementation called by `scripts/build-lambda.sh` inside the builder container. Do not call it directly. |
| `scripts/lib/discord_modules.py` | Shared Python helper for module manifest discovery, route merging, schema merging, and validation. Import from user-facing scripts instead of duplicating manifest parsing. |
| `scripts/lib/comment_rules.py` | Checks framework, module, Terraform and Dockerfile comments for sentence and task-history violations. |
| `scripts/lib/free_tier_checks.py` | Pure checks for AWS free-tier responses and Terraform plan JSON. |
| `scripts/lib/free_tier_model.py` | Free-tier usage model and scenario table. |
| `scripts/ci-local.sh` | Run local CI across installed modules; add `--nightly` for fresh scenario coverage, a Valgrind smoke check and fresh static analysis, `--base all` to select everything, repeat `--module-path <path>` to select installed modules, or use `--module-base <module>=<ref>` to choose a module base. A lone `--stage build` runs the plan stage first when no plan exists. |
| `scripts/ci-remote.sh` | Run local CI inside a container on the Docker host named by `LAMBDACORD_CI_DOCKER_HOST` with the same arguments as `scripts/ci-local.sh`; it refuses to start while a `lambdacord-ci` container exists that has not exited, renames its own container once finished so a later run cannot remove it while reports are copied, and removes leftover scenario containers from the remote daemon before running. |
| `scripts/lib/job_count.py` | Size scenario, build and analysis workers from Docker CPU and memory. |
| `scripts/ci-pipeline.py` | Implements CI pipeline stages. |
| `scripts/affected.py` | Report affected Lambdas, scenarios, analysis and fuzz targets with reasons across installed repositories, ignoring paths remote CI never receives. Pass `--base <ref>` and optional `--module-base <module>=<ref>`, or `--all` for the full catalog. |
| `scripts/lib/ci_archive.py` | Build the filtered remote CI source archive from Git file lists, with anonymous owners and fixed timestamps. Each repository ships its filtered HEAD as the `lambdacord-ci` branch and a merge base at `refs/lambdacord-ci/base` whose changed paths hold placeholders, never local history, branch names or base content. It also owns the shipped-path denylist that `scripts/affected.py` applies, refusing tracked files that match it, and the `scripts/ci-local.sh` option parser, which it applies before upload while forwarding module paths relative to the root. |
| `scripts/coverage-report.py` | Merge scenario profiles and report zero-hit functions and never-instantiated templates. |
| `scripts/static/project-checks.py`, `scripts/static/run-checks.py` | Run project matchers and aggregate static-analysis findings against the recorded baseline; use `run-checks.py --write-baseline` after a full analysis to replace it from the reports. |
| `scripts/lib/build-key.py`, `scripts/lib/write-lambda-deps.py` | Compute Lambda cache keys and compiler dependency lists. |
| `scripts/pre-commit-static-checks.sh` | Analyze Lambdas affected by staged changes or by `--diff-range <ref>...<ref>` and working changes; use `--all` for every analysis target. |
| `scripts/mock-lambda-runtime-api.py` | Local/debug helper for Lambda runtime experiments, not part of the normal deploy flow. |
| `tests/scenarios/run.py` | Run scenario files through real Lambda containers and local service mocks. |
