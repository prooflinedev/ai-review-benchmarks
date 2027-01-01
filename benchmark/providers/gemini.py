"""Google Gemini provider adapter."""

import os
import time
from pathlib import Path
from email.utils import parsedate_to_datetime
from datetime import timezone

from .base import (
    Provider,
    ProviderFailure,
    ProviderMalformedResponseError,
    ProviderResponse,
)


DEFAULT_GEMINI_MODEL = "gemini-2.0-flash"


def _load_dotenv():
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    dotenv_path = Path(__file__).resolve().parents[2] / ".env"
    load_dotenv(dotenv_path=dotenv_path)


def _retry_after_epoch(value, now):
    if value is None:
        return None
    try:
        seconds = int(value)
        if seconds >= 0:
            return now + seconds
    except (TypeError, ValueError):
        pass
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp())
    except (TypeError, ValueError, OverflowError):
        return None


def _error_code(error):
    details = getattr(error, "details", None)
    if isinstance(details, dict):
        stack = [details]
        while stack:
            value = stack.pop()
            if isinstance(value, dict):
                reason = value.get("reason")
                if reason:
                    return str(reason)
                stack.extend(value.values())
            elif isinstance(value, list):
                stack.extend(value)
    status = getattr(error, "status", None)
    if status is not None:
        return str(status)
    code = getattr(error, "code", None)
    if code is not None and not isinstance(code, int):
        return str(code)
    for value in (
        getattr(error, "status_code", None),
        code,
    ):
        if value is not None:
            return str(value)
    response = getattr(error, "response", None)
    if response is not None:
        return str(getattr(response, "status_code", "") or "")
    return "UNKNOWN"


def _http_status(error):
    status = getattr(error, "status_code", None)
    if status is None:
        status = getattr(error, "code", None)
    if isinstance(status, int):
        return status
    response = getattr(error, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def _error_message(error):
    message = getattr(error, "message", None)
    if message:
        return str(message)
    return str(error) or "Gemini request failed."


def _retry_after(error, now):
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    value = headers.get("retry-after") or headers.get("Retry-After")
    return _retry_after_epoch(value, now)


def _metadata(response):
    metadata = {}
    for name in ("response_id", "model_version", "usage_metadata"):
        value = getattr(response, name, None)
        if value is not None:
            metadata[name] = (
                value.model_dump()
                if hasattr(value, "model_dump")
                else str(value)
            )
    return metadata


class GeminiProvider(Provider):
    def __init__(
        self,
        model=None,
        api_key=None,
        client_factory=None,
        name="gemini",
    ):
        _load_dotenv()
        self._name = name
        self._model = model or os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
        self._api_key = api_key
        self._client_factory = client_factory
        self._client = None

    @property
    def name(self):
        return self._name

    @property
    def model(self):
        return self._model

    def _get_client(self):
        if self._client is not None:
            return self._client
        api_key = self._api_key or os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise ProviderFailure(
                "MISSING_API_KEY",
                "GEMINI_API_KEY is not configured.",
                http_status=401,
            )
        try:
            if self._client_factory is not None:
                self._client = self._client_factory(api_key)
            else:
                from google import genai
                self._client = genai.Client(api_key=api_key)
        except ProviderFailure:
            raise
        except ImportError as error:
            raise ProviderFailure(
                "DEPENDENCY_MISSING",
                "google-genai is required for GeminiProvider.",
            ) from error
        except Exception as error:
            raise ProviderFailure(
                "CLIENT_INITIALIZATION_FAILED",
                "Gemini client initialization failed.",
                http_status=503,
                metadata={
                    "original_exception_type": type(error).__name__,
                },
            ) from None
        return self._client

    def _prompt(self, request):
        evidence = request.evidence or "None"
        source_commit = request.source_commit or "None"
        base_commit = request.base_commit or "None"
        head_commit = request.head_commit or "None"
        return (
            "Perform a code review for this benchmark case. "
            "Return a JSON object containing a findings array. "
            "Do not normalize findings or calculate scores.\n\n"
            f"Case ID: {request.case_id}\n"
            f"Title: {request.title}\n"
            f"Description/body:\n{request.body}\n\n"
            f"Patch:\n{request.patch}\n\n"
            f"Evidence:\n{evidence}\n\n"
            f"Source commit: {source_commit}\n"
            f"Base commit: {base_commit}\n"
            f"Head commit: {head_commit}\n"
        )

    def execute(self, request):
        client = self._get_client()
        config = dict(request.settings)
        config["response_mime_type"] = "application/json"
        started = time.monotonic()
        try:
            response = client.models.generate_content(
                model=self._model,
                contents=self._prompt(request),
                config=config,
            )
        except ProviderFailure:
            raise
        except Exception as error:
            now = int(time.time())
            status = _http_status(error)
            code = _error_code(error)
            message = _error_message(error)
            if isinstance(error, TimeoutError) or code.upper() in {
                "TIMEOUT", "DEADLINE_EXCEEDED"
            }:
                code = "TIMEOUT"
                status = status or 408
            elif isinstance(error, ConnectionError):
                code = "NETWORK_ERROR"
                status = status or 503
            if status == 429:
                code = "RATE_LIMIT" if code == "UNKNOWN" else code
            elif status in {401, 403}:
                code = "AUTHORIZATION"
            elif status in {400, 422}:
                code = "INVALID_REQUEST"
            elif status is not None and 500 <= status <= 599:
                code = "SERVER_ERROR"
            raise ProviderFailure(
                code,
                message,
                http_status=status,
                retry_after_at=_retry_after(error, now),
            ) from error
        raw_response = getattr(response, "text", None)
        if not isinstance(raw_response, str) or not raw_response:
            raise ProviderMalformedResponseError(
                "MALFORMED_RESPONSE",
                "Gemini response did not contain text.",
            )
        duration_ms = int((time.monotonic() - started) * 1000)
        request_id = getattr(response, "response_id", None)
        model = (
            getattr(response, "model_version", None)
            or self._model
        )
        return ProviderResponse(
            raw_response=raw_response,
            provider_request_id=request_id,
            model=model,
            response_format="json",
            http_status=200,
            duration_ms=duration_ms,
            metadata=_metadata(response),
        )
