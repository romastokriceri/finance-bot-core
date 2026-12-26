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
_models_error_until = 0.0
_models_error_message = ""


class OmniRouterError(RuntimeError):
    pass


def configured() -> bool:
    return bool(config.OMNIROUTERS_API_KEY and config.OMNIROUTERS_BASE_URL)


def _url(path: str) -> str:
    return f"{config.OMNIROUTERS_BASE_URL.rstrip('/')}/{path.lstrip('/')}"


def _request_json(path: str, *, payload: dict | None = None, timeout: int = 30, retries: int | None = None) -> dict:
    body = json.dumps(payload).encode() if payload is not None else None
    headers = {
        "Authorization": f"Bearer {config.OMNIROUTERS_API_KEY}",
        "Content-Type": "application/json",
    }
    attempts = config.OMNIROUTERS_RETRIES if retries is None else max(0, retries)
    retryable_statuses = {408, 425, 429, 500, 502, 503, 504}
    for attempt in range(attempts + 1):
        request = urllib.request.Request(
            _url(path), data=body, headers=headers, method="POST" if body else "GET"
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                result = json.loads(response.read().decode())
            if not isinstance(result, dict):
                raise OmniRouterError("OmniRouters повернув не JSON-об'єкт.")
            return result
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:500]
            if exc.code not in retryable_statuses or attempt >= attempts:
                raise OmniRouterError(f"OmniRouters {exc.code}: {detail}") from exc
            log.warning("OmniRouters %s на %s, повтор %s/%s", exc.code, path, attempt + 1, attempts)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            if attempt >= attempts:
                raise OmniRouterError(f"OmniRouters недоступний: {exc}") from exc
            log.warning("OmniRouters помилка на %s, повтор %s/%s: %s", path, attempt + 1, attempts, exc)
        time.sleep(0.35 * (attempt + 1))
    raise OmniRouterError("OmniRouters не відповів.")


def available_models(*, force: bool = False) -> set[str]:
    global _models_cache, _models_error_until, _models_error_message
    now = time.monotonic()
    if not force and _models_cache is not None and now - _models_cache[0] < config.OMNIROUTERS_MODEL_REFRESH_SECONDS:
        return set(_models_cache[1])
    if not force and now < _models_error_until:
        raise OmniRouterError(_models_error_message or "OmniRouters тимчасово вимкнено після помилки.")
    try:
        payload = _request_json("/models", timeout=min(config.OMNIROUTERS_TEXT_TIMEOUT_SECONDS, 10))
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise OmniRouterError("OmniRouters /models не містить списку data.")
        model_ids = {str(row.get("id")) for row in rows if isinstance(row, dict) and row.get("id")}
        _models_cache = (now, model_ids)
        _models_error_until = 0.0
        _models_error_message = ""
        log.info("OmniRouters: доступно моделей %s", len(model_ids))
        return set(model_ids)
    except OmniRouterError as exc:
        _models_error_message = str(exc)
        _models_error_until = now + config.OMNIROUTERS_ERROR_COOLDOWN_SECONDS
        raise


def require_model(model: str) -> None:
    if not model:
        raise OmniRouterError("Модель OmniRouters не задана в .env.")
    if model not in available_models():
        raise OmniRouterError(f"Модель OmniRouters недоступна для цього ключа: {model}")


def chat_completion(model: str, messages: list[dict], *, temperature: float = 0.1) -> dict:
    require_model(model)
    return _request_json(
        "/chat/completions",
        payload={
            "model": model,
            "temperature": temperature,
            "max_tokens": 300,
            "messages": messages,
        },
        timeout=config.OMNIROUTERS_TEXT_TIMEOUT_SECONDS,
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
        with urllib.request.urlopen(request, timeout=config.OMNIROUTERS_AUDIO_TIMEOUT_SECONDS) as response:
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
        timeout=config.OMNIROUTERS_AUDIO_TIMEOUT_SECONDS,
    )
    content = payload.get("choices", [{}])[0].get("message", {}).get("content", "")
    if isinstance(content, list):
        content = " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    text = str(content or "").strip()
    if not text:
        raise OmniRouterError("OmniRouters audio chat не повернув текст.")
    return text
