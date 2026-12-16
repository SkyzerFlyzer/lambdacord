import json
import re
import socket
import ssl
import struct
import threading
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import StreamRequestHandler, ThreadingTCPServer
from urllib.parse import unquote, urlsplit

from .discord import DiscordWrites, decode_body
from .runtime import TestFailure, run


SERVICES = frozenset({"discord", "ssm", "scheduler", "lambda", "dynamodb", "rcon"})
INVOKE_PATH = re.compile(r"/2015-03-31/functions/([^/]+)/invocations$")
AWS_TARGETS = {"DynamoDB_20120810": "dynamodb", "AmazonSSM": "ssm"}


def route(path, headers, services=SERVICES):
    if not path.startswith("/"):
        return "unknown", path
    target = headers.get("x-amz-target", "")
    prefix, _, operation = target.partition(".")
    if prefix in AWS_TARGETS:
        return AWS_TARGETS[prefix], "/" + operation
    if INVOKE_PATH.fullmatch(urlsplit(path).path):
        return "lambda", path
    if path.startswith("/schedules/"):
        return "scheduler", path
    prefix, _, rest = path[1:].partition("/")
    if prefix in services:
        return prefix, "/" + rest
    return "unknown", path


class Rule:
    def __init__(self, spec, services=SERVICES):
        self.service = spec["service"]
        if self.service not in services:
            raise TestFailure(f"unknown mock service {self.service!r}")
        self.method = spec["method"].upper()
        self.path = re.compile(spec["path"])
        self.nth = spec.get("nth")
        if self.nth is not None and (type(self.nth) is not int or self.nth < 1):
            raise TestFailure("mock nth must be a positive integer")
        self.responses = spec.get("responses", [{key: value for key, value in spec.items()
                                                 if key not in {"service", "method", "path", "nth"}}])
        if not isinstance(self.responses, list) or not self.responses:
            raise TestFailure("mock response sequence must be a nonempty array")
        for response in self.responses:
            fault = response.get("fault", "")
            if fault and fault not in {"hang", "reset", "reset_mid_response", "tls_untrusted"} and not fault.startswith("hold:"):
                raise TestFailure(f"unknown mock fault {fault!r}")
            if "delay_ms" in response and response["delay_ms"] < 0:
                raise TestFailure("mock delay_ms must be nonnegative")
        if self.nth is not None and len(self.responses) != 1:
            raise TestFailure("mock nth requires one response")
        self.matches = 0
        self.served = 0

    def applies(self, request):
        if (self.service != request["service"] or self.method != request["method"]
                or self.path.search(request["path"]) is None):
            return False
        self.matches += 1
        return self.nth is None or self.matches == self.nth

    def respond(self):
        self.served += 1
        return self.responses[min(self.served, len(self.responses)) - 1]


class MockState:
    def __init__(self, rules, *, secrets=(), discord_v2=(), ssm=None, proxy=None, forward=None,
                 oauth_client_secrets=(), services=SERVICES):
        self.rules = [Rule(rule, services) for rule in rules]
        self.requests = []
        self.errors = []
        self.lock = threading.Condition()
        self.active_requests = 0
        self.stopped = threading.Event()
        self.gates = {}
        self.ssm = ssm or {}
        self.proxy = proxy
        self.forward = forward
        self.discord = DiscordWrites(discord_v2, secrets, oauth_client_secrets)

    def gate(self, name):
        with self.lock:
            gate = self.gates.setdefault(name, (threading.Event(), threading.Event()))
            if self.stopped.is_set():
                gate[1].set()
            return gate

    def close(self):
        self.stopped.set()
        with self.lock:
            for _, release in self.gates.values():
                release.set()
            self.lock.wait_for(lambda: self.active_requests == 0)

    @contextmanager
    def request(self):
        with self.lock:
            accepted = not self.stopped.is_set()
            if accepted:
                self.active_requests += 1
        try:
            yield accepted
        finally:
            if accepted:
                with self.lock:
                    self.active_requests -= 1
                    self.lock.notify_all()

    def fail(self, message):
        with self.lock:
            self.errors.append(message)

    def select(self, request, raw):
        with self.lock:
            self.requests.append(request)
            if request["service"] == "discord":
                request["v2"] = False
                try:
                    request["v2"] = self.discord.check(
                        request["method"], request["path"], raw, request["body"]
                    )
                except (TestFailure, AttributeError, KeyError, TypeError, ValueError) as exc:
                    reason = str(exc) if isinstance(exc, TestFailure) else "invalid Discord message"
                    self.errors.append(reason)
                    return {"status": 400}

            if (request["service"], request["method"], request["path"]) == ("ssm", "POST", "/GetParameter"):
                body = request["body"] or {}
                if body.get("Name") in self.ssm and body.get("WithDecryption") is not True:
                    self.errors.append("seeded SecureString requested without WithDecryption=true")
                    return {"status": 400}

            selected = None
            for rule in self.rules:
                if rule.applies(request) and selected is None:
                    selected = rule
            if selected is not None:
                return selected.respond()

            if (request["service"], request["method"], request["path"]) == ("ssm", "POST", "/GetParameter"):
                name = (request["body"] or {}).get("Name")
                if name in self.ssm:
                    return {"body": {"Parameter": {
                        "Name": name, "Type": "SecureString", "Value": self.ssm[name], "Version": 1,
                    }}}
            self.errors.append(f"unmatched outbound call: {request['service']} "
                               f"{request['method']} {request['path']}")
            return {"status": 500, "body": {"message": "unmatched mock request"}}

    def apply_fault(self, spec, sock):
        if self.stopped.wait(spec.get("delay_ms", 0) / 1000):
            return True
        fault = spec.get("fault", "")
        if fault == "hang":
            self.stopped.wait()
            return True
        if fault.startswith("hold:"):
            arrived, release = self.gate(fault.removeprefix("hold:"))
            arrived.set()
            release.wait()
            return True
        if fault == "reset_mid_response":
            sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\npartial")
        if fault in {"reset", "reset_mid_response"}:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            sock.close()
            return True
        return False


class HttpHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def handle_request(self):
        state = self.server.owner.state
        if state is not None:
            with state.request() as accepted:
                if accepted:
                    self.dispatch(state)
                    return
        self.send_error(503)

    def dispatch(self, state):
        headers = {key.lower(): value for key, value in self.headers.items()}
        self.connection.settimeout(10)
        raw = self.rfile.read(int(headers.get("content-length", 0)))
        service, path = route(self.path, headers, self.server.owner.services)
        try:
            body = decode_body(raw, headers.get("content-type", ""))
        except (ValueError, KeyError, TypeError):
            state.fail(f"invalid UTF-8 or malformed {service} request body")
            self.send_error(400)
            return

        request = {"service": service, "method": self.command, "path": path, "body": body,
                   "headers": headers}
        spec = state.select(request, raw)
        self.close_connection = True
        try:
            if state.apply_fault(spec, self.connection):
                return
            status, response_headers, response_body = self.response(state, request, spec, raw)
            request["status"] = status
            if service == "discord":
                with state.lock:
                    state.discord.remember(self.command, path, response_body, status, request["v2"])
            self.send_response(status)
            for key, value in response_headers.items():
                if key.lower() not in {"content-length", "connection", "transfer-encoding"}:
                    self.send_header(key, str(value))
            if status == 204 or response_body is None:
                data = b""
            elif isinstance(response_body, bytes):
                data = response_body
            elif isinstance(response_body, str):
                data = response_body.encode(errors="surrogateescape")
            else:
                data = json.dumps(response_body).encode()
                if not any(key.lower() == "content-type" for key in response_headers):
                    self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            state.fail(f"{service} mock failed: {exc}")
            self.send_error(500)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = do_CONNECT = handle_request

    def response(self, state, request, spec, raw):
        if "proxy_before" in spec:
            if request["service"] != "dynamodb" or state.proxy is None:
                raise TestFailure("proxy_before requires a DynamoDB rule")
            operation = spec["proxy_before"]
            if not isinstance(operation, dict) or set(operation) != {"operation", "body"}:
                raise TestFailure("proxy_before requires an operation and body")
            status, _, _ = state.proxy(operation["operation"], json.dumps(operation["body"]).encode(),
                                       request["headers"].get("authorization", ""))
            if status != 200:
                raise TestFailure(f"proxy_before returned {status}")
        if spec.get("proxy"):
            if request["service"] != "dynamodb" or state.proxy is None:
                raise TestFailure("proxy requires a DynamoDB rule")
            return state.proxy(request["path"].removeprefix("/"), raw,
                               request["headers"].get("authorization", ""))
        if spec.get("forward"):
            if request["service"] != "lambda" or state.forward is None:
                raise TestFailure("forward requires a Lambda Invoke rule")
            match = INVOKE_PATH.fullmatch(urlsplit(request["path"]).path)
            return state.forward(unquote(match[1]), request["body"], request["headers"], spec)
        if spec.get("fault") == "tls_untrusted":
            location = self.server.owner.tls_url(request["service"], redirected=True) + request["path"]
            return 307, {"Location": location}, None
        return spec.get("status", 200), spec.get("headers", {}), spec.get("body")


def rcon_packet(request_id, packet_type, body=b""):
    data = struct.pack("<ii", request_id, packet_type) + body + b"\0\0"
    return struct.pack("<i", len(data)) + data


