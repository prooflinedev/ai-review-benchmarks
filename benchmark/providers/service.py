"""Connect provider calls to Phase 1 execution lifecycle persistence."""

import hashlib
import time

from benchmark.execution_manager import ExecutionNotRunningError
from benchmark.providers.base import ProviderFailure


class ProviderUnavailableError(RuntimeError):
    """Raised when provider quota prevents a request."""


def _now():
    return int(time.time())


class ProviderExecutionService:
    def __init__(self, repository, execution_manager, registry):
        self.repository = repository
        self.execution_manager = execution_manager
        self.registry = registry

    def execute(self, execution, now=None):
        execution_id = getattr(execution, "id", execution)
        execution_record = self.repository.get_execution(execution_id)
        if execution_record is None:
            raise ValueError(f"Execution {execution_id} does not exist.")
        if execution_record.status != "RUNNING":
            raise ExecutionNotRunningError(
                f"Execution {execution_id} is not RUNNING."
            )
        now = _now() if now is None else now
        config = self.repository.get_provider_config(
            execution_record.provider_config_id
        )
        provider_record = self.repository.get_provider(config.provider_id)
        if not self.execution_manager.quota_manager.can_call(
            config.id, now
        ):
            raise ProviderUnavailableError(
                f"Provider configuration {config.id} is not eligible."
            )
        provider = self.registry.get(provider_record.name)
        snapshot = self.repository.get_case_snapshot(
            execution_record.case_snapshot_id
        )
        from .base import ProviderRequest
        request = ProviderRequest(
            execution_id=execution_record.id,
            experiment_id=execution_record.experiment_id,
            case_snapshot_id=snapshot.id,
            provider_config_id=config.id,
            case_id=snapshot.case_id,
            title=snapshot.title,
            body=snapshot.body,
            patch=snapshot.patch,
            evidence=snapshot.evidence,
            source_commit=snapshot.source_commit,
            base_commit=snapshot.base_commit,
            head_commit=snapshot.head_commit,
            model=config.model,
            settings=self.repository.get_provider_settings(config.id),
            metadata={
                "provider_name": provider_record.name,
                "provider_adapter_type": provider_record.adapter_type,
                "config_version": config.config_version,
            },
        )
        attempt = self.execution_manager.create_review_attempt(
            execution_record,
            provider_request_id=None,
            started_at=now,
        )
        try:
            response = provider.execute(request)
        except ProviderFailure as error:
            result = self.execution_manager.handle_failed_attempt(
                execution_record,
                attempt,
                error_code=error.error_code,
                error_message=error.error_message,
                http_status=error.http_status,
                retry_after_at=error.retry_after_at,
                provider_request_id=error.provider_request_id,
                ended_at=now,
                now=now,
            )
            return {
                "success": False,
                "execution": result["execution"],
                "attempt": result["attempt"],
                "decision": result["decision"],
                "response": None,
                "error": error,
            }
        except Exception as error:
            failure = ProviderFailure(
                "UNKNOWN",
                "Unexpected provider exception.",
                metadata={
                    "original_exception_type": type(error).__name__,
                },
            )
            result = self.execution_manager.handle_failed_attempt(
                execution_record,
                attempt,
                error_code=failure.error_code,
                error_message=(
                    "Unexpected provider exception: "
                    f"{type(error).__name__}"
                ),
                http_status=failure.http_status,
                retry_after_at=failure.retry_after_at,
                provider_request_id=failure.provider_request_id,
                ended_at=now,
                now=now,
            )
            return {
                "success": False,
                "execution": result["execution"],
                "attempt": result["attempt"],
                "decision": result["decision"],
                "response": None,
                "error": failure,
            }
        raw_response = response.raw_response
        response_hash = hashlib.sha256(raw_response.encode("utf-8")).hexdigest()
        with self.repository.transaction():
            self.repository.save_raw_review(
                attempt.id,
                raw_response,
                response.response_format,
                response_hash,
                provider_request_id=response.provider_request_id,
                http_status=response.http_status,
                captured_at=now,
            )
            completed_attempt = self.execution_manager.complete_review_attempt(
                attempt,
                provider_request_id=response.provider_request_id,
                ended_at=now + response.duration_ms // 1000,
            )
            completed_execution = self.execution_manager.complete_execution(
                execution_record,
                completed_attempt,
                completed_at=now + response.duration_ms // 1000,
            )
        return {
            "success": True,
            "execution": completed_execution,
            "attempt": completed_attempt,
            "decision": None,
            "response": response,
            "error": None,
        }
