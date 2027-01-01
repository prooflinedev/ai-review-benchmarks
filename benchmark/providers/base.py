"""Common provider contract and structured request/response models."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ProviderRequest:
    execution_id: int
    experiment_id: int
    case_snapshot_id: int
    provider_config_id: int
    case_id: str
    title: str
    body: str
    patch: str
    evidence: str | None
    source_commit: str | None
    base_commit: str | None
    head_commit: str | None
    model: str
    settings: dict = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ProviderResponse:
    raw_response: str
    provider_request_id: str | None
    model: str
    response_format: str
    http_status: int | None
    duration_ms: int
    metadata: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ProviderFailure(Exception):
    error_code: str
    error_message: str
    http_status: int | None = None
    retry_after_at: int | None = None
    provider_request_id: str | None = None
    metadata: dict = field(default_factory=dict)

    def __str__(self):
        return self.error_message


class ProviderMalformedResponseError(ProviderFailure):
    """Raised when a provider returned a response that cannot be used."""


class Provider(ABC):
    @property
    @abstractmethod
    def name(self):
        """Return the provider registry identity."""

    @property
    @abstractmethod
    def model(self):
        """Return the provider model identity."""

    @abstractmethod
    def execute(self, request):
        """Execute a review request and return ProviderResponse."""
