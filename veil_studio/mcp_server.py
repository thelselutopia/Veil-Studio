"""Sequential MCP stdio adapter for the local Studio HTTP API."""
import argparse
from contextlib import contextmanager, redirect_stdout
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import signal
import sys
import threading
import time
from urllib.parse import urlencode

from stage.pose_lib import POSES
from . import __version__
from .poses_store import HAND_GRIPS, POSABLE_JOINTS
from .settings import SecretStore

# Line and header byte budgets include line endings and the blank separator.
MAX_MESSAGE_BYTES = 4 * 1024 * 1024
MAX_HEADER_LINE_BYTES = 8 * 1024
MAX_HEADER_BYTES = 32 * 1024
MAX_HEADER_LINES = 64

VERSIONS = ("2024-11-05", "2025-03-26")
DISABLED = "Paid pipeline jobs are disabled by default. Launch with --allow-paid to enable."
STRING = {"type": "string", "minLength": 1}
OBJECT = {"type": "object"}


def choice(*options):
    return dict(STRING, enum=options, default=options[0])


def number(low, high, default):
    return dict(type="integer", minimum=low, maximum=high, default=default)


def tool(name, description, required=(), /, **fields):
    schema = dict(type="object", properties=fields, required=list(required), additionalProperties=False)
    return dict(name=name, description=description, inputSchema=schema)


TOOLS = [
    tool("studio_status", "Check Studio health, active project, packs, ready providers and jobs."),
    tool("list_projects", "List projects with scene, import and output counts and remembered packs."),
    tool("create_project", "Create a project and optionally switch to it.", ["title"],
         title=STRING, switch=dict(type="boolean", default=True)),
    tool("switch_project", "Activate a project and restore its remembered packs.", ["id"], id=STRING),
    tool("list_packs", "List installed packs, sources, enabled state and content counts."),
    tool("toggle_pack", "Enable or disable a pack live for the active project.", ["id", "enabled"],
         id=STRING, enabled=dict(type="boolean")),
    tool("search_catalog", "Find enabled assets by text or category. Use returned slugs in scenes.",
         kind=choice("all", "prop", "cast", "material", "preset", "template", "set"),
         query=dict(type="string"), category=STRING, limit=number(1, 100, 25)),
    tool("list_scenes", "List saved scene names and enabled starter template IDs."),
    tool("get_scene", "Load exactly one saved name or starter template_id.", name=STRING, template_id=STRING),
    tool("save_scene", "Save or overwrite a validated Composer scene. Match scene.name or omit it.",
         ["name", "scene"], name=STRING, scene=dict(OBJECT, description=(
             "Start from get_scene. Include shell (materials and skybox), lighting, lights, items "
             "(props or cast with pose, bone_rotations and hand_grips), battlemap and camera "
             "(mode topdown for maps). lighting.cast_mode: full (default), pegdoll (armless blocking) "
             "or hidden (clean plate). Legacy hide_actors selects hidden when mode is omitted. "
             "lighting.previs_flat_light is a boolean, default true for pegdoll. Optional cast item "
             "peg_color is #rrggbb, otherwise assigned by cast order."))),
    tool("list_poses", "List built-in poses, Mixamo joints, grips and saved custom poses."),
    tool("save_custom_pose", "Save a reusable pose with XYZ degree offsets and left/right grips.",
         ["title"], title=STRING, base_pose=dict(STRING, default="standing_idle"),
         bone_rotations=dict(OBJECT, description="Joint to [x,y,z], each -180 to 180 degrees."),
         hand_grips=dict(OBJECT, description="Map left or right to a grip from list_poses.")),
    tool("render_still", "Queue a free local Blender Cycles still. Waiting never cancels the job.",
         ["scene_name"], scene_name=STRING, wait=dict(type="boolean", default=False),
         timeout_s=number(10, 300, 120)),
    tool("list_dailies", "List recent project outputs and portraits.",
         kind=choice("all", "image", "video", "audio", "portrait"), limit=number(1, 50, 20)),
]
PAID = tool("run_pipeline_job", "Execute a provider job. May spend credits. Obtain human approval first.",
            ["job_type", "mode", "provider", "params"], job_type=STRING, mode=STRING,
            provider=STRING, params=OBJECT)


