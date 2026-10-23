"""Small OpenAI-compatible client for the configured OmniRouters gateway."""

from __future__ import annotations

import base64
import json
import logging
import secrets
import time
import urllib.error
import urllib.request

import config

log = logging.getLogger(__name__)

_models_cache: tuple[float, set[str]] | None = None


class OmniRouterError(RuntimeError):
    pass


def configured() -> bool:
    return bool(config.OMNIROUTERS_API_KEY and config.OMNIROUTERS_BASE_URL)


def _url(path: str) -> str:
    return f"{config.OMNIROUTERS_BASE_URL.rstrip('/')}/{path.lstrip('/')}"


def _request_json(path: str, *, payload: dict | None = None, timeout: int = 30) -> dict:
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {
        "Authorization": f"Bearer {config.OMNIROUTERS_API_KEY}",
        "Content-Type": "application/json",
    }
    request = urllib.request.Request(_url(path), data=body, headers=headers, method="POST" if body else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise OmniRouterError(f"OmniRouters {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise OmniRouterError(f"OmniRouters недоступний: {exc}") from exc
    if not isinstance(result, dict):
        raise OmniRouterError("OmniRouters повернув не JSON-об'єкт.")
    return result


def available_models(*, force: bool = False) -> set[str]:
    global _models_cache
    now = time.monotonic()
    if not force and _models_cache is not None and now - _models_cache[0] < config.OMNIROUTERS_MODEL_REFRESH_SECONDS:
        return set(_models_cache[1])
    payload = _request_json("/models", timeout=15)
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise OmniRouterError("OmniRouters /models не містить списку data.")
    model_ids = {str(row.get("id")) for row in rows if isinstance(row, dict) and row.get("id")}
    _models_cache = (now, model_ids)
    log.info("OmniRouters: доступно моделей %s", len(model_ids))
    return set(model_ids)


def require_model(model: str) -> None:
    if not model:
        raise OmniRouterError("Модель OmniRouters не задана в .env.")
    if model not in available_models():
        raise OmniRouterError(f"Модель OmniRouters недоступна для цього ключа: {model}")


def chat_completion(model: str, messages: list[dict], *, temperature: float = 0.1) -> dict:
    require_model(model)
    return _request_json(
        "/chat/completions",
        payload={"model": model, "temperature": temperature, "messages": messages},
        timeout=30,
    )


def _multipart(fields: dict[str, str], name: str, filename: str, content_type: str, data: bytes) -> tuple[bytes, str]:
    boundary = f"----finance-bot-{secrets.token_hex(12)}"
    chunks: list[bytes] = []
    for key, value in fields.items():
        chunks.extend(
            [
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode(),
                value.encode(),
                b"\r\n",
            ]
        )
    chunks.extend(
        [
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'.encode(),
            f"Content-Type: {content_type}\r\n\r\n".encode(),
            data,
            b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
    )
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def transcribe(model: str, path: str, *, language: str | None, prompt: str) -> str:
    require_model(model)
    with open(path, "rb") as audio_file:
        data = audio_file.read()
    fields = {"model": model, "prompt": prompt}
    if language and language != "auto":
        fields["language"] = language
    body, content_type = _multipart(fields, "file", "audio.wav", "audio/wav", data)
    request = urllib.request.Request(
        _url("/audio/transcriptions"),
        data=body,
        headers={
            "Authorization": f"Bearer {config.OMNIROUTERS_API_KEY}",
            "Content-Type": content_type,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            result = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise OmniRouterError(f"OmniRouters audio {exc.code}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise OmniRouterError(f"OmniRouters audio недоступний: {exc}") from exc
    text = (result.get("text") or "").strip() if isinstance(result, dict) else ""
    if not text:
        raise OmniRouterError("OmniRouters audio не повернув текст.")
    return text


def audio_chat(model: str, path: str, *, prompt: str) -> str:
    """Optional audio-native fallback for gateways exposing input_audio in chat."""
    require_model(model)
    with open(path, "rb") as audio_file:
        encoded = base64.b64encode(audio_file.read()).decode("ascii")
    payload = _request_json(
        "/chat/completions",
        payload={
            "model": model,
            "temperature": 0.0,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "input_audio", "input_audio": {"data": encoded, "format": "wav"}},
                    ],
                }
            ],
        },
        timeout=45,
    )
    content = payload.get("choices", [{}])[0].get("message", {}).get("content", "")
    if isinstance(content, list):
        content = " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    text = str(content or "").strip()
    if not text:
        raise OmniRouterError("OmniRouters audio chat не повернув текст.")
    return text
