#!/usr/bin/env python3
import json
import pathlib
import shlex
import subprocess
import sys

commands = json.loads(pathlib.Path(sys.argv[1]).read_text())
paths = set()
for command in commands:
    args = shlex.split(command['command'])
    scan = []
    iterator = iter(args[1:])
    for arg in iterator:
        if arg == '-o':
            next(iterator)
        elif arg != '-c':
            scan.append(arg)
    output = subprocess.check_output(['g++', *scan, '-M'], cwd=command['directory'], text=True)
    dependencies = shlex.split(output.replace('\\\n', ' ').split(':', 1)[1])
    for dependency in dependencies:
        path = pathlib.Path(dependency).resolve()
        if path.is_relative_to('/workspace'):
            paths.add(path.relative_to('/workspace').as_posix())
pathlib.Path(sys.argv[2]).write_text(json.dumps(sorted(paths), indent=2) + '\n')
