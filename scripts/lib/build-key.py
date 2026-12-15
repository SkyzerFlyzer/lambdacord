#!/usr/bin/env python3
import hashlib
import json
import os
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[2]
package, arch, mode = sys.argv[1:]
deps = root / 'packaged-lambdas' / 'deps' / f'{package}.json'
paths = json.loads(deps.read_text())
paths += ['docker/lambda-builder/Dockerfile', 'scripts/build-lambda.sh',
          'scripts/build-all-lambdas.sh', 'scripts/build-lambda-in-docker.sh',
          'scripts/lib/write-lambda-deps.py', 'scripts/lib/build-key.py']
hash_value = hashlib.sha256()
hash_value.update(json.dumps([arch, mode, package], separators=(',', ':')).encode())
for name in sorted(set(paths)):
    path = root / name
    hash_value.update(name.encode() + b'\0')
    hash_value.update(hashlib.sha256(path.read_bytes()).digest())
print(hash_value.hexdigest())