class RconHandler(StreamRequestHandler):
    def handle(self):
        state = self.server.owner.state
        if state is not None:
            with state.request() as accepted:
                if accepted:
                    self.exchange(state)

    def exchange(self, state):
        self.connection.settimeout(5)
        authed = False
        try:
            while size := self.rfile.read(4):
                if len(size) != 4:
                    raise TestFailure("incomplete RCON length")
                count = struct.unpack("<i", size)[0]
                if not 10 <= count <= 65536:
                    raise TestFailure("invalid RCON length")
                packet = self.rfile.read(count)
                if len(packet) != count or not packet.endswith(b"\0\0"):
                    raise TestFailure("invalid RCON packet")
                request_id, kind = struct.unpack("<ii", packet[:8])
                body = packet[8:-2].decode()
                if kind == 0 and authed:
                    self.wfile.write(rcon_packet(request_id, 0))
                    continue
                if kind == 3:
                    method, path = "AUTH", "/"
                elif kind == 2 and authed:
                    method, path = "EXEC", "/" + body
                else:
                    raise TestFailure("unexpected RCON packet")
                request = {"service": "rcon", "method": method, "path": path,
                           "body": body, "headers": {}}
                spec = state.select(request, b"")
                if state.apply_fault(spec, self.connection):
                    return
                request["status"] = spec.get("status", 200)
                if method == "AUTH":
                    authed = request["status"] == 200
                    self.wfile.write(rcon_packet(request_id if authed else -1, 2))
                elif request["status"] == 200:
                    response = spec.get("body", "").encode()
                    for start in range(0, len(response), 4094):
                        self.wfile.write(rcon_packet(request_id, 0, response[start:start + 4094]))
                    if not response:
                        self.wfile.write(rcon_packet(request_id, 0))
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        except (TestFailure, UnicodeError) as exc:
            state.fail(f"RCON mock failed: {exc}")


# Linux drops new connections once six wait on the stock backlog of 5, so a burst while the accept thread waits for the GIL stalls a Lambda for whole SYN retransmits.
MOCK_BACKLOG = 128


class HttpServer(ThreadingHTTPServer):
    request_queue_size = MOCK_BACKLOG


class TcpServer(ThreadingTCPServer):
    daemon_threads = True
    request_queue_size = MOCK_BACKLOG


class TlsHandler(StreamRequestHandler):
    def handle(self):
        owner = self.server.owner
        state = owner.state
        if state is not None:
            with state.request() as accepted:
                if accepted:
                    self.handshake(owner, state)

    def handshake(self, owner, state):
        request = {"service": self.server.service, "method": "TLS", "path": "/",
                   "body": None, "headers": {}}
        if not self.server.redirected:
            spec = state.select(request, b"")
            if state.apply_fault(spec, self.connection):
                return
        self.connection.settimeout(5)
        try:
            with owner.tls_context.wrap_socket(self.connection, server_side=True):
                state.fail("client accepted the untrusted TLS certificate")
        except (ssl.SSLError, OSError):
            pass


class MockServer(ExitStack):
    def __init__(self, tempdir, host="host.docker.internal", services=SERVICES):
        super().__init__()
        self.tempdir = tempdir
        self.host = host
        self.services = services
        self.state = None
        self.tls_context = None
        self.tls_ports = {}
        self.tls_lock = threading.Lock()
        self.listeners = []

    def start(self, server, handler, service=None, redirected=False):
        listener = self.enter_context(server(("0.0.0.0", 0), handler))
        listener.owner = self
        listener.service = service
        listener.redirected = redirected
        self.listeners.append(listener)
        thread = threading.Thread(target=listener.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.callback(thread.join)
        self.callback(listener.shutdown)
        return listener.server_address[1]

    def __enter__(self):
        try:
            self.http_port = self.start(HttpServer, HttpHandler)
            self.rcon_port = self.start(TcpServer, RconHandler)
            return self
        except BaseException:
            self.close()
            raise

    def tls_url(self, service, redirected=False):
        if service not in self.services:
            raise TestFailure(f"unknown TLS mock service {service!r}")
        key = service, redirected
        with self.tls_lock:
            if key not in self.tls_ports:
                if self.tls_context is None:
                    pem = self.tempdir / "untrusted.pem"
                    run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                         "-days", "1", "-subj", f"/CN={self.host}",
                         "-keyout", str(pem), "-out", str(pem)])
                    self.tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                    self.tls_context.load_cert_chain(pem)
                self.tls_ports[key] = self.start(TcpServer, TlsHandler, service, redirected)
            return f"https://{self.host}:{self.tls_ports[key]}"