def validate_url(url):
    match = re.fullmatch(r"http://(localhost|127\.0\.0\.1|\[::1\])(?::([0-9]{1,5}))?/?", url)
    if not match or not 1 <= int(match[2] or 80) <= 65535:
        raise ValueError("Expected an HTTP loopback origin with optional port")
    # Pin localhost without DNS. HTTPConnection uses neither proxies nor redirects.
    return ("::1" if match[1] == "[::1]" else "127.0.0.1"), int(match[2] or 80)


def pick(row, fields):
    return {key: row[key] for key in fields.split() if key in row}


def catalog(manifest, args):
    results = []
    for group, rows in (("prop", manifest["assets"]), ("material", manifest["materials"]),
                        ("preset", manifest["stage"]["presets"]), ("template", manifest["templates"]),
                        ("set", manifest.get("sets", []))):
        for row in rows:
            kind = "cast" if group == "prop" and row.get("collection") == "cast" else group
            category = row.get("category") or row.get("group") or kind
            if args["kind"] not in ("all", kind) or args.get("category", category) != category:
                continue
            item = pick(row, "id title pack_id dimensions_m tags")
            if kind == "set":
                item.update(pick(row, "bounds_m spawn_pos cameras has_blend"))
            item.update(kind=kind, category=category, slug=row.get("slug") or row.get("id"))
            if args.get("query", "").casefold() in " ".join(map(str, item.values())).casefold():
                results.append(item)
                if len(results) == args["limit"]:
                    return {"results": results}
    return {"results": results}


def arguments(schema, args):
    fields = schema["properties"]
    if not isinstance(args, dict) or args.keys() - fields.keys() or set(schema["required"]) - args.keys():
        raise ValueError("Missing or unexpected arguments")
    result = {k: s["default"] for k, s in fields.items() if "default" in s}
    types = {"integer": int, "string": str, "boolean": bool, "object": dict}
    for key, value in args.items():
        spec = fields[key]
        if (type(value) is not types[spec["type"]]
                or "minLength" in spec and not value.strip()
                or "enum" in spec and value not in spec["enum"]
                or "minimum" in spec and not spec["minimum"] <= value <= spec["maximum"]):
            raise ValueError(f"Invalid {key}")
        result[key] = value
    return result


