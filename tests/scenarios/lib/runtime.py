import atexit
import http.client
import ipaddress
import json
import os
import shlex
import socket
import threading
import signal
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from functools import lru_cache
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGED_DIR = REPO_ROOT / "packaged-lambdas"
FIXTURES_DIR = REPO_ROOT / "tests" / "local" / "discord" / "fixtures"
LAMBDA_PLATFORM = os.environ.get("DISCORD_TEST_PLATFORM", "linux/arm64")
RUNTIME_IMAGE = os.environ.get(
    "DISCORD_TEST_RUNTIME_IMAGE", "public.ecr.aws/lambda/provided:al2023"
)
RUNTIME_COMMAND = shlex.split(os.environ.get("DISCORD_TEST_CONTAINER_CMD", "bootstrap"))
STARTUP_ATTEMPTS = int(os.environ.get("DISCORD_TEST_STARTUP_ATTEMPTS", "120"))
STARTUP_DELAY_SECONDS = float(os.environ.get("DISCORD_TEST_STARTUP_DELAY_SECONDS", "0.5"))


class TestFailure(RuntimeError):
    pass


SCENARIO_LABEL = "lambdacord.scenario.pid"
STOP_EVENT = threading.Event()


def process_start(pid):
    if Path("/proc/self/stat").exists():
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            return stat[stat.rfind(")") + 2:].split()[19]
        except FileNotFoundError:
            return ""
    # A fixed locale and zone keep the label identical across runs started under different environments.
    result = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                            env=os.environ | {"LC_ALL": "C", "TZ": "UTC0"})
    return " ".join(result.stdout.split()) if result.returncode == 0 else ""


def host_id():
    try:
        namespace = os.readlink("/proc/self/ns/pid")
    except OSError:
        namespace = "host"
    return socket.gethostname() + ":" + namespace


def scenario_labels():
    return ["--label", f"{SCENARIO_LABEL}={os.getpid()}",
            "--label", f"lambdacord.scenario.host={host_id()}",
            "--label", f"lambdacord.scenario.start={process_start(os.getpid())}"]


def remove_scenario_containers(own=False):
    result = run(["docker", "ps", "-aq", "--filter", f"label={SCENARIO_LABEL}",
                  "--filter", f"label=lambdacord.scenario.host={host_id()}"])
    ids = result.stdout.decode().split()
    if not ids:
        return
    details = run(["docker", "inspect", "--format", '{{.Id}} {{json .Config.Labels}}', *ids], check=False)
    for line in details.stdout.decode().splitlines():
        try:
            container, _, raw_labels = line.partition(' ')
            labels = json.loads(raw_labels)
            pid = int(labels[SCENARIO_LABEL])
            start = labels["lambdacord.scenario.start"]
            if pid <= 0 or not start or labels.get("lambdacord.scenario.host") != host_id():
                continue
            if (own and pid == os.getpid() and start == process_start(pid)) or (not own and process_start(pid) != start):
                run(["docker", "rm", "-f", container], check=False)
        except (ValueError, KeyError, TypeError):
            continue


def setup_container_cleanup():
    STOP_EVENT.clear()
    remove_scenario_containers()
    atexit.register(remove_scenario_containers, own=True)

    def interrupted(signum, _frame):
        STOP_EVENT.set()
        remove_scenario_containers(own=True)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGINT, interrupted)
    signal.signal(signal.SIGTERM, interrupted)


@lru_cache(maxsize=1)
def rcon_host_address():
    result = run(["docker", "run", "--rm", *scenario_labels(), "--platform", LAMBDA_PLATFORM,
                  "--add-host", "host.docker.internal:host-gateway", "--entrypoint", "/bin/cat",
                  RUNTIME_IMAGE, "/etc/hosts"])
    for line in result.stdout.decode().splitlines():
        parts = line.split()
        if len(parts) > 1 and "host.docker.internal" in parts[1:]:
            address = ipaddress.ip_address(parts[0])
            if address.version == 4:
                return str(address)
    raise TestFailure("Docker did not provide an IPv4 host gateway for RCON")


def run(cmd, *, check=True, capture_output=True, input_bytes=None):
    return subprocess.run(
        cmd,
        check=check,
        cwd=REPO_ROOT,
        input=input_bytes,
        capture_output=capture_output,
        text=False,
    )


def ensure_fixture_zip(fixture_dir, *, no_cache=False):
    """Build or reuse a fixture using its dependency key."""
    fixture_dir = Path(fixture_dir)
    if not fixture_dir.is_dir():
        raise TestFailure(f"fixture folder does not exist: {fixture_dir}")

    zip_name = f"{fixture_dir.name}.zip"
    zip_path = PACKAGED_DIR / zip_name
    env = os.environ.copy()
    env.pop("LAMBDA_DEPS_READY", None)
    env.pop("LAMBDA_NO_CACHE", None)
    if no_cache:
        env["LAMBDA_NO_CACHE"] = "1"
    print(f"Checking fixture Lambda {fixture_dir.name}...", flush=True)
    try:
        subprocess.run([str(REPO_ROOT / "scripts" / "build-lambda.sh"), str(fixture_dir)],
                       env=env, check=True)
    except subprocess.CalledProcessError as exc:
        raise TestFailure(f"fixture build failed for {fixture_dir}") from exc

    if not zip_path.exists():
        raise TestFailure(f"fixture build produced no zip: {zip_path}")
    return zip_name


