#!/usr/bin/env python3

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from discord_modules import ModuleError, route_map  # noqa: E402


def _main(argv=None):
    parser = argparse.ArgumentParser(description="Print a merged module route map as JSON.")
    parser.add_argument(
        "kind",
        choices=["commands", "components", "modals", "autocomplete", "user_commands", "message_commands"],
        help="Route kind to merge from modules/*/module.manifest.json.",
    )
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    print(json.dumps(route_map(repo_root, args.kind), separators=(",", ":")))
    return 0


def main(argv=None):
    try:
        return _main(argv)
    except ModuleError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
