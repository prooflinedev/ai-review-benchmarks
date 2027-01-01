"""Provider quota state lifecycle management."""

from .models import QuotaState


class QuotaManager:
    def __init__(self, repository):
        self.repository = repository

    def get_state(self, provider_config_id):
        return self.repository.get_quota_state(provider_config_id)

    def update_state(
        self,
        provider_config_id,
        status,
        retry_after_at=None,
        quota_reset_at=None,
        exhausted_at=None,
        last_429_at=None,
        last_error_code=None,
        updated_at=None,
    ):
        updated_at = int(updated_at) if updated_at is not None else None
        return self.repository.update_quota_state_if_fresh(
            provider_config_id,
            status,
            retry_after_at=retry_after_at,
            quota_reset_at=quota_reset_at,
            exhausted_at=exhausted_at,
            last_429_at=last_429_at,
            last_error_code=last_error_code,
            updated_at=updated_at,
        )

    def mark_available(self, provider_config_id, now):
        return self.update_state(
            provider_config_id,
            "AVAILABLE",
            updated_at=now,
        )

    def mark_rate_limited(
        self,
        provider_config_id,
        retry_after_at,
        now,
        error_code=None,
    ):
        return self.update_state(
            provider_config_id,
            "RATE_LIMITED",
            retry_after_at=retry_after_at,
            last_429_at=now,
            last_error_code=error_code,
            updated_at=now,
        )

    def mark_quota_exhausted(
        self,
        provider_config_id,
        quota_reset_at,
        now,
        error_code=None,
    ):
        return self.update_state(
            provider_config_id,
            "QUOTA_EXCEEDED",
            quota_reset_at=quota_reset_at,
            exhausted_at=now,
            last_error_code=error_code,
            updated_at=now,
        )

    def next_eligible_request_time(self, provider_config_id, now):
        state = self.get_state(provider_config_id)
        if state is None or state.status == "AVAILABLE":
            return now
        if state.status == "RATE_LIMITED":
            return state.retry_after_at
        if state.status == "QUOTA_EXCEEDED":
            return state.quota_reset_at
        return None

    def can_call(self, provider_config_id, now):
        state = self.get_state(provider_config_id)
        if state is None or state.status == "AVAILABLE":
            return True
        eligible = self.next_eligible_request_time(provider_config_id, now)
        if eligible is not None and eligible <= now:
            self.mark_available(provider_config_id, now)
            return True
        return False

    def recover_quota(self, provider_config_id, now):
        state = self.get_state(provider_config_id)
        if state is None or state.status == "AVAILABLE":
            return False
        eligible = self.next_eligible_request_time(provider_config_id, now)
        if eligible is None or eligible > now:
            return False
        return self.mark_available(provider_config_id, now)
