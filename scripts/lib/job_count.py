#!/usr/bin/env python3
import json
import subprocess
import sys

GIB = 1024 ** 3
# Docker stats measured DynamoDB Local and two Lambda containers together at 144 MiB, rounded up for headroom.
SCENARIO_PEAK = 192 * 1024 ** 2
# Docker stats measured a Lambda build at up to 1.18 GiB.
BUILD_PEAK = 5 * GIB // 4


def job_count(kind):
    info = json.loads(subprocess.check_output(
        ['docker', 'info', '--format', '{{json .}}'], text=True))
    try:
        cpus = int(info['NCPU'])
        memory = max(0, int(info['MemTotal']) - GIB)
    except (KeyError, TypeError, ValueError):
        raise ValueError('docker info must include NCPU and MemTotal') from None
    peak = SCENARIO_PEAK if kind == 'scenario' else BUILD_PEAK
    cpu_limit = cpus if kind == 'scenario' else cpus * 3 // 4
    return max(1, min(cpu_limit, memory // peak))


if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1] not in ('scenario', 'build', 'static'):
        sys.exit('Usage: job_count.py scenario|build|static')
    try:
        print(job_count(sys.argv[1]))
    except (ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f'job count: {exc}')