class Studio:
    def __init__(self, url, secrets, allow_paid=False):
        self.host, self.port = validate_url(url)
        self.secrets = secrets
        self.tools = {t["name"]: t for t in TOOLS + ([PAID] if allow_paid else [])}

    def request(self, path, body=None, *, timeout=30):
        conn = HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            if body is None:
                conn.request("GET", "/api/" + path)
            else:
                conn.request("POST", "/api/" + path, json.dumps(body, allow_nan=False),
                             {"Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"})
            response = conn.getresponse()
            if 300 <= response.status < 400:
                raise ValueError("Studio redirect refused")
            data = json.loads(response.read())
            if not 200 <= response.status < 300:
                raise ValueError(data.get("error", "Studio rejected request"))
            return data
        finally:
            conn.close()

    def call(self, name, args):
        if name == PAID["name"] and name not in self.tools:
            raise ValueError(DISABLED)
        if not isinstance(name, str) or name not in self.tools:
            raise ValueError("Unknown tool")
        a = arguments(self.tools[name]["inputSchema"], args)
        api = self.request
        if name == "studio_status":
            health = pick(api("health"), "ok service version port assets cast materials presets active_job queued_jobs")
            home = api("home")
            return dict(health=health, active_project=pick(home["active_project"],
                        "id title scenes_count imports_count outputs_count enabled_packs"),
                        packs=pick(home["packs"], "total enabled enabled_titles"),
                        providers=pick(home["providers"], "total ready ready_titles"))
        if name == "list_projects":
            return api("projects")
        if name == "create_project":
            created = api("projects", {"title": a["title"]})
            if not a["switch"]:
                return created
            return api("projects/switch", {"id": created["project"]["id"]})
        if name == "switch_project":
            return api("projects/switch", a)
        if name in ("list_packs", "toggle_pack"):
            data = api("packs") if name == "list_packs" else api("packs/toggle", a)
            return {"packs": [pick(p, "id title source enabled assets cast materials templates")
                              for p in data["packs"]]}
        if name == "search_catalog":
            return catalog(api("manifest"), a)
        if name == "list_scenes":
            return dict(scenes=api("composer/scenes")["scenes"],
                        templates=[pick(t, "id title pack_id group") for t in api("manifest")["templates"]])
        if name == "get_scene":
            if len(a) != 1:
                raise ValueError("Specify exactly one of name and template_id")
            if "name" in a:
                return api("composer/load?" + urlencode(a))
            for template in api("manifest")["templates"]:
                if template["id"] == a["template_id"]:
                    return {"scene": template["scene"]}
            raise ValueError("Unknown template")
        if name == "save_scene":
            return api("composer/save", a)
        if name == "list_poses":
            return dict(poses=POSES, posable_joints=POSABLE_JOINTS, hand_grips=HAND_GRIPS,
                        custom_poses=api("poses")["custom_poses"])
        if name == "save_custom_pose":
            return api("poses/save", a)
        if name == "list_dailies":
            rows = []
            for entry in api("files")["all"]:
                if entry["group"] not in ("workspace", "cast_refs"):
                    continue
                kind = "portrait" if entry["group"] == "cast_refs" else entry["kind"]
                if kind in ("image", "video", "audio", "portrait") and a["kind"] in ("all", kind):
                    rows.append(dict(pick(entry, "id label name mtime size"), kind=kind))
            return {"dailies": rows[:a["limit"]]}
        if name == "render_still":
            # Composer renders saved scenes directly with Blender. No provider resolution.
            job = api("composer/render", {"name": a["scene_name"]})["job"]
            deadline = time.monotonic() + a["timeout_s"]
            while a["wait"] and job["status"] in ("queued", "running"):
                remaining = deadline - time.monotonic()
                if remaining <= .5:
                    job["timed_out"] = True
                    break
                time.sleep(.5)
                try:
                    job = api("jobs/" + job["id"], timeout=remaining - .5)
                except TimeoutError:
                    job["timed_out"] = True
                    break
            return {"job": pick(job, "id status outputs error timed_out")}
        if name == PAID["name"]:
            job = api("jobs/execute", dict(pick(a, "job_type mode provider"), inputs=a["params"]))["job"]
            return {"job": pick(job, "id status")}
        raise ValueError("Unknown tool")

    def clean(self, value):
        if isinstance(value, dict):
            return {self.clean(k): self.clean(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.clean(v) for v in value]
        return self.secrets.redact(value) if isinstance(value, str) else value

    def dispatch(self, message):
        def error(code, text):
            return dict(jsonrpc="2.0", id=identity, error=dict(code=code, message=self.clean(text)))

        identity = None
        if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
                or not isinstance(message.get("method"), str)
                or type(message.get("id")) not in (int, str, type(None))):
            return error(-32600, "Invalid request")
        if "id" not in message:
            # Includes notifications/initialized. Never run tools from notifications.
            return None
        identity = message["id"]
        method, params = message["method"], message.get("params", {})
        if not isinstance(params, dict):
            return error(-32602, "Expected object parameters")
        if method == "initialize":
            version = params.get("protocolVersion")
            result = dict(protocolVersion=version if version in VERSIONS else VERSIONS[-1],
                          capabilities={"tools": {}}, serverInfo=dict(name="veil-studio", version=__version__))
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": list(self.tools.values())}
        elif method == "tools/call":
            try:
                data = self.call(params.get("name"), params.get("arguments", {}))
                content = json.dumps(self.clean(data), allow_nan=False)
                result = {"content": [{"type": "text", "text": content}]}
            except ValueError as exc:
                return error(-32602, str(exc))
            except (HTTPException, OSError):
                return error(-32603, "Studio connection failed")
        else:
            return error(-32601, "Method not found")
        return dict(jsonrpc="2.0", id=identity, result=result)


