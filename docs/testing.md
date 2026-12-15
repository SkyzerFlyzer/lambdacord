# Testing

Correctness is proven in layers, fastest first.

## Local CI

Run `scripts/ci-local.sh` before committing module changes. It explains affected work across installed repositories, checks Python tooling and the harness, builds packages, and runs all scenarios and analysis targets using content caches. Pass `--nightly` for fresh scenario coverage, a Valgrind smoke check, and fresh static analysis. Repeat `--module-path <path>` to select installed modules. Use `--base <ref>` and repeated `--module-base <module>=<ref>` options to compare each repository against a specific starting point. Worker counts use Docker CPU and memory; override them with `CI_SCENARIO_JOBS`, `LAMBDA_BUILD_JOBS`, or `STATIC_CHECK_JOBS`.

Run `LAMBDACORD_CI_DOCKER_HOST=tcp://<docker-host>:2375 scripts/ci-remote.sh --nightly` to run CI on a remote Docker host. The named Docker volume retains images and CI caches across runs, excluding the coverage report and CI plan. The remote runner archives Git-listed files, excluding a case-insensitive secrets denylist (environment files such as `.env*` and `*.env`, Terraform state, variables and `.terraform` folders, `*.pem`, `*.key`, `id_rsa*`, `id_ed25519*` and `credentials` files) and the root `prompts/` and `reports/` folders in any letter case; `scripts/affected.py` ignores the same paths, so local and remote selections match. Untracked denylisted files are dropped silently, while a tracked or staged one stops the run with an error naming it, because neither CI run would otherwise see it. The root lint stage also fails when the root repository tracks such a file. Archive entries carry owner and group 0, no user or group names and a fixed timestamp. No local commit or branch name is shipped, and no blob outside the filtered HEAD tree apart from placeholders: each repository receives its filtered HEAD as the `lambdacord-ci` branch and a merge-base commit at `refs/lambdacord-ci/base` built from the HEAD tree, with paths HEAD added removed and each path HEAD changed or deleted holding a placeholder blob that only names the path. Earlier history, base and merge-base content, staged content, stashes, reflogs, hooks, other branches and local Git configuration therefore stay local. The shipped index mirrors staged paths with placeholders, skip-worktree and assume-unchanged flags, and the local `core.filemode`, so the remote `git diff --no-renames` against the base and `git status` report the same paths as the filtered local ones. `--base` and each `--module-base` are resolved locally, so reflog and upstream forms such as `HEAD@{1}` and `@{u}` work, and the remote run receives `--base refs/lambdacord-ci/base`. Each `--module-path` is forwarded relative to the root and spelled in the letter case on disk, so absolute local paths work and never reach the remote host. These stop the run before upload: a base that names no commit or has no merge base with HEAD in a shallow clone, a selected module with neither that base nor a `main` or `origin/main` branch when the run plans (no `--stage`, or `plan` or `build`), an option missing its value, a `--module-base` without `=`, `--root-only` combined with `--module-path`, a `--module-path` outside the root or without a module manifest (even with `--base all`), a `--stage` that `scripts/ci-local.sh` does not accept, any other option or argument it does not accept, and `--help`, whose text would otherwise be read back as remote arguments. As in `scripts/affected.py`, an empty `--module-base <module>=` falls back to the default base, and modules excluded by `--root-only` or `--module-path` ship no base and ignore their overrides. Only one CI container may exist per host: a second run exits while a previous container is created or running, and removes it once it has exited; a finished run renames its container before copying reports back so a later run cannot remove it mid-copy. Each remote run first removes scenario containers left in the remote daemon by an interrupted run. Local analysis and coverage reports are swapped in only after the remote copy succeeds, with the old copy moved aside outside the staging folder while interrupts are ignored, so a failed swap restores it, or leaves it in a named `.ci-remote-previous.*` folder with a warning if the restore also fails; a failed nightly run merges fresh analysis reports instead of clearing older ones, while the coverage report is replaced whenever its copy succeeds, even after a failed run. An x86_64 run verifies behaviour, while deployed packages target arm64.

## Fast Python unit tests (pytest)

No Docker required:

```bash
python3 -m pytest tests/unit/python
```

This covers tooling through its CLI entry points against fixture repositories,
the scaffolding generator, the root Terraform module wiring derived from
installed manifests and project-rule
guards for Terraform free-tier settings and user-facing Discord message
payloads. The guard allowlist records existing violations with their owning
task IDs; a task that fixes a violation must delete its allowlist entry.
The payload guard permits an empty `content` value used to clear old text beside
an embed, including when the embed initializer spans multiple lines.

## Lambda scenarios

Pass `--coverage` to build or reuse instrumented packages, rerun the selected scenarios,
and generate `packaged-lambdas/coverage/report/zero-hit.md`. The report lists
zero-hit functions and never-instantiated function templates; zero-hit entries
are combined across each started Lambda binary so a shared function reached by
any binary is counted as executed. Zero-hit entries
may be excluded in `tests/scenarios/coverage-allowlist.json` by mapping
`path:demangled function` to a one-sentence reason. A module keeps its own list in its
`tests/scenarios/coverage-allowlist.json`, with paths relative to the module. An entry fails the report as stale when its function ran in a started binary; entries for functions absent from every started binary fail only on a full run of all scenarios and installed modules.
Coverage packages are separate from deployable packages.

