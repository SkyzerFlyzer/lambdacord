import json
import re
from email import policy
from email.parser import BytesParser
from urllib.parse import parse_qs, parse_qsl, urlsplit

from .runtime import TestFailure


MESSAGE_PATH = re.compile(
    r"/(?:channels/[^/]+/messages(?:/[^/]+)?|webhooks/[^/]+/[^/]+(?:/messages/[^/]+)?)$"
)
CALLBACK_PATH = re.compile(r"/interactions/[^/]+/[^/]+/callback$")
V2_FLAG = 32768


def decode_body(raw, content_type):
    if not raw:
        return None
    if content_type.startswith("multipart/form-data"):
        message = BytesParser(policy=policy.default).parsebytes(
            f"Content-Type: {content_type}\r\n\r\n".encode() + raw
        )
        fields = {}
        for part in message.iter_parts():
            if part.get_filename() is None:
                name = part.get_param("name", header="content-disposition")
                fields[name] = part.get_payload(decode=True).decode("utf-8")
        return json.loads(fields["payload_json"]) if "payload_json" in fields else fields
    text = raw.decode("utf-8")
    if content_type.startswith("application/x-www-form-urlencoded"):
        return {key: values[0] if len(values) == 1 else values
                for key, values in parse_qs(text, keep_blank_values=True, errors="strict").items()}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        if "json" in content_type:
            raise
        return text


def length(text, maximum, name):
    if not isinstance(text, str) or len(text) > maximum:
        raise TestFailure(f"invalid Discord {name} (limit {maximum} characters)")
    return len(text)


def embed_size(embed):
    total = length(embed.get("title", ""), 256, "embed title")
    total += length(embed.get("description", ""), 4096, "embed description")
    total += length(embed.get("footer", {}).get("text", ""), 2048, "embed footer")
    total += length(embed.get("author", {}).get("name", ""), 256, "embed author")
    fields = embed.get("fields", [])
    if len(fields) > 25:
        raise TestFailure("Discord embed exceeds 25 fields")
    for field in fields:
        total += length(field.get("name", ""), 256, "embed field name")
        total += length(field.get("value", ""), 1024, "embed field value")
    return total


def component_size(component, v2):
    kind = component["type"]
    if "custom_id" in component:
        length(component["custom_id"], 100, "custom_id")
    if kind == 2:
        length(component.get("label", ""), 80, "button label")
    if kind in (3, 5, 6, 7, 8):
        length(component.get("placeholder", ""), 150, "select placeholder")
        options = component.get("options", [])
        if len(options) > 25:
            raise TestFailure("Discord select exceeds 25 options")
        for option in options:
            for key in ("label", "value", "description"):
                length(option.get(key, ""), 100, f"select option {key}")

    children = component.get("components", [])
    if kind == 1:
        limit = 5 if all(child.get("type") == 2 for child in children) else 1
        if not 1 <= len(children) <= limit:
            raise TestFailure("Discord action row requires up to five buttons or one select")
    if not v2 and kind not in (1, 2, 3, 5, 6, 7, 8):
        raise TestFailure("Discord V2 component requires the Components V2 flag")
    if "accessory" in component:
        children = [*children, component["accessory"]]
    counts = [component_size(child, v2) for child in children]
    text = length(component.get("content", ""), 4000, "V2 text display") if kind == 10 else 0
    return 1 + sum(count for count, _ in counts), text + sum(size for _, size in counts)


def check_message(body, prior_v2=False):
    v2 = prior_v2 or bool(int(body.get("flags", 0)) & V2_FLAG)
    components = body.get("components", [])
    embeds = body.get("embeds")
    if v2:
        if "content" in body or "embeds" in body or not any(c.get("type") == 17 for c in components):
            raise TestFailure("Discord V2 message requires a container and forbids content and embeds")
    else:
        if body.get("content", "") != "" or not isinstance(embeds, list) or not 1 <= len(embeds) <= 10:
            raise TestFailure("Discord message requires one to ten embeds and empty content")
        if sum(map(embed_size, embeds)) > 6000:
            raise TestFailure("Discord message exceeds 6000 combined embed characters")
        if len(components) > 5 or any(c.get("type") != 1 for c in components):
            raise TestFailure("Discord embed message allows up to five action rows")
    counts = [component_size(component, v2) for component in components]
    if v2 and (sum(count for count, _ in counts) > 40 or sum(size for _, size in counts) > 4000):
        raise TestFailure("Discord V2 message exceeds 40 components or 4000 text characters")
    return v2



