import json
import re
import sys
import unicodedata
from pathlib import Path


class ModuleError(RuntimeError):
    pass


# Locale keys must be recognised by Discord.
DISCORD_LOCALES = frozenset(
    {
        "id", "da", "de", "en-GB", "en-US", "es-ES", "es-419", "fr", "hr", "it",
        "lt", "hu", "nl", "no", "pl", "pt-BR", "ro", "fi", "sv-SE", "vi", "tr",
        "cs", "el", "bg", "ru", "uk", "hi", "th", "zh-CN", "ja", "zh-TW", "ko",
    }
)

# Discord application command types.
_CMD_CHAT_INPUT = 1
_CMD_USER = 2
_CMD_MESSAGE = 3

# Discord application command option types that introduce another nesting level.
_OPT_SUBCOMMAND = 1
_OPT_SUBCOMMAND_GROUP = 2

# Reject unsupported option types before Discord rejects the bulk overwrite.
_OPTION_TYPES = frozenset(range(1, 12))

# Context menu routes use the same manifest validation as other routes.
ROUTE_KINDS = (
    "commands",
    "components",
    "modals",
    "autocomplete",
    "user_commands",
    "message_commands",
)
LAMBDA_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# Modal and autocomplete routers cannot invoke non-mechanical targets.
MAPLESS_ROUTE_KINDS = ("modals", "autocomplete")


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ModuleError(f"module file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ModuleError(f"invalid JSON in {path}: {exc}") from exc


def _selected_manifest_paths(repo_root: Path, module_paths=None):
    """Resolve module selections relative to the repository root."""
    repo_root = repo_root.resolve()
    if module_paths is None:
        modules_root = repo_root / "modules"
        if not modules_root.exists():
            return []
        return sorted(modules_root.glob("*/module.manifest.json"))

    manifest_paths = set()
    for raw_path in module_paths:
        path = Path(raw_path)
        if not path.is_absolute():
            path = repo_root / path
        path = path.resolve()
        manifest_path = path if path.name == "module.manifest.json" else path / "module.manifest.json"

        try:
            manifest_path.relative_to(repo_root)
        except ValueError as exc:
            raise ModuleError(f"module path must be inside the repository: {raw_path}") from exc
        if not manifest_path.is_file():
            raise ModuleError(f"module manifest not found for path: {raw_path}")
        manifest_paths.add(manifest_path)

    return sorted(manifest_paths)


def discover_modules(repo_root: Path, module_paths=None):
    """Discover all installed modules or only an explicit path selection."""
    repo_root = repo_root.resolve()

    modules = []
    for manifest_path in _selected_manifest_paths(repo_root, module_paths):
        manifest = read_json(manifest_path)
        module_dir = manifest_path.parent
        name = manifest.get("name")
        if not isinstance(name, str) or not name:
            raise ModuleError(f"{manifest_path} must include a non-empty string name")
        modules.append({"dir": module_dir, "manifest_path": manifest_path, "manifest": manifest})
    return modules


def module_commands(module):
    manifest = module["manifest"]
    commands_file = manifest.get("commands")
    if not isinstance(commands_file, str) or not commands_file:
        raise ModuleError(f"{module['manifest_path']} must include a commands file")
    commands = read_json(module["dir"] / commands_file)
    if not isinstance(commands, list):
        raise ModuleError(f"{module['dir'] / commands_file} must contain a JSON array")
    return commands


def all_module_commands(repo_root: Path, module_paths=None):
    """Merge command schemas from all installed or explicitly selected modules."""
    commands = []
    for module in discover_modules(repo_root, module_paths):
        commands.extend(module_commands(module))
    return commands


def lambda_dirs(repo_root: Path, module_paths=None):
    dirs = [
        repo_root / "src" / "lambdas" / "discord-interactions",
        repo_root / "src" / "lambdas" / "discord-application-command-handler",
        repo_root / "src" / "lambdas" / "discord-message-component-handler",
        repo_root / "src" / "lambdas" / "discord-modal-handler",
        repo_root / "src" / "lambdas" / "discord-autocomplete-handler",
    ]

    for module in discover_modules(repo_root, module_paths):
        manifest = module["manifest"]
        for rel in manifest.get("lambdas", []):
            if not isinstance(rel, str) or not rel:
                raise ModuleError(f"{module['manifest_path']} contains an invalid lambda path")
            dirs.append(module["dir"] / rel)
    return dirs


def route_map(repo_root: Path, route_kind: str):
    """Merge manifest routes and normalize their target names."""
    routes = {}
    for module in discover_modules(repo_root):
        mapping = module["manifest"].get("routes", {}).get(route_kind, {})
        if not isinstance(mapping, dict):
            raise ModuleError(f"{module['manifest_path']} routes.{route_kind} must be an object")
        for route, function_name in mapping.items():
            if route in routes:
                raise ModuleError(f"duplicate {route_kind} route: {route}")
            target = _route_target_name(function_name)
            routes[route] = target if target is not None else function_name
    return routes


# Match command paths and context menu names exactly as ingress receives them.
EPHEMERAL_DEFER_KINDS = ("commands", "user_commands", "message_commands", "modals")


def ephemeral_defer_routes(manifests, kinds=("commands", "user_commands", "message_commands")):
    """Collect sorted, unique ephemeral-defer route keys for the requested kinds."""
    paths = set()
    for manifest in manifests:
        if not isinstance(manifest, dict):
            continue
        routes = manifest.get("routes", {})
        if not isinstance(routes, dict):
            continue
        for kind in kinds:
            mapping = routes.get(kind, {})
            if not isinstance(mapping, dict):
                continue
            for route, value in mapping.items():
                if not isinstance(route, str) or not route:
                    continue
                if isinstance(value, dict) and value.get("ephemeral_defer") is True:
                    paths.add(route)
    return sorted(paths)


SYNC_RESPONSE_KINDS = ("commands", "components")


def sync_response_routes(manifests):
    """Sorted unique sync routes, prefixed by kind because a command and a component may share a key."""
    return sorted({
        f"{kind}:{route}"
        for manifest in manifests
        for kind in SYNC_RESPONSE_KINDS
        for route, value in manifest.get("routes", {}).get(kind, {}).items()
        if isinstance(value, dict) and value.get("respond") == "sync"
    })


# Validate schemas before Discord can reject a bulk overwrite.


def _is_name_char(ch: str) -> bool:
    # Approximate Discord name properties without a third-party regex dependency.
    if ch in ("-", "_"):
        return True
    if unicodedata.category(ch)[0] in ("L", "N"):
        return True
    # Approximate script properties by Unicode blocks because the standard library lacks them.
    cp = ord(ch)
    if 0x0900 <= cp <= 0x097F or 0x0E00 <= cp <= 0x0E7F:
        return True
    return False


def _chat_name_ok(name) -> bool:
    if not isinstance(name, str) or not (1 <= len(name) <= 32):
        return False
    return all(_is_name_char(ch) for ch in name)


def _length_ok(value, lo: int, hi: int) -> bool:
    return isinstance(value, str) and lo <= len(value) <= hi


def _check_localizations(loc, field: str, lo: int, hi: int, subject: str, problems):
    if loc is None:
        return
    if not isinstance(loc, dict):
        problems.append(f"{subject} {field} must be an object")
        return
    for locale, value in loc.items():
        if locale not in DISCORD_LOCALES:
            problems.append(f"{subject} {field} has unknown locale {locale!r}")
        # A non-string value would otherwise skip the length check silently and
        # be rejected only by Discord's bulk overwrite.
        if not isinstance(value, str):
            problems.append(f"{subject} {field}[{locale!r}] must be a string")
        elif not (lo <= len(value) <= hi):
            problems.append(
                f"{subject} {field}[{locale!r}] must be {lo}-{hi} characters"
            )


# Option types that support a static choices list, mapped to the Python type its
# choice `value` must have (STRING=3 -> str, INTEGER=4 -> int, NUMBER=10 -> float).
_CHOICE_VALUE_TYPE_NAME = {3: "STRING", 4: "INTEGER", 10: "NUMBER"}


def _choice_value_type_ok(otype, value) -> bool:
    if otype == 3:
        return isinstance(value, str)
    if otype == 4:
        return isinstance(value, int) and not isinstance(value, bool)
    if otype == 10:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    # Other option types do not carry choices; leave value typing unchecked.
    return True


def _check_choices(option, subject: str, problems):
    choices = option.get("choices")
    otype = option.get("type")

    # autocomplete and a static choices list are mutually exclusive (Discord
    # rejects declaring both on the same option).
    if choices is not None and option.get("autocomplete") is True:
        problems.append(
            f"{subject} sets both autocomplete and choices, which are mutually exclusive"
        )

    # Discord permits autocomplete only on string and numeric options.
    if option.get("autocomplete") is True and otype not in _CHOICE_VALUE_TYPE_NAME:
        problems.append(
            f"{subject} sets autocomplete on option type {otype!r}; "
            "autocomplete is only valid on STRING, INTEGER, or NUMBER options"
        )

    # Discord permits static choices only on string and numeric options.
    if choices is not None and otype not in _CHOICE_VALUE_TYPE_NAME:
        problems.append(
            f"{subject} declares choices on option type {otype!r}; "
            "choices are only valid on STRING, INTEGER, or NUMBER options"
        )

    if choices is None:
        return
    if not isinstance(choices, list):
        problems.append(f"{subject} choices must be an array")
        return
    if len(choices) == 0:
        problems.append(f"{subject} choices must not be empty when present")
        return
    if len(choices) > 25:
        problems.append(f"{subject} has {len(choices)} choices (maximum 25)")
    for choice in choices:
        if not isinstance(choice, dict):
            problems.append(f"{subject} has a choice that is not an object")
            continue
        if "name" not in choice or "value" not in choice:
            problems.append(f"{subject} each choice must include a name and value")
            continue
        # Discord requires choice names to contain between one and 100 characters.
        cname = choice.get("name")
        if not isinstance(cname, str):
            problems.append(f"{subject} choice name must be a string")
        elif len(cname) == 0:
            problems.append(f"{subject} choice name must not be empty")
        elif len(cname) > 100:
            problems.append(f"{subject} choice name {cname!r} exceeds 100 characters")
        cvalue = choice.get("value")
        if isinstance(cvalue, str) and len(cvalue) > 100:
            problems.append(f"{subject} choice value exceeds 100 characters")
        # The choice value type must match the option type (Discord enforces
        # string values on STRING options, integers on INTEGER, numbers on NUMBER).
        if otype in _CHOICE_VALUE_TYPE_NAME and not _choice_value_type_ok(otype, cvalue):
            problems.append(
                f"{subject} choice value type must match the "
                f"{_CHOICE_VALUE_TYPE_NAME[otype]} option"
            )


def _check_options(options, container_type, subject: str, problems):
    # The enclosing option type determines the allowed nesting depth.
    if options is None:
        return
    if not isinstance(options, list):
        problems.append(f"{subject} options must be an array")
        return
    if len(options) > 25:
        problems.append(f"{subject} has {len(options)} options (maximum 25)")

    # Subcommands/groups (types 1/2) and leaf options must not coexist at the
    # same level — Discord rejects a command/group that mixes them.
    level_types = [
        opt.get("type") for opt in options if isinstance(opt, dict)
    ]
    has_container = any(t in (_OPT_SUBCOMMAND, _OPT_SUBCOMMAND_GROUP) for t in level_types)
    has_leaf = any(
        isinstance(t, int)
        and not isinstance(t, bool)
        and t in _OPTION_TYPES
        and t not in (_OPT_SUBCOMMAND, _OPT_SUBCOMMAND_GROUP)
        for t in level_types
    )
    if has_container and has_leaf:
        problems.append(
            f"{subject} must not mix subcommands/groups with other options "
            "at the same level"
        )

    seen_names = set()
    seen_optional = False
    for option in options:
        if not isinstance(option, dict):
            problems.append(f"{subject} has an option that is not an object")
            continue

        oname = option.get("name")
        otype = option.get("type")
        opt_subject = f"{subject} option {oname!r}"

        # An option must declare a supported integer type; otherwise it silently
        # reads as a leaf and passes --validate-only only to fail Discord later.
        if otype is None:
            problems.append(f"{opt_subject} is missing a type")
        elif (
            not isinstance(otype, int)
            or isinstance(otype, bool)
            or otype not in _OPTION_TYPES
        ):
            problems.append(f"{opt_subject} has unsupported type {otype!r}")

        # Discord permits only subcommands inside a subcommand group.
        if (
            container_type == _OPT_SUBCOMMAND_GROUP
            and isinstance(otype, int)
            and not isinstance(otype, bool)
            and otype in _OPTION_TYPES
            and otype not in (_OPT_SUBCOMMAND, _OPT_SUBCOMMAND_GROUP)
        ):
            problems.append(
                f"{opt_subject} is inside a subcommand group, which "
                "may only contain subcommands"
            )

        if not _chat_name_ok(oname):
            problems.append(
                f"{subject} option name {oname!r} must be 1-32 characters "
                "using only letters, digits, '-' or '_'"
            )
        elif oname.lower() != oname:
            problems.append(f"{subject} option name {oname!r} must be lowercase")

        if isinstance(oname, str):
            if oname in seen_names:
                problems.append(f"{subject} has a duplicate option name {oname!r}")
            seen_names.add(oname)

        if not _length_ok(option.get("description"), 1, 100):
            problems.append(f"{opt_subject} description must be 1-100 characters")

        _check_localizations(
            option.get("name_localizations"), "name_localizations", 1, 32, opt_subject, problems
        )
        _check_localizations(
            option.get("description_localizations"),
            "description_localizations",
            1,
            100,
            opt_subject,
            problems,
        )

        if otype in (_OPT_SUBCOMMAND, _OPT_SUBCOMMAND_GROUP):
            too_deep = container_type == _OPT_SUBCOMMAND or (
                container_type == _OPT_SUBCOMMAND_GROUP and otype == _OPT_SUBCOMMAND_GROUP
            )
            if too_deep:
                problems.append(
                    f"{opt_subject} nesting too deep "
                    "(group -> subcommand is the maximum)"
                )
            _check_options(option.get("options"), otype, opt_subject, problems)
        else:
            # Require a boolean so truthy strings cannot distort required-option ordering.
            raw_required = option.get("required", False)
            if "required" in option and not isinstance(raw_required, bool):
                problems.append(
                    f"{opt_subject} required must be a boolean when present"
                )
            required = bool(raw_required)
            if required and seen_optional:
                problems.append(
                    f"{opt_subject} is required and must come before optional options"
                )
            if not required:
                seen_optional = True
            _check_choices(option, opt_subject, problems)


_COMMAND_TYPES = frozenset((_CMD_CHAT_INPUT, _CMD_USER, _CMD_MESSAGE))


def _check_command(command, module_name: str, problems):
    name = command.get("name")
    subject = f"{module_name}: command {name!r}"

    # Top-level command type: absent means CHAT_INPUT (Discord defaults to 1);
    # when present it must be an integer in {1, 2, 3}. bool is an int subclass in
    # Python, so it is rejected as a non-integer (mirrors the option-type check).
    raw_type = command.get("type")
    if raw_type is None:
        ctype = _CMD_CHAT_INPUT
    elif not isinstance(raw_type, int) or isinstance(raw_type, bool):
        problems.append(f"{subject} command type must be an integer")
        return
    elif raw_type not in _COMMAND_TYPES:
        problems.append(f"{subject} has unsupported command type {raw_type!r}")
        return
    else:
        ctype = raw_type

    if ctype in (_CMD_USER, _CMD_MESSAGE):
        # Context menu commands: 1-32 char name (mixed case + spaces allowed),
        # and Discord forbids both descriptions and options on them.
        if not isinstance(name, str) or not (1 <= len(name) <= 32):
            problems.append(f"{subject} name must be 1-32 characters")
        if command.get("description") not in (None, ""):
            problems.append(f"{subject} must not have a description")
        if command.get("options"):
            problems.append(f"{subject} must not have options")
        _check_localizations(
            command.get("name_localizations"), "name_localizations", 1, 32, subject, problems
        )
        return

    # CHAT_INPUT (type absent or 1).
    if not _chat_name_ok(name):
        problems.append(
            f"{subject} name must be 1-32 characters "
            "using only letters, digits, '-' or '_'"
        )
    elif name.lower() != name:
        problems.append(f"{subject} name must be lowercase")

    if not _length_ok(command.get("description"), 1, 100):
        problems.append(f"{subject} description must be 1-100 characters")

    perms = command.get("default_member_permissions")
    if perms is not None and not (isinstance(perms, str) and perms.isdigit()):
        problems.append(
            f"{subject} default_member_permissions must be a string of digits"
        )

    integration_types = command.get("integration_types")
    if integration_types is not None and not (
        isinstance(integration_types, list)
        and all(isinstance(v, int) and not isinstance(v, bool) and v in (0, 1) for v in integration_types)
    ):
        problems.append(f"{subject} integration_types must be a subset of {{0, 1}}")

    contexts = command.get("contexts")
    if contexts is not None and not (
        isinstance(contexts, list)
        and all(isinstance(v, int) and not isinstance(v, bool) and v in (0, 1, 2) for v in contexts)
    ):
        problems.append(f"{subject} contexts must be a subset of {{0, 1, 2}}")

    _check_localizations(
        command.get("name_localizations"), "name_localizations", 1, 32, subject, problems
    )
    _check_localizations(
        command.get("description_localizations"),
        "description_localizations",
        1,
        100,
        subject,
        problems,
    )

    _check_options(command.get("options"), None, subject, problems)


def validate_command_schema(commands, module_name: str = "module"):
    """Report Discord schema violations for aggregation with manifest errors."""
    problems = []
    if not isinstance(commands, list):
        return problems
    seen_command_keys = set()
    for command in commands:
        if not isinstance(command, dict):
            problems.append(f"{module_name}: each command must be a JSON object")
            continue
        name = command.get("name")
        if not isinstance(name, str) or not name:
            problems.append(f"{module_name}: each command must have a non-empty name")
            continue
        # Use repr so malformed unhashable command types cannot break duplicate checks.
        command_key = (name, repr(command.get("type", _CMD_CHAT_INPUT)))
        if command_key in seen_command_keys:
            problems.append(f"{module_name}: duplicate command name {name!r}")
        seen_command_keys.add(command_key)
        _check_command(command, module_name, problems)
    return problems


def _load_module_commands_optional(module):
    """Read an optional module command schema without raising for absent or invalid content."""
    manifest = module["manifest"]
    commands_file = manifest.get("commands")
    if not isinstance(commands_file, str) or not commands_file:
        return None
    path = module["dir"] / commands_file
    if not path.exists():
        return None
    try:
        commands = read_json(path)
    except ModuleError:
        return None
    return commands if isinstance(commands, list) else None


# Check naming consistency before registration and deployment.


def _route_target_name(value):
    """Extract a target Lambda name from either manifest route form."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        lam = value.get("lambda")
        if isinstance(lam, str):
            return lam
    return None


def _collect_schema_paths_and_autocompletes(commands):
    """Derive chat-input command paths and autocomplete option targets."""
    paths = set()
    autocompletes = []

    def walk(command_list, prefix):
        for command in command_list:
            if not isinstance(command, dict):
                continue
            name = command.get("name")
            if not isinstance(name, str) or not name:
                continue
            ctype = command.get("type", _CMD_CHAT_INPUT)
            current = [*prefix, name]
            options = command.get("options", [])
            if not isinstance(options, list):
                options = []
            sub_options = [
                option
                for option in options
                if isinstance(option, dict)
                and option.get("type") in (_OPT_SUBCOMMAND, _OPT_SUBCOMMAND_GROUP)
            ]

            if ctype == _CMD_CHAT_INPUT and (prefix or not sub_options):
                path = " ".join(current)
                paths.add(path)
                for option in options:
                    if not isinstance(option, dict):
                        continue
                    if option.get("type") in (_OPT_SUBCOMMAND, _OPT_SUBCOMMAND_GROUP):
                        continue
                    if option.get("autocomplete") is True:
                        oname = option.get("name")
                        if isinstance(oname, str) and oname:
                            autocompletes.append((path, oname))

            for option in options:
                if isinstance(option, dict) and option.get("type") in (
                    _OPT_SUBCOMMAND,
                    _OPT_SUBCOMMAND_GROUP,
                ):
                    walk([option], current)

    walk(commands, [])
    return paths, autocompletes


def _existing_folder_basenames(module):
    """Basenames of the module's declared Lambda folders that exist on disk."""
    module_dir = module["dir"]
    existing = set()
    for rel in module["manifest"].get("lambdas", []):
        if isinstance(rel, str) and rel and (module_dir / rel / "main.cpp").exists():
            existing.add(Path(rel).name)
    return existing


def _route_targets(mapping):
    """Return the dict of ``route -> target-name`` for a manifest route map."""
    targets = {}
    if isinstance(mapping, dict):
        for route, value in mapping.items():
            if isinstance(route, str) and route:
                targets[route] = _route_target_name(value)
    return targets


# Match the router’s ASCII-only lowercase behavior for multibyte names.
_ASCII_LOWER = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"
)