def read_body(source, first):
    if not first.endswith(b"\n"):
        raise ValueError
    length = first.split(b":", 1)[1].strip()
    if not length.isdigit():
        raise ValueError
    size = int(length)
    if not 0 < size <= MAX_MESSAGE_BYTES:
        raise ValueError

    remaining = MAX_HEADER_BYTES - len(first)
    count = 1
    while remaining:
        line = source.readline(min(MAX_HEADER_LINE_BYTES, remaining))
        if not line.endswith(b"\n"):
            raise ValueError
        if line in (b"\n", b"\r\n"):
            break
        count += 1
        key, colon, _ = line.partition(b":")
        if count > MAX_HEADER_LINES or not colon or key.strip().lower() == b"content-length":
            raise ValueError
        remaining -= len(line)
    else:
        raise ValueError

    body = source.read(size)
    if len(body) != size:
        raise ValueError
    return body


def serve(studio, source, sink):
    # Bound the first read as a header until we know which transport is in use.
    while line := source.readline(MAX_HEADER_LINE_BYTES):
        framed = line.lower().startswith(b"content-length:")
        synchronized = False
        try:
            if framed:
                line = read_body(source, line)
            else:
                if len(line) == MAX_HEADER_LINE_BYTES and not line.endswith(b"\n"):
                    line += source.readline(MAX_MESSAGE_BYTES - len(line))
                if not line.endswith(b"\n"):
                    raise ValueError
                if not line.strip():
                    continue
            # Bad JSON is recoverable only after consuming a complete frame.
            synchronized = True
            message = json.loads(line)
        except (ValueError, OverflowError, RecursionError):
            reply = dict(jsonrpc="2.0", id=None, error=dict(code=-32700, message="Parse error"))
        else:
            try:
                reply = studio.dispatch(message)
            except Exception:
                # Do not echo exceptions from malformed upstream data or failed redaction.
                reply = dict(jsonrpc="2.0", id=message.get("id") if isinstance(message, dict) else None,
                             error=dict(code=-32603, message="Internal error"))
        if reply is not None:
            payload = json.dumps(reply, allow_nan=False).encode()
            if framed:
                sink.write(f"Content-Length: {len(payload)}\r\n\r\n".encode() + payload)
            else:
                sink.write(payload + b"\n")
            sink.flush()
        if not synchronized:
            return


@contextmanager
def embedded():
    from .server import create_server
    with create_server("127.0.0.1", 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", server.settings.secrets
        finally:
            server.shutdown()
            thread.join()


def main(argv):
    parser = argparse.ArgumentParser(prog="veil-studio mcp", allow_abbrev=False)
    parser.add_argument("--url", help="Attach to an existing HTTP loopback Studio origin")
    parser.add_argument("--config-dir", type=Path)
    parser.add_argument("--allow-paid", action="store_true", help="Expose jobs that may spend credits")
    args = parser.parse_args(argv)
    if args.config_dir:
        os.environ["VEIL_STUDIO_CONFIG_DIR"] = str(args.config_dir.expanduser().absolute())

    def stop(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    output = sys.stdout.buffer
    with redirect_stdout(sys.stderr):
        if args.url is not None:
            from .config import CONFIG_DIR
            try:
                studio = Studio(args.url, SecretStore(CONFIG_DIR), args.allow_paid)
            except ValueError as exc:
                parser.error(str(exc))
            serve(studio, sys.stdin.buffer, output)
        else:
            with embedded() as (url, secrets):
                serve(Studio(url, secrets, args.allow_paid), sys.stdin.buffer, output)
