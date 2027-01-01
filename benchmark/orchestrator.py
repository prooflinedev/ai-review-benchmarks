"""Multi-provider experiment orchestration."""

import time

from .providers.service import ProviderUnavailableError


def _now():
    return int(time.time())


class ExperimentOrchestrator:
    def __init__(
        self,
        repository,
        execution_manager,
        provider_service,
    ):
        self.repository = repository
        self.execution_manager = execution_manager
        self.provider_service = provider_service

    def _provider_summary(self, execution):
        config = self.repository.get_provider_config(
            execution.provider_config_id
        )
        provider = self.repository.get_provider(config.provider_id)
        return {
            "provider_config_id": config.id,
            "provider_name": provider.name,
            "model": config.model,
            "adapter_type": provider.adapter_type,
        }

    def _case_summary(self, execution):
        snapshot = self.repository.get_case_snapshot(
            execution.case_snapshot_id
        )
        return {
            "case_snapshot_id": snapshot.id,
            "case_id": snapshot.case_id,
            "title": snapshot.title,
        }

    def _quota_blocked(self, execution, now):
        state = self.repository.get_quota_state(
            execution.provider_config_id
        )
        if state is None or state.status == "AVAILABLE":
            return False
        eligible = (
            state.retry_after_at
            if state.status == "RATE_LIMITED"
            else state.quota_reset_at
        )
        return eligible is None or eligible > now

    def _retry_scheduled(self, execution, now):
        attempts = self.repository.list_review_attempts(execution.id)
        if not attempts:
            return False
        latest = attempts[-1]
        return (
            latest.retry_scheduled_at is not None
            and latest.retry_scheduled_at > now
        )

    def _status_counts(self, executions):
        counts = {
            "completed": 0,
            "failed": 0,
            "pending": 0,
            "running": 0,
        }
        for execution in executions:
            if execution.status == "COMPLETED":
                counts["completed"] += 1
            elif execution.status == "FAILED":
                counts["failed"] += 1
            elif execution.status == "PENDING":
                counts["pending"] += 1
            elif execution.status == "RUNNING":
                counts["running"] += 1
        return counts

    def _build_summary(self, experiment_id, executions, now, results):
        counts = self._status_counts(executions)
        quota_blocked = sum(
            1
            for execution in executions
            if execution.status == "PENDING"
            and self._quota_blocked(execution, now)
        )
        retry_scheduled = sum(
            1
            for execution in executions
            if execution.status == "PENDING"
            and self._retry_scheduled(execution, now)
        )
        provider_groups = {}
        case_groups = {}
        for execution in executions:
            provider = self._provider_summary(execution)
            provider_key = (
                provider["provider_name"],
                provider["provider_config_id"],
                provider["model"],
            )
            provider_group = provider_groups.setdefault(
                provider_key,
                {
                    **provider,
                    "total": 0,
                    "completed": 0,
                    "failed": 0,
                    "pending": 0,
                    "running": 0,
                    "quota_blocked": 0,
                    "retry_scheduled": 0,
                    "execution_ids": [],
                },
            )
            provider_group["total"] += 1
            provider_group["execution_ids"].append(execution.id)
            status_key = execution.status.lower()
            if status_key in provider_group:
                provider_group[status_key] += 1
            if (
                execution.status == "PENDING"
                and self._quota_blocked(execution, now)
            ):
                provider_group["quota_blocked"] += 1
            if (
                execution.status == "PENDING"
                and self._retry_scheduled(execution, now)
            ):
                provider_group["retry_scheduled"] += 1

            case = self._case_summary(execution)
            case_key = (case["case_snapshot_id"], case["case_id"])
            case_group = case_groups.setdefault(
                case_key,
                {
                    **case,
                    "total": 0,
                    "completed": 0,
                    "failed": 0,
                    "pending": 0,
                    "running": 0,
                    "execution_ids": [],
                },
            )
            case_group["total"] += 1
            case_group["execution_ids"].append(execution.id)
            status_key = execution.status.lower()
            if status_key in case_group:
                case_group[status_key] += 1

        return {
            "experiment_id": experiment_id,
            "total_executions": len(executions),
            "completed_executions": counts["completed"],
            "failed_executions": counts["failed"],
            "pending_executions": counts["pending"],
            "running_executions": counts["running"],
            "quota_blocked_executions": quota_blocked,
            "retry_scheduled_executions": retry_scheduled,
            "per_provider": list(provider_groups.values()),
            "per_case": list(case_groups.values()),
            "execution_results": results,
        }

    def run(
        self,
        experiment_id,
        lease_owner,
        lease_seconds=300,
        now=None,
    ):
        experiment = self.repository.get_experiment(experiment_id)
        if experiment is None:
            raise ValueError(f"Experiment {experiment_id} does not exist.")
        if not isinstance(lease_owner, str) or not lease_owner.strip():
            raise ValueError("lease_owner must be a non-empty string.")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be greater than zero.")
        now = _now() if now is None else now
        self.execution_manager.resume_experiment(experiment_id, now=now)
        executions = self.repository.list_executions(experiment_id)
        results = []

        for execution in executions:
            if execution.status != "RUNNING":
                continue
            if (
                execution.lease_owner != lease_owner
                or execution.lease_until is None
                or execution.lease_until < now
            ):
                continue
            try:
                result = self.provider_service.execute(execution, now=now)
                results.append(
                    {
                        "execution_id": execution.id,
                        "success": result["success"],
                        "status": result["execution"].status,
                        "error": (
                            str(result["error"])
                            if result["error"] is not None
                            else None
                        ),
                    }
                )
            except Exception as error:
                results.append(
                    {
                        "execution_id": execution.id,
                        "success": False,
                        "status": "RUNNING",
                        "error": str(error),
                    }
                )

        while True:
            claimed = self.execution_manager.claim_pending_execution_for_experiment(
                experiment_id,
                lease_owner,
                lease_seconds=lease_seconds,
                now=now,
            )
            if claimed is None:
                break
            try:
                result = self.provider_service.execute(claimed, now=now)
                results.append(
                    {
                        "execution_id": claimed.id,
                        "success": result["success"],
                        "status": result["execution"].status,
                        "error": (
                            str(result["error"])
                            if result["error"] is not None
                            else None
                        ),
                    }
                )
            except ProviderUnavailableError as error:
                results.append(
                    {
                        "execution_id": claimed.id,
                        "success": False,
                        "status": "RUNNING",
                        "error": str(error),
                    }
                )
            except Exception as error:
                results.append(
                    {
                        "execution_id": claimed.id,
                        "success": False,
                        "status": "RUNNING",
                        "error": str(error),
                    }
                )

        refreshed = self.repository.list_executions(experiment_id)
        return self._build_summary(
            experiment_id, refreshed, now, results
        )
