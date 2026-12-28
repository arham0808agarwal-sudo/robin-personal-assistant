import hashlib
import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import certifi

from robin_config import API_TIMEOUT_SECONDS
from robin_errors import RobinApiError


API_BASE_URL = "ROBIN_API_BASE_URL"
API_KEY = "ROBIN_API_KEY"
API_MODEL = "ROBIN_API_MODEL"
API_DEFAULT_BASE_URL = "http://127.0.0.1:31415/v1"
API_MODELS_CACHE_TTL_SECONDS = 300

_api_models_cache: tuple[str, str, float, tuple[str, ...]] | None = None
_api_models_cache_lock = threading.Lock()


def api_is_configured() -> bool:
    return bool(os.environ.get(API_KEY, "").strip())


def api_request(path: str, payload: dict | None = None) -> dict:
    key = os.environ.get(API_KEY, "").strip()
    if not key:
        raise RobinApiError(f"Set {API_KEY} to enable the API.")

    base_url = os.environ.get(API_BASE_URL, API_DEFAULT_BASE_URL).rstrip("/")
    try:
        parsed_url = urllib.parse.urlsplit(base_url)
    except ValueError as error:
        raise RobinApiError(f"{API_BASE_URL} is not a valid URL.") from error
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.hostname:
        raise RobinApiError(f"{API_BASE_URL} must be an HTTP(S) URL.")
    if parsed_url.scheme == "http" and parsed_url.hostname not in {
        "localhost",
        "127.0.0.1",
        "::1",
    }:
        raise RobinApiError("Use HTTPS for non-local API endpoints.")

    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {key}",
    }
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url}/{path.lstrip('/')}",
        data=data,
        headers=headers,
        method="POST" if payload is not None else "GET",
    )
    try:
        if parsed_url.scheme == "https":
            ca_file = os.environ.get("SSL_CERT_FILE") or certifi.where()
            context = ssl.create_default_context(cafile=ca_file)
            response = urllib.request.urlopen(
                request,
                timeout=API_TIMEOUT_SECONDS,
                context=context,
            )
        else:
            response = urllib.request.urlopen(request, timeout=API_TIMEOUT_SECONDS)
        with response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        # Redact API key from error details - never expose in logs
        detail = detail.replace(key, "[REDACTED]")
        detail = detail.replace(API_KEY, "[REDACTED]")
        # Also redact from URL if accidentally included
        import re
        detail = re.sub(rf'["\']?{API_KEY}["\']?', '[REDACTED]', detail)
        detail = detail[:500]
        try:
            error_payload = json.loads(detail).get("error", {})
        except (json.JSONDecodeError, AttributeError):
            error_payload = {}
        error_code = error_payload.get("code") if isinstance(error_payload, dict) else None
        raise RobinApiError(
            f"API request failed ({error.code}): {detail}",
            status_code=error.code,
            error_code=error_code if isinstance(error_code, str) else None,
        ) from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise RobinApiError(f"Could not reach the API at {base_url}: {error}") from error
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise RobinApiError("The API returned invalid JSON.") from error
    if not isinstance(result, dict):
        raise RobinApiError("The API returned an invalid response.")
    return result


def api_models(request_func=api_request) -> list[str]:
    global _api_models_cache
    base_url = os.environ.get(API_BASE_URL, API_DEFAULT_BASE_URL).rstrip("/")
    key_fingerprint = hashlib.sha256(
        os.environ.get(API_KEY, "").strip().encode("utf-8")
    ).hexdigest()
    now = time.monotonic()

    with _api_models_cache_lock:
        if _api_models_cache is not None:
            cached_base_url, cached_key, cached_at, cached_models = _api_models_cache
            if (
                cached_base_url == base_url
                and cached_key == key_fingerprint
                and now - cached_at < API_MODELS_CACHE_TTL_SECONDS
            ):
                return list(cached_models)

        response = request_func("models")
        data = response.get("data")
        models = list(dict.fromkeys(
            item["id"]
            for item in data
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
        )) if isinstance(data, list) else []
        if not models:
            raise RobinApiError("FreeLLMAPI did not return any available model IDs.")

        _api_models_cache = (base_url, key_fingerprint, now, tuple(models))
        return models


