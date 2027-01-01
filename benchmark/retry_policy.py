"""Failure classification and deterministic retry scheduling."""

from dataclasses import dataclass


TEMPORARY = "TEMPORARY"
RATE_LIMITED = "RATE_LIMITED"
QUOTA_EXHAUSTED = "QUOTA_EXHAUSTED"
AUTHORIZATION = "AUTHORIZATION"
INVALID_REQUEST = "INVALID_REQUEST"
PERMANENT_PROVIDER = "PERMANENT_PROVIDER"
UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class RetryDecision:
    retryable: bool
    classification: str
    retry_at: int | None
    reason: str | None


class RetryPolicy:
    def __init__(
        self,
        max_retries=3,
        base_delay=1,
        max_delay=3600,
        jitter=None,
    ):
        if max_retries < 0:
            raise ValueError("max_retries cannot be negative.")
        if base_delay < 0 or max_delay < 0:
            raise ValueError("Retry delays cannot be negative.")
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.jitter = jitter

    def classify(
        self,
        error_code=None,
        http_status=None,
        error_message=None,
    ):
        code = str(error_code or "").upper()
        message = str(error_message or "").lower()
        if (
            http_status == 402
            or code in {
                "QUOTA_EXHAUSTED", "INSUFFICIENT_QUOTA", "402",
                "BILLING_HARD_LIMIT",
            }
            or "insufficient quota" in message
            or "quota exhausted" in message
        ):
            return QUOTA_EXHAUSTED
        if http_status == 429 or code in {
            "RATE_LIMITED", "RATE_LIMIT", "429", "TOO_MANY_REQUESTS"
        }:
            return RATE_LIMITED
        if http_status in {401, 403} or code in {
            "UNAUTHORIZED", "FORBIDDEN", "AUTHENTICATION", "AUTHORIZATION",
            "401", "403",
        }:
            return AUTHORIZATION
        if http_status in {400, 422} or code in {
            "INVALID_REQUEST", "BAD_REQUEST", "VALIDATION_ERROR", "400",
            "422",
        }:
            return INVALID_REQUEST
        if http_status in {408, 409, 425, 429} or code in {
            "TIMEOUT", "REQUEST_TIMEOUT", "CONNECTION_ERROR",
            "NETWORK_ERROR", "TEMPORARY_FAILURE", "408", "409", "425",
        }:
            return TEMPORARY
        if http_status in {500, 502, 503, 504} or code in {
            "INTERNAL_ERROR", "BAD_GATEWAY", "SERVICE_UNAVAILABLE",
            "GATEWAY_TIMEOUT", "500", "502", "503", "504",
        }:
            return TEMPORARY
        if http_status is not None and 500 <= http_status <= 599:
            return PERMANENT_PROVIDER
        if code in {"NOT_IMPLEMENTED", "PERMANENT_FAILURE", "501", "505"}:
            return PERMANENT_PROVIDER
        return UNKNOWN

    def decide(
        self,
        attempt_number,
        classification,
        now,
        retry_after_at=None,
    ):
        retries_used = attempt_number - 1
        if (
            classification not in {TEMPORARY, RATE_LIMITED, QUOTA_EXHAUSTED}
            or retries_used >= self.max_retries
        ):
            return RetryDecision(
                False,
                classification,
                None,
                "No automatic retry for this failure.",
            )
        exponent = max(0, attempt_number - 1)
        delay = min(self.base_delay * (2 ** exponent), self.max_delay)
        if self.jitter is not None:
            delay = self.jitter(delay)
        delay = max(0, min(delay, self.max_delay))
        retry_at = now + delay
        if retry_after_at is not None:
            retry_at = max(retry_at, retry_after_at)
        return RetryDecision(
            True,
            classification,
            retry_at,
            classification.lower(),
        )