def context_menu_route_suffix(name: str) -> str:
    """Mirror the C++ ``context_menu_route_suffix``: ASCII-only lowercase +
    spaces -> '-', leaving multibyte UTF-8 bytes untouched."""
    return name.translate(_ASCII_LOWER).replace(" ", "-")


def check_route_consistency(modules):
    """Cross-check command schemas, manifest routes and Lambda folders."""
    errors = []
    warnings = []

    def _override_warning(prefix, kind, key, target, derived):
        return (
            f"{prefix} {kind} route {key!r} has a non-mechanical route target "
            f"{target!r} (mechanical derivation is {derived!r}); ensure it is "
            "deployed and IAM-granted"
        )

    def _check_mechanical_target(prefix, kind, key, target, derived, existing_folders):
        # Only mechanical targets require a matching folder.
        if target is None:
            return
        if target == derived:
            if target not in existing_folders:
                errors.append(
                    f"{prefix} {kind} route {key!r} target Lambda folder "
                    f"{target!r} does not exist in the module"
                )
        elif kind in MAPLESS_ROUTE_KINDS:
            # Modal and autocomplete routers cannot invoke non-mechanical targets.
            errors.append(
                f"{prefix} {kind} route {key!r} has a non-mechanical route "
                f"target {target!r}, but the {kind} router has no route-map "
                f"override; the target must equal the mechanical derivation "
                f"{derived!r}"
            )
        else:
            warnings.append(_override_warning(prefix, kind, key, target, derived))

    for module in modules:
        manifest = module["manifest"]
        module_name = manifest.get("name", "module")
        prefix = f"{module_name}:"

        routes = manifest.get("routes", {})
        if not isinstance(routes, dict):
            routes = {}
        existing_folders = _existing_folder_basenames(module)

        for kind in ROUTE_KINDS:
            for key, target in sorted(_route_targets(routes.get(kind, {})).items()):
                if target is None:
                    continue
                if not LAMBDA_NAME_RE.match(target):
                    errors.append(
                        f"{prefix} {kind} route {key!r} target {target!r} is not a valid Lambda function name (must match ^[A-Za-z0-9_-]{{1,64}}$)"
                    )

        # Component and modal target checks apply even without a command schema.
        for kind, name_prefix in (
            ("components", "discord-component-"),
            ("modals", "discord-modal-"),
        ):
            for key, target in sorted(_route_targets(routes.get(kind, {})).items()):
                derived = name_prefix + key
                _check_mechanical_target(
                    prefix, kind, key, target, derived, existing_folders
                )

        commands = _load_module_commands_optional(module)
        if commands is None:
            continue

        schema_paths, autocompletes = _collect_schema_paths_and_autocompletes(commands)

        command_routes = _route_targets(routes.get("commands", {}))

        # A schema without command routes may not yet be wired.
        if command_routes:
            for path in sorted(schema_paths):
                derived = "discord-cmd-" + path.replace(" ", "-")
                if path not in command_routes:
                    errors.append(
                        f"{prefix} command schema path {path!r} has no commands route entry"
                    )
                    continue
                _check_mechanical_target(
                    prefix, "commands", path, command_routes[path], derived,
                    existing_folders,
                )

            # Route -> schema (reverse).
            for path in sorted(command_routes):
                if path not in schema_paths:
                    errors.append(
                        f"{prefix} commands route {path!r} has no matching command in the schema"
                    )

        # Autocomplete options must have a matching autocomplete route, keyed by
        # the "<path> <option>" route key (mirrors the command derivation).
        autocomplete_routes = _route_targets(routes.get("autocomplete", {}))
        for path, option_name in autocompletes:
            route_key = f"{path} {option_name}"
            derived = f"discord-autocomplete-{path.replace(' ', '-')}-{option_name}"
            if route_key not in autocomplete_routes:
                errors.append(
                    f"{prefix} autocomplete option {option_name!r} on command {path!r} "
                    f"has no route entry (expected route {route_key!r} -> {derived!r})"
                )
                continue
            _check_mechanical_target(
                prefix, "autocomplete", route_key, autocomplete_routes[route_key],
                derived, existing_folders,
            )

        # Context-menu route kinds (validate if present, tolerate absent).
        for kind, kind_prefix, cmd_type in (
            ("user_commands", "discord-usercmd-", _CMD_USER),
            ("message_commands", "discord-msgcmd-", _CMD_MESSAGE),
        ):
            kind_routes = _route_targets(routes.get(kind, {}))
            if not kind_routes:
                continue
            schema_names = {
                command.get("name")
                for command in commands
                if isinstance(command, dict)
                and command.get("type") == cmd_type
                and isinstance(command.get("name"), str)
            }
            for cmd_name in sorted(schema_names):
                derived = kind_prefix + context_menu_route_suffix(cmd_name)
                if cmd_name not in kind_routes:
                    errors.append(
                        f"{prefix} {kind} schema command {cmd_name!r} has no route entry"
                    )
                    continue
                _check_mechanical_target(
                    prefix, kind, cmd_name, kind_routes[cmd_name], derived,
                    existing_folders,
                )
            for route_name in sorted(kind_routes):
                if route_name not in schema_names:
                    errors.append(
                        f"{prefix} {kind} route {route_name!r} has no matching command in the schema"
                    )

        # Warn when no route or error mapper references a Lambda folder.
        referenced = set()
        for route_kind in ROUTE_KINDS:
            referenced.update(filter(None, _route_targets(routes.get(route_kind, {})).values()))
        error_mapper = manifest.get("error_mapper", {})
        if isinstance(error_mapper, dict):
            mapper_path = error_mapper.get("path")
            if isinstance(mapper_path, str) and mapper_path:
                referenced.add(Path(mapper_path).name)

        for rel in manifest.get("lambdas", []):
            if isinstance(rel, str) and rel and Path(rel).name not in referenced:
                warnings.append(
                    f"{prefix} Lambda folder {rel!r} is not referenced by any route"
                )

    return {"errors": errors, "warnings": warnings}