def api_model(request_func=api_request) -> str:
    models = api_models(request_func=request_func)
    requested_model = os.environ.get(API_MODEL, "").strip()
    if requested_model and requested_model.casefold() != "auto":
        if requested_model in models:
            return requested_model
        available = ", ".join(models[:50])
        raise RobinApiError(
            f"Model {requested_model!r} is not listed by FreeLLMAPI. "
            f"Available IDs: {available}. Set {API_MODEL} to an exact listed ID."
        )
    if len(models) == 1:
        return models[0]
    available = ", ".join(models[:50])
    raise RobinApiError(
        f"FreeLLMAPI lists multiple models ({available}). "
        f"Set {API_MODEL} to the exact ID Robin should use."
    )


def api_chat_completion(
    messages: list[dict],
    model: str,
    api_tools: list[dict],
    request_func=api_request,
) -> dict:
    response = request_func(
        "chat/completions",
        {
            "model": model,
            "messages": messages,
            "tools": api_tools,
            "tool_choice": "auto",
        },
    )
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise RobinApiError("The API returned no chat completion.")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise RobinApiError("The API returned an invalid assistant message.")
    return message


def run_api_turn(
    messages: list[dict],
    tools: dict,
    api_tools: list[dict],
    model_func=api_model,
    chat_completion_func=None,
) -> str:
    model = model_func()
    if chat_completion_func is None:
        chat_completion_func = lambda msgs, selected_model: api_chat_completion(
            msgs,
            selected_model,
            api_tools,
        )

    import subprocess

    for _ in range(6):
        response = chat_completion_func(messages, model)
        tool_calls = response.get("tool_calls") or []
        content = response.get("content")
        if content is None:
            content = ""
        if not isinstance(content, str) or not isinstance(tool_calls, list):
            raise RobinApiError("The API returned an invalid assistant message.")
        for tool_call in tool_calls:
            if not isinstance(tool_call, dict):
                raise RobinApiError("The API returned an invalid tool call.")
            if not isinstance(tool_call.get("id"), str) or not tool_call["id"]:
                tool_call["id"] = f"call_{uuid.uuid4().hex}"
        assistant_message: dict[str, object] = {
            "role": "assistant",
            "content": content,
        }
        if tool_calls:
            assistant_message["tool_calls"] = tool_calls
        messages.append(assistant_message)

        if not tool_calls:
            return content.strip() or "I couldn't generate a response."

        for tool_call in tool_calls:
            if not isinstance(tool_call, dict):
                raise RobinApiError("The API returned an invalid tool call.")
            function = tool_call.get("function", {})
            if not isinstance(function, dict):
                raise RobinApiError("The API returned an invalid tool call.")
            name = function.get("name")
            call_id = tool_call["id"]
            if not isinstance(name, str) or not isinstance(call_id, str):
                raise RobinApiError("The API returned an invalid tool call.")
            try:
                arguments = function.get("arguments", {})
                if isinstance(arguments, str):
                    arguments = json.loads(arguments)
                if not isinstance(arguments, dict):
                    raise ValueError("Tool arguments must be a JSON object.")
                if name not in tools:
                    raise ValueError(f"Unsupported tool: {name}")
                result = tools[name](**arguments)
            except (
                RobinApiError,
                TypeError,
                ValueError,
                OSError,
                subprocess.SubprocessError,
            ) as error:
                result = f"Error: {error}"
            messages.append({
                "role": "tool",
                "tool_call_id": call_id,
                "name": name,
                "content": str(result),
            })
    raise RobinApiError("Robin reached the API tool-call limit for this request.")


def sync_api_turn_to_ollama(
    api_messages: list[dict],
    start: int,
    ollama_messages: list,
) -> None:
    for message in api_messages[start:]:
        if message.get("role") == "assistant" and message.get("content"):
            ollama_messages.append({"role": "assistant", "content": message["content"]})
        elif message.get("role") == "tool":
            ollama_messages.append({
                "role": "assistant",
                "content": f"{message.get('name', 'Tool')} result: {message.get('content', '')}",
            })