Build the Lambda packages and run the JSON scenarios with Docker:

```bash
scripts/build-all-lambdas.sh
python3 tests/scenarios/run.py -j 4
python3 -m pytest tests/scenarios/harness_test.py
```

The runner sends events through the Lambda Runtime Interface Emulator. It
records outbound requests against explicit mock rules and uses DynamoDB
Local for table operations. The format, service rules, and filters are
documented in `tests/scenarios/README.md`.
Scenarios can assert the elapsed time of an invocation in milliseconds.
The RCON mock uses Docker's IPv4 host gateway so workers that require numeric
addresses can connect to it.

## Framework scenarios

Run the framework scenarios after building the deployed Lambda packages:

```bash
scripts/build-all-lambdas.sh
scripts/test-local-discord-lambdas.sh --scenario 'root/framework/*' -j 4
```

Fixture Lambdas in `tests/local/discord/fixtures/` are built on demand and are
never deployed. The scenarios exercise synchronous ingress and forms, router
errors, REST retries and followups, and durable completion markers. The runner
reuses warm containers within a scenario. Lambda packages and passed scenarios are cached under `packaged-lambdas/` using their inputs; use `--rebuild` to force package builds and `--rerun` to rerun scenarios. Run `scripts/affected.py --base <ref>` to inspect affected targets and their reasons across installed repositories.

## Mock server API

Scenario `mocks` define ordered service, method, and path rules. Requests that
match no rule fail the scenario. Rules can return sequences or faults, forward
Lambda invocations to real local containers, and proxy DynamoDB operations to
DynamoDB Local. Assertions inspect recorded requests, responses, and table
state. The runner removes each scenario's local tables after its containers stop,
including on failure. The runner labels its Docker containers, removes its own on exit or interruption, and sweeps containers from the same host and PID namespace when the owning process has exited or its start time has changed. HTTP and RCON mocks use Docker's IPv4 host gateway and, like the TLS mocks, listen with a 128-connection backlog, so connection bursts under parallel load queue instead of being dropped.
See `tests/scenarios/README.md` for the complete format.
The scaffold scenario generates and builds each handler kind in a temporary module and runs it through RIE. Scenario steps can wait on the real clock with `delay_s`.

Scenario events can use `{{iso:now+1800}}` for relative EventBridge timestamps. Signed ingress events can use `{{fresh:now-300}}` to resolve a timestamp immediately before signing.
Later steps can copy a value from an earlier outbound request using `$request`, such as the confirmation ID from a Discord follow-up.
A crash step with `"restart": "stop"` advances to the next step without replaying
the killed invocation.

## Static checks and the pre-commit hook

Install the versioned pre-commit hook:

```bash
scripts/install-git-hooks.sh
```

The hook runs `scripts/pre-commit-static-checks.sh` for affected Lambda targets.
Clang diagnostics report compiler warnings.
The core analyzer checks general program correctness.
The C++ analyzer checks C++-specific defects.
The Unix analyzer checks Unix API use.
`bugprone-unchecked-optional-access` flags unchecked optional access.
`bugprone-use-after-move` flags use of moved-from objects.
`bugprone-dangling-handle` flags handles that outlive their referents.
`bugprone-stringview-nullptr` flags string views constructed from null pointers.
`bugprone-string-constructor` flags suspicious string constructor arguments.
Cppcheck scans framework and module include paths and blocks finding counts beyond the recorded baseline.
A nightly static run also fails when the union of reports has fewer findings for a file and check than the baseline allows, except when not all installed modules are selected. After running fresh static checks, regenerate the baseline from their reports with `python3 scripts/static/run-checks.py --write-baseline`. Each module's findings are kept in its own `static-baseline.json`, with paths relative to the module.
The AWS outcome matcher flags `GetResult()` in a function without an `IsSuccess()` call.
The JSON matcher flags const string-key `operator[]` reads, which must use checked access.
The C-pointer matcher flags direct use of nullable C API results in strings or stream insertion.
Pass `--all` to analyze every Lambda target; normal runs reuse successful analysis keyed by Lambda inputs and the check configuration.
Set `STATIC_CHECK_JOBS` to a positive integer to override the Docker-sized analysis worker count.
It uses staged changes across installed repositories by default. Pass
`--diff-range <ref>...<ref>` (or set `STATIC_CHECKS_DIFF_RANGE`) to select
changes since the base ref and current working changes. Dependency files map
shared header changes to the Lambdas that include them. Scenario changes also
run framework scenarios under valgrind.

## Continuous Integration

Root CI runs lint, builds, all scenarios and static checks on pushes and pull requests. A scheduled run reuses current builds and runs fresh coverage, a Valgrind smoke check, and static analysis. Module repositories are checked locally with `scripts/ci-local.sh`.

Module base, scenario, step and forwarded environment names are checked against each Lambda’s Terraform environment. Harness-supplied AWS credentials and endpoints are exempt, but a base URL set by Terraform must be configured for that Lambda. Synchronous ingress and explicitly marked worker messages and modals are checked for Discord limits and seeded secrets, and unexpected forwarded Event worker failures fail the scenario. Seeded SSM SecureString reads require decryption; the Discord OAuth token exchange may carry its seeded client secret in the `client_secret` field.
