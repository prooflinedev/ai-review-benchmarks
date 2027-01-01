"""Deterministic fake provider for tests and local lifecycle simulation."""

from .base import (
    Provider,
    ProviderFailure,
    ProviderMalformedResponseError,
    ProviderResponse,
)


class FakeProvider(Provider):
    def __init__(
        self,
        name="fake",
        model="fake-model",
        outcome="success",
        predefined_responses=None,
        duration_ms=0,
        metadata=None,
    ):
        self._name = name
        self._model = model
        self.outcome = outcome
        self.predefined_responses = predefined_responses or {}
        self.duration_ms = duration_ms
        self.metadata = metadata or {}

    @property
    def name(self):
        return self._name

    @property
    def model(self):
        return self._model

    def execute(self, request):
        configured = self.predefined_responses.get(self.outcome)
        if configured is not None:
            if isinstance(configured, ProviderFailure):
                raise configured
            if isinstance(configured, ProviderResponse):
                return configured
            if isinstance(configured, dict):
                return ProviderResponse(
                    raw_response=configured["raw_response"],
                    provider_request_id=configured.get("provider_request_id"),
                    model=configured.get("model", request.model),
                    response_format=configured.get(
                        "response_format", "json"
                    ),
                    http_status=configured.get("http_status"),
                    duration_ms=configured.get(
                        "duration_ms", self.duration_ms
                    ),
                    metadata=configured.get("metadata", self.metadata),
                )
        if self.outcome == "success":
            return ProviderResponse(
                raw_response='{"findings":[]}',
                provider_request_id="fake-request",
                model=request.model,
                response_format="json",
                http_status=200,
                duration_ms=self.duration_ms,
                metadata=dict(self.metadata),
            )
        failures = {
            "temporary": ProviderFailure(
                "TEMPORARY_FAILURE",
                "temporary provider failure",
                http_status=503,
            ),
            "rate_limit": ProviderFailure(
                "429",
                "rate limited",
                http_status=429,
                retry_after_at=200,
            ),
            "quota_exhausted": ProviderFailure(
                "INSUFFICIENT_QUOTA",
                "quota exhausted",
                http_status=402,
                retry_after_at=300,
            ),
            "authorization": ProviderFailure(
                "UNAUTHORIZED",
                "authorization failed",
                http_status=401,
            ),
            "invalid_request": ProviderFailure(
                "INVALID_REQUEST",
                "invalid request",
                http_status=400,
            ),
            "timeout": ProviderFailure(
                "TIMEOUT",
                "provider timed out",
                http_status=408,
            ),
            "malformed": ProviderMalformedResponseError(
                "MALFORMED_RESPONSE",
                "provider returned malformed response",
            ),
        }
        if self.outcome in failures:
            raise failures[self.outcome]
        raise ProviderFailure(
            "UNKNOWN",
            f"unknown fake outcome: {self.outcome}",
        )