def validate_module_manifests(repo_root: Path, module_paths=None):
    problems = []
    modules = discover_modules(repo_root, module_paths)
    route_owners = {}
    for module in modules:
        manifest = module["manifest"]
        module_dir = module["dir"]
        if "dynamodb" in manifest:
            budget = manifest["dynamodb"]
            if (not isinstance(budget, dict) or set(budget) != {"read_capacity", "write_capacity"}
                    or any(type(budget[k]) is not int or budget[k] < 0 for k in budget)):
                problems.append(f"{module['manifest_path']} dynamodb must have non-negative integer read_capacity and write_capacity")
        routes = manifest.get("routes", {})
        lambdas = set(manifest.get("lambdas", []))

        for rel in sorted(lambdas):
            lambda_dir = module_dir / rel
            if not (lambda_dir / "main.cpp").exists():
                problems.append(f"{manifest['name']} lambda missing main.cpp: {lambda_dir}")

        for route_kind in ROUTE_KINDS:
            mapping = routes.get(route_kind, {})
            if not isinstance(mapping, dict):
                problems.append(f"{module['manifest_path']} routes.{route_kind} must be an object")
                continue
            for route, function_name in mapping.items():
                if not isinstance(route, str) or not route:
                    problems.append(f"{module['manifest_path']} has an invalid {route_kind} route")
                else:
                    route_owners.setdefault((route_kind, route), []).append(manifest["name"])
                if isinstance(function_name, str) and function_name:
                    continue
                if isinstance(function_name, dict):
                    # Object routes require a target and permit ephemeral defer only on supported kinds.
                    target = function_name.get("lambda")
                    if not isinstance(target, str) or not target:
                        problems.append(
                            f"{module['manifest_path']} route {route!r} object form "
                            'must include a non-empty string "lambda"'
                        )
                    if "respond" in function_name:
                        if (route_kind not in SYNC_RESPONSE_KINDS
                                or function_name["respond"] != "sync"):
                            problems.append(
                                f"{module['manifest_path']} route {route!r}: respond must be "
                                '"sync" and is only legal on commands and components'
                            )
                        if "ephemeral_defer" in function_name:
                            problems.append(f"route {route!r}: respond cannot combine with ephemeral_defer")
                        if isinstance(route, str) and (
                            not route.strip() or route != route.strip() or "," in route
                            or (route_kind == "components" and ":" in route)
                        ):
                            problems.append(f"route {route!r}: respond key must be an exact CSV path or component prefix")
                    if "ephemeral_defer" in function_name:
                        if route_kind not in EPHEMERAL_DEFER_KINDS:
                            problems.append(
                                f"{module['manifest_path']} route {route!r} sets "
                                f"ephemeral_defer on routes.{route_kind} "
                                "(only command, context-menu and modal routes may opt in)"
                            )
                        elif not isinstance(function_name["ephemeral_defer"], bool):
                            problems.append(
                                f"{module['manifest_path']} route {route!r} "
                                "ephemeral_defer must be a boolean"
                            )
                        elif function_name["ephemeral_defer"] is True and (
                            isinstance(route, str) and ("," in route or (route_kind == "modals" and (":" in route or route != route.strip())))
                        ):
                            # The opted-in keys are joined into the
                            # DISCORD_EPHEMERAL_DEFER_ROUTES CSV allowlist; a comma
                            # in the key would split it into two bogus entries.
                            problems.append(
                                f"{module['manifest_path']} route {route!r} sets "
                                "ephemeral_defer but its key contains a comma or invalid modal prefix, "
                                "which breaks the DISCORD_EPHEMERAL_DEFER_ROUTES "
                                "CSV allowlist"
                            )
                    continue
                problems.append(
                    f"{module['manifest_path']} route {route!r} has an invalid function name"
                )

        error_mapper = manifest.get("error_mapper", {})
        mapper_path = error_mapper.get("path")
        if isinstance(mapper_path, str) and mapper_path:
            if not (module_dir / mapper_path / "main.cpp").exists():
                problems.append(f"{manifest['name']} error mapper missing main.cpp: {mapper_path}")

        errors_file = manifest.get("errors")
        if isinstance(errors_file, str) and errors_file:
            errors = read_json(module_dir / errors_file)
            if not isinstance(errors.get("errors"), dict):
                problems.append(f"{module_dir / errors_file} must contain an errors object")

        terraform_dir = manifest.get("terraform")
        if isinstance(terraform_dir, str) and terraform_dir:
            if not (module_dir / terraform_dir / "main.tf").exists():
                problems.append(f"{manifest['name']} terraform missing main.tf: {terraform_dir}")

        # Validate command schemas only when a declared JSON array is available.
        commands = _load_module_commands_optional(module)
        if commands is not None:
            problems.extend(validate_command_schema(commands, manifest["name"]))

    for (kind, key), owners in sorted(route_owners.items()):
        if len(owners) > 1:
            problems.append(
                f"duplicate {kind} route {key!r} declared by modules {', '.join(sorted(owners))}"
            )

    # Surface route consistency warnings without failing validation.
    consistency = check_route_consistency(modules)
    problems.extend(consistency["errors"])
    for warning in consistency["warnings"]:
        print(f"WARNING: {warning}", file=sys.stderr)

    if problems:
        raise ModuleError("; ".join(problems))
