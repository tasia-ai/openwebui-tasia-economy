"""Loopback-only editor for the Tasia Pipe catalog."""

import fnmatch
import json
import os
import re
import secrets
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
from tasia_economy import Policy, catalog, source


def request(url, headers, data=None):
    with httpx.Client(timeout=20, trust_env=False) as client:
        response = client.request(
            "GET" if data is None else "POST", url, headers=headers, json=data
        )
        response.raise_for_status()
        return response.json()


def valves():
    base = os.environ["OWUI_URL"].rstrip("/")
    if not base.startswith(("https://", "http://127.0.0.1:", "http://localhost:")):
        raise ValueError("Use HTTPS or loopback")
    path = base + "/api/v1/functions/id/tasia_economy/valves"
    return path, {"Authorization": "Bearer " + os.environ["OWUI_ADMIN_TOKEN"]}


def discover(provider, rules, connection=None):
    if not re.fullmatch("[A-Z][A-Z0-9_]{0,31}", provider):
        raise ValueError()
    base, headers = connection or source(provider)
    rows = []
    for item in request(base + "/models", headers)["data"]:
        mid = item["id"]
        rule = next((r for r in rules if fnmatch.fnmatchcase(mid, r["pattern"])), None)
        opts = {
            k: rule[k]
            for k in ("enabled", "input", "output", "group")
            if rule and k in rule
        }
        if opts.get("enabled") and not {"input", "output"} <= opts.keys():
            raise ValueError()
        rows.append(
            Policy(
                id=mid, provider=provider, **({"input": 0, "output": 0} | opts)
            ).model_dump(mode="json")
        )
    return rows


def handle(action, body):
    if action == "/discover":
        return discover(body["provider"], body["rules"])
    url, auth = valves()
    current = request(url, auth) or {}
    raw = current.get("models_json", "[]")
    if action == "/load":
        return {"raw": raw}
    if action != "/save" or body["before"] != raw:
        raise ValueError("Changed elsewhere")
    updated = catalog(json.dumps(body["rows"]))
    current["models_json"] = json.dumps(
        [m.model_dump(mode="json") for m in updated.values()]
    )
    saved = request(url + "/update", auth, current)
    if saved.get("models_json") != current["models_json"]:
        raise ValueError("Write not confirmed")
    return {"raw": saved["models_json"]}


class Admin(BaseHTTPRequestHandler):
    def send(self, code, payload, kind="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        files = {
            "/": ("manager.html", "text/html"),
            "/ui.js": ("ui.js", "text/javascript"),
            "/usage.js": ("usage.js", "text/javascript"),
            "/ui.css": ("ui.css", "text/css"),
        }
        if self.path not in files or self.headers.get("Host") != self.server.host:
            return self.send_error(404)
        name, kind = files[self.path]
        self.send(200, Path(__file__).with_name(name).read_bytes(), kind)

    def do_POST(self):
        if (
            self.headers.get("Host") != self.server.host
            or self.headers.get("Origin") != "http://" + self.server.host
            or not secrets.compare_digest(
                self.headers.get("X-Manager", ""), self.server.token
            )
        ):
            return self.send_error(403)
        try:
            length = int(self.headers["Content-Length"])
            if not 0 < length < 4000000:
                raise ValueError()
            value = handle(self.path, json.loads(self.rfile.read(length)))
            self.send(200, json.dumps(value).encode())
        except Exception as exc:
            print("Manager request failed:", type(exc).__name__)
            self.send(
                400,
                b'{"error":"Check admin access, provider, prices and IDs. Reload if another admin edited this catalog."}',
            )


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 8765), Admin) as server:
        server.host = "127.0.0.1:8765"
        server.token = secrets.token_urlsafe(32)
        print(f"Open http://{server.host}/#{server.token}", flush=True)
        server.serve_forever()