def extract_package(zip_name, destination):
    source = PACKAGED_DIR / zip_name
    if not source.exists():
        raise TestFailure(f"missing packaged Lambda: {source}")

    run(["unzip", "-q", str(source), "-d", str(destination)])
    bootstrap = destination / "bootstrap"
    if not bootstrap.exists():
        raise TestFailure(f"package {source} did not contain bootstrap")
    bootstrap.chmod(0o755)


def wait_for_lambda(port):
    last_error = None
    for _ in range(STARTUP_ATTEMPTS):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            connection.request("GET", "/")
            connection.getresponse().close()
            return
        except (OSError, http.client.HTTPException) as exc:
            last_error = exc
        finally:
            connection.close()
        time.sleep(STARTUP_DELAY_SECONDS)
    raise TestFailure(f"lambda runtime did not become ready on port {port}: {last_error}")


def generate_ed25519_keypair(tempdir):
    key_path = tempdir / "discord-key.pem"
    run(["openssl", "genpkey", "-algorithm", "Ed25519", "-out", str(key_path)])
    public_der = run(
        ["openssl", "pkey", "-in", str(key_path), "-pubout", "-outform", "DER"]
    ).stdout
    public_key_hex = public_der[-32:].hex()
    return key_path, public_key_hex


def sign_message(key_path, message):
    tempdir = key_path.parent
    message_path = tempdir / "message.bin"
    signature_path = tempdir / "signature.bin"
    message_path.write_bytes(message)
    run(
        [
            "openssl",
            "pkeyutl",
            "-sign",
            "-rawin",
            "-inkey",
            str(key_path),
            "-in",
            str(message_path),
            "-out",
            str(signature_path),
        ]
    )
    return signature_path.read_bytes().hex()


def docker_preflight():
    try:
        run(["docker", "ps"])
    except FileNotFoundError as exc:
        raise TestFailure(
            "docker is not installed or not in PATH; install Docker Desktop and retry"
        ) from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise TestFailure(
            "docker daemon is not reachable; start Docker Desktop and retry"
            + (f" ({stderr})" if stderr else "")
        ) from exc

    try:
        run(
            [
                "docker",
                "run",
                "--rm",
                *scenario_labels(),
                "--platform",
                LAMBDA_PLATFORM,
                "--entrypoint",
                "/bin/sh",
                RUNTIME_IMAGE,
                "-lc",
                "echo preflight-ok",
            ]
        )
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise TestFailure(
            "docker runtime preflight failed for AWS Lambda image/platform "
            f"({RUNTIME_IMAGE}, {LAMBDA_PLATFORM})"
            + (f": {stderr}" if stderr else "")
        ) from exc


class LambdaContainer:
    def __init__(self, zip_name, env):
        self.zip_name = zip_name
        self.env = env
        self.port = None
        self.tempdir = None
        self.container_name = None
        self.coverage = os.environ.get("LAMBDACORD_COVERAGE") == "1"

    def __enter__(self):
        self.tempdir = Path(tempfile.mkdtemp(prefix="discord-lambda-"))
        try:
            extract_package(self.zip_name, self.tempdir)
            self.container_name = f"discord-scenario-{uuid.uuid4().hex[:16]}"
            cmd = [
                "docker", "run", "-d", "--platform", LAMBDA_PLATFORM,
                "--name", self.container_name, *scenario_labels(),
                "--add-host", "host.docker.internal:host-gateway",
                "-p", "127.0.0.1::8080",
                "-v", f"{self.tempdir}:/var/runtime:ro",
            ]
            if self.coverage:
                coverage_dir = PACKAGED_DIR
                cmd += ["-v", f"{coverage_dir}:/cov"]
                self.env = self.env | {"LLVM_PROFILE_FILE": f"/cov/{uuid.uuid4().hex}-%m-%p%c.profraw"}
            env_file = self.tempdir.parent / f"{self.container_name}.env"
            try:
                with open(env_file, "x", encoding="utf-8", opener=_private_file) as output:
                    for key, value in self.env.items():
                        output.write(f"{key}={value}\n")
                run([*cmd, "--env-file", str(env_file), RUNTIME_IMAGE, *RUNTIME_COMMAND])
                if self.coverage:
                    (coverage_dir / "started").mkdir(exist_ok=True)
                    (coverage_dir / "started" / self.zip_name).touch()
            finally:
                env_file.unlink(missing_ok=True)
            self.port = int(run(["docker", "port", self.container_name, "8080/tcp"])
                            .stdout.decode().strip().rsplit(":", 1)[1])
            wait_for_lambda(self.port)
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.container_name is not None:
            run(["docker", "rm", "-f", self.container_name], check=False)
        if self.tempdir is not None:
            shutil.rmtree(self.tempdir, ignore_errors=True)

    def kill(self):
        run(["docker", "kill", self.container_name])

    def logs(self):
        result = run(["docker", "logs", self.container_name], check=False)
        return (result.stdout + result.stderr).decode("utf-8", errors="replace")

    def invoke_response(self, payload, timeout=60):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/2015-03-31/functions/function/invocations",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            response = urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            headers = {key.lower(): value for key, value in response.headers.items()}
            return response.status, headers, response.read().decode("utf-8")

    def invoke(self, payload, timeout=60):
        status, _, body = self.invoke_response(payload, timeout)
        return status, body


def _private_file(path, flags):
    return os.open(path, flags, 0o600)