def check_modal(data):
    if not isinstance(data.get("title"), str) or not data["title"]:
        raise TestFailure("modal title must be non-empty")
    if not isinstance(data.get("custom_id"), str) or not data["custom_id"]:
        raise TestFailure("modal custom_id must be non-empty")
    length(data.get("title", ""), 45, "modal title")
    length(data.get("custom_id", ""), 100, "modal custom_id")
    rows = data.get("components", [])
    if not isinstance(rows, list) or not 1 <= len(rows) <= 5:
        raise TestFailure("Discord modal requires one to five rows")
    def check_component(component):
        length(component.get("custom_id", ""), 100, "modal input custom_id")
        length(component.get("label", ""), 45, "modal input label")
        length(component.get("placeholder", ""), 100, "modal input placeholder")
        length(component.get("value", ""), 4000, "modal input value")
        if component.get("max_length", 4000) > 4000:
            raise TestFailure("Discord modal input exceeds 4000 characters")
        for child in [*component.get("components", []), *filter(None, [component.get("component")])]:
            check_component(child)
    for row in rows:
        check_component(row)

def contains_secret(value, secrets):
    if isinstance(value, str):
        return any(secret in value for secret in secrets)
    if isinstance(value, dict):
        return any(contains_secret(key, secrets) or contains_secret(item, secrets)
                   for key, item in value.items())
    if isinstance(value, list):
        return any(contains_secret(item, secrets) for item in value)
    return False


class DiscordWrites:
    def __init__(self, seed, secrets, oauth_client_secrets=()):
        self.v2_paths = set(seed)
        self.secrets = secrets
        self.oauth_client_secrets = set(oauth_client_secrets)

    def check(self, method, path, raw, body):
        if method == "GET":
            return False
        json.dumps(body, ensure_ascii=False).encode("utf-8")
        path = urlsplit(path).path
        client_secret = body.get("client_secret") if isinstance(body, dict) else None
        oauth_exchange = (method == "POST" and re.fullmatch(r"/api(?:/v[0-9]+)?/oauth2/token", path)
                          and isinstance(client_secret, str) and client_secret in self.oauth_client_secrets)
        if oauth_exchange:
            try:
                fields = parse_qsl(raw.decode("utf-8"), keep_blank_values=True, strict_parsing=True)
            except ValueError:
                fields = []
            credentials = [value for key, value in fields if key == "client_secret"]
            oauth_exchange = credentials == [client_secret]
        if oauth_exchange:
            rest = [[key, value] for key, value in fields if key != "client_secret"]
            leaked = contains_secret(rest, self.secrets)
        else:
            leaked = contains_secret(body, self.secrets) or any(secret.encode() in raw for secret in self.secrets)
        if leaked:
            raise TestFailure("seeded secret in Discord request body")
        if method not in ("POST", "PATCH"):
            return False
        if CALLBACK_PATH.search(path):
            if body.get("type") in (4, 7):
                return check_message(body["data"], path in self.v2_paths)
            return False
        if MESSAGE_PATH.search(path):
            return check_message(body, path in self.v2_paths)
        return False

    def remember(self, method, path, body, status, v2):
        if not 200 <= status < 300:
            return
        path = urlsplit(path).path
        if method == "DELETE":
            self.v2_paths.discard(path)
        if method == "GET" and isinstance(body, dict):
            flags = body.get("flags")
            if type(flags) is int and flags & V2_FLAG and MESSAGE_PATH.search(path):
                self.v2_paths.add(path)
        if not v2:
            return
        if method == "PATCH":
            self.v2_paths.add(path)
        if not isinstance(body, dict) or not body.get("id"):
            return
        message_id = body["id"]
        if body.get("channel_id"):
            base = path.split("/channels/", 1)[0].split("/webhooks/", 1)[0]
            self.v2_paths.add(f"{base}/channels/{body['channel_id']}/messages/{message_id}")
        if method == "POST" and "/webhooks/" in path:
            self.v2_paths.add(f"{path}/messages/{message_id}")
        if method == "POST" and "/channels/" in path:
            self.v2_paths.add(f"{path}/{message_id}")
