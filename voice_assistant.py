import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from datetime import datetime
from http import HTTPStatus
from urllib.parse import urlsplit
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"
TEMPLATES_DIR = ROOT / "templates"
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.getenv("OLLAMA_MODEL", "muse-glimmer")
OPENABLE_APPS = {
    "calculator": "Calculator",
    "notes": "Notes",
    "calendar": "Calendar",
}


def match_local_command(text, now=None):
    normalized = re.sub(r"^hey\s+robin[:,]?\s*", "", text.strip().casefold())
    normalized = re.sub(r"[?.!,]+$", "", normalized).strip()
    current_time = now or datetime.now().astimezone()

    if normalized in {"what time is it", "tell me the time", "what's the time", "time"}:
        return {"reply": f"It's {current_time.strftime('%-I:%M %p')}."}
    if normalized in {
        "what's the date",
        "what is the date",
        "what day is it",
        "what's today's date",
        "what is today's date",
        "today's date",
    }:
        return {"reply": f"Today is {current_time.strftime('%A, %B %-d, %Y')}."}

    match = re.fullmatch(
        r"(?:please\s+)?(?:open|launch|start)\s+(calculator|notes|calendar)(?:\s+app)?",
        normalized,
    )
    if match:
        app = OPENABLE_APPS[match.group(1)]
        return {"action": {"type": "open_app", "app": app}}
    return None


def open_allowed_app(app):
    if app not in OPENABLE_APPS.values():
        raise ValueError("That app is not on Robin's allowlist.")
    subprocess.run(["open", "-a", app], check=True, capture_output=True, text=True, timeout=10)


def ollama_request(path, payload=None, timeout=300):
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(
        f"{OLLAMA_URL}{path}",
        data=data,
        headers=headers,
        method="POST" if payload is not None else "GET",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def ollama_chat(messages):
    payload = {
        "model": MODEL,
        "messages": messages,
        "stream": False,
    }
    return ollama_request("/api/chat", payload)


class AssistantHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/":
            self.send_html(TEMPLATES_DIR / "index.html")
            return
        if path == "/api/health":
            try:
                ollama_request("/api/tags", timeout=5)
                status = "ready"
                code = HTTPStatus.OK
            except (urllib.error.URLError, TimeoutError):
                status = "ollama-unavailable"
                code = HTTPStatus.SERVICE_UNAVAILABLE
            self.send_json(code, {"status": status, "model": MODEL})
            return
        if path.startswith("/static/"):
            super().do_GET()
            return
        self.send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def send_html(self, file_path):
        body = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in {"/api/chat", "/api/action"}:
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return

        try:
            host = urlsplit(f"http://{self.headers.get('Host', '')}")
            allowed_hosts = {"127.0.0.1", "localhost"}
            if host.hostname not in allowed_hosts or host.port != self.server.server_port:
                self.send_json(HTTPStatus.FORBIDDEN, {"error": "Local requests only"})
                return
            origin = self.headers.get("Origin")
            if origin:
                origin_url = urlsplit(origin)
                if (
                    origin_url.scheme != "http"
                    or origin_url.hostname not in allowed_hosts
                    or origin_url.port != self.server.server_port
                ):
                    self.send_json(HTTPStatus.FORBIDDEN, {"error": "Requests must come from Robin's local UI"})
                    return

            content_length = int(self.headers.get("Content-Length", "0"))
            if content_length > 16_384:
                self.send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Request is too large"})
                return
            request_body = json.loads(self.rfile.read(content_length) or b"{}")
            if path == "/api/action":
                action = request_body.get("action")
                if not isinstance(action, dict) or action.get("type") != "open_app":
                    self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Unsupported action"})
                    return
                app = action.get("app")
                if request_body.get("confirmed") is not True:
                    self.send_json(HTTPStatus.FORBIDDEN, {"error": "Confirmation is required"})
                    return
                try:
                    open_allowed_app(app)
                except ValueError as error:
                    self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                    return
                self.send_json(HTTPStatus.OK, {"reply": f"Opened {app}."})
                return

            message = str(request_body.get("message", "")).strip()
            if not message:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Message is required"})
                return

            local_command = match_local_command(message)
            if local_command:
                if "action" in local_command:
                    app = local_command["action"]["app"]
                    local_command["reply"] = f"I can open {app}. Should I do that?"
                self.send_json(HTTPStatus.OK, {**local_command, "model": MODEL})
                return

            history = request_body.get("history", [])
            if not isinstance(history, list):
                history = []
            messages = [
                {"role": "system", "content": "You are Robin, a helpful, concise voice assistant. Give clear answers in natural speech. Do not claim to control the device except for the explicitly supported tasks."}
            ]
            for item in history[-12:]:
                if isinstance(item, dict) and item.get("role") in ("user", "assistant"):
                    content = str(item.get("content", "")).strip()
                    if content:
                        messages.append({"role": item["role"], "content": content})
            messages.append({"role": "user", "content": message})

            result = ollama_chat(messages)
            reply = result.get("message", {}).get("content", "").strip()
            if not reply:
                reply = "I could not generate a response."
            self.send_json(HTTPStatus.OK, {"reply": reply, "model": MODEL})
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            self.send_json(error.code, {"error": f"Ollama request failed: {detail}"})
        except (urllib.error.URLError, TimeoutError) as error:
            self.send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"error": f"Could not reach Ollama at {OLLAMA_URL}: {error}"},
            )
        except Exception as error:
            self.send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(error)})


def run(host="127.0.0.1", port=8080):
    server = ThreadingHTTPServer((host, port), AssistantHandler)
    print(f"Voice assistant running at http://{host}:{port}")
    print(f"Ollama model: {MODEL}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    run()
