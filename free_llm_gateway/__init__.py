"""Free LLM Gateway: an OpenAI-compatible proxy with provider fallback.

Point any OpenAI-compatible client at this server and it forwards chat
completion requests to a chain of free-tier providers (MegaSeek, Groq,
OpenRouter free models, Cloudflare Workers AI, or any OpenAI-compatible
endpoint you configure). When a provider is rate-limited (HTTP 429) or
errors out, the request automatically falls through to the next provider
in the chain, so a single exhausted free quota does not break your app.

Only the Python standard library is required.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional

__version__ = "0.2.0"


@dataclass
class Provider:
    """One upstream OpenAI-compatible endpoint."""

    name: str
    base_url: str
    api_key: str = ""
    model: str = ""  # if set, overrides the requested model
    extra_headers: dict[str, str] = field(default_factory=dict)

    def chat_completions_url(self) -> str:
        return self.base_url.rstrip("/") + "/chat/completions"


# Built-in free-tier providers. Each is enabled by setting its API key
# in the environment; order defines the fallback chain.
BUILTIN_PROVIDERS: list[dict[str, str]] = [
    {
        "name": "megaseek",
        "base_url": "https://api.megaseek.dev/v1",
        "env_key": "MEGASEEK_API_KEY",
        "model": "deepseek-v4.1-flash",
    },
    {
        "name": "groq",
        "base_url": "https://api.groq.com/openai/v1",
        "env_key": "GROQ_API_KEY",
        "model": "llama-3.3-70b-versatile",
    },
    {
        "name": "openrouter",
        "base_url": "https://openrouter.ai/api/v1",
        "env_key": "OPENROUTER_API_KEY",
        "model": "deepseek/deepseek-chat-v3-0324:free",
    },
    {
        "name": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "env_key": "GEMINI_API_KEY",
        "model": "gemini-2.5-flash-lite",
    },
]


def load_providers(env: Optional[dict[str, str]] = None) -> list[Provider]:
    """Build the provider chain from environment variables.

    Built-in providers are included when their API key env var is set.
    ``FREE_LLM_PROVIDERS`` may hold a JSON list of custom providers:
    ``[{"name": "...", "base_url": "...", "api_key": "...", "model": "..."}]``
    Custom providers are tried before the built-ins.
    """
    env = os.environ if env is None else env
    providers: list[Provider] = []

    custom = env.get("FREE_LLM_PROVIDERS", "").strip()
    if custom:
        for item in json.loads(custom):
            providers.append(
                Provider(
                    name=item["name"],
                    base_url=item["base_url"],
                    api_key=item.get("api_key", ""),
                    model=item.get("model", ""),
                    extra_headers=item.get("extra_headers", {}),
                )
            )

    for spec in BUILTIN_PROVIDERS:
        key = env.get(spec["env_key"], "").strip()
        if key:
            providers.append(
                Provider(
                    name=spec["name"],
                    base_url=spec["base_url"],
                    api_key=key,
                    model=env.get(spec["env_key"] + "_MODEL", spec["model"]),
                )
            )
    return providers


class ProviderError(Exception):
    def __init__(self, provider: str, status: int, body: str):
        super().__init__(f"{provider} returned HTTP {status}: {body[:200]}")
        self.provider = provider
        self.status = status
        self.body = body


def _provider_request(
    provider: Provider, payload: dict[str, Any], stream: bool
) -> urllib.request.Request:
    body = dict(payload)
    if provider.model:
        body["model"] = provider.model
    if stream:
        body["stream"] = True
    else:
        body.pop("stream", None)
    headers = {"Content-Type": "application/json", **provider.extra_headers}
    if provider.api_key:
        headers["Authorization"] = f"Bearer {provider.api_key}"
    return urllib.request.Request(
        provider.chat_completions_url(),
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )


def call_provider(
    provider: Provider, payload: dict[str, Any], timeout: float = 60.0
) -> dict[str, Any]:
    """Send one chat-completion request to a provider."""
    request = _provider_request(provider, payload, stream=False)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise ProviderError(
            provider.name, exc.code, exc.read().decode("utf-8", "replace")
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ProviderError(provider.name, 0, str(exc)) from exc


def open_provider_stream(
    provider: Provider, payload: dict[str, Any], timeout: float = 60.0
):
    """Open a streaming chat-completion; caller reads SSE lines and closes."""
    request = _provider_request(provider, payload, stream=True)
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise ProviderError(
            provider.name, exc.code, exc.read().decode("utf-8", "replace")
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ProviderError(provider.name, 0, str(exc)) from exc


def chat_completion_stream(
    providers: list[Provider], payload: dict[str, Any], timeout: float = 60.0
):
    """Open a stream on the first provider that accepts; return (response, name).

    Fallback happens before any bytes are sent to the client, so a
    rate-limited provider never produces a half-written stream.
    """
    if not providers:
        raise ProviderError("gateway", 503, "no providers configured")
    errors: list[ProviderError] = []
    for provider in providers:
        try:
            return open_provider_stream(provider, payload, timeout=timeout), provider.name
        except ProviderError as exc:
            errors.append(exc)
            if exc.status not in FALLBACK_STATUSES:
                raise
    raise errors[-1]


# Statuses worth falling through to the next provider for: rate limits,
# quota/auth problems on that provider, and upstream outages. A 400 means
# the request itself is bad, so retrying elsewhere will not help.
FALLBACK_STATUSES = {0, 401, 403, 404, 408, 429, 500, 502, 503, 504}


def chat_completion(
    providers: list[Provider], payload: dict[str, Any], timeout: float = 60.0
) -> tuple[dict[str, Any], str]:
    """Try providers in order; return (response, provider_name)."""
    if not providers:
        raise ProviderError("gateway", 503, "no providers configured")
    errors: list[ProviderError] = []
    for provider in providers:
        try:
            return call_provider(provider, payload, timeout=timeout), provider.name
        except ProviderError as exc:
            errors.append(exc)
            if exc.status not in FALLBACK_STATUSES:
                raise
    raise errors[-1]


def make_handler(providers: list[Provider], gateway_key: str = ""):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:  # keep stdout clean
            pass

        def _send_json(self, status: int, obj: dict[str, Any]) -> None:
            data = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            if not gateway_key:
                return True
            return self.headers.get("Authorization", "") == f"Bearer {gateway_key}"

        def do_GET(self) -> None:
            if self.path in ("/health", "/healthz"):
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "version": __version__,
                        "providers": [p.name for p in providers],
                    },
                )
            elif self.path == "/v1/models":
                self._send_json(
                    200,
                    {
                        "object": "list",
                        "data": [
                            {"id": p.model or p.name, "object": "model", "owned_by": p.name}
                            for p in providers
                        ],
                    },
                )
            else:
                self._send_json(404, {"error": {"message": "not found"}})

        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self._send_json(404, {"error": {"message": "not found"}})
                return
            if not self._authorized():
                self._send_json(401, {"error": {"message": "invalid gateway key"}})
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._send_json(400, {"error": {"message": "invalid JSON body"}})
                return
            if payload.get("stream"):
                try:
                    upstream, provider_name = chat_completion_stream(providers, payload)
                except ProviderError as exc:
                    status = exc.status if 400 <= exc.status < 600 else 502
                    self._send_json(
                        status,
                        {"error": {"message": str(exc), "provider": exc.provider}},
                    )
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-Gateway-Provider", provider_name)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    for line in upstream:
                        if not line:
                            continue
                        chunk = line if line.endswith(b"\n") else line + b"\n"
                        self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    upstream.close()
                    try:
                        self.wfile.write(b"0\r\n\r\n")
                        self.wfile.flush()
                    except OSError:
                        pass
                return
            try:
                result, provider_name = chat_completion(providers, payload)
            except ProviderError as exc:
                status = exc.status if 400 <= exc.status < 600 else 502
                self._send_json(
                    status,
                    {"error": {"message": str(exc), "provider": exc.provider}},
                )
                return
            result.setdefault("x_gateway_provider", provider_name)
            self._send_json(200, result)

    return Handler


def main() -> None:
    providers = load_providers()
    if not providers:
        raise SystemExit(
            "No providers configured. Set at least one API key, e.g. "
            "MEGASEEK_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY or GEMINI_API_KEY."
        )
    host = os.environ.get("FREE_LLM_HOST", "127.0.0.1")
    port = int(os.environ.get("FREE_LLM_PORT", "8787"))
    gateway_key = os.environ.get("FREE_LLM_GATEWAY_KEY", "")
    server = ThreadingHTTPServer((host, port), make_handler(providers, gateway_key))
    print(f"free-llm-gateway {__version__} on http://{host}:{port}")
    print("fallback chain:", " -> ".join(p.name for p in providers))
    server.serve_forever()


if __name__ == "__main__":
    main()
