import unittest

from benchmark.retry_policy import (
    AUTHORIZATION,
    INVALID_REQUEST,
    PERMANENT_PROVIDER,
    QUOTA_EXHAUSTED,
    RATE_LIMITED,
    TEMPORARY,
    UNKNOWN,
    RetryPolicy,
)


class RetryPolicyTests(unittest.TestCase):
    def test_temporary_failure_is_retryable(self):
        policy = RetryPolicy()
        self.assertEqual(
            policy.classify(http_status=503), TEMPORARY
        )
        self.assertTrue(policy.decide(1, TEMPORARY, 100).retryable)

    def test_permanent_failure_is_not_retryable(self):
        policy = RetryPolicy()
        self.assertEqual(
            policy.classify(http_status=501), PERMANENT_PROVIDER
        )
        self.assertFalse(
            policy.decide(1, PERMANENT_PROVIDER, 100).retryable
        )

    def test_rate_limit_classification(self):
        policy = RetryPolicy()
        self.assertEqual(policy.classify(http_status=429), RATE_LIMITED)
        self.assertEqual(
            policy.classify(error_code="TOO_MANY_REQUESTS"), RATE_LIMITED
        )

    def test_exponential_backoff(self):
        policy = RetryPolicy(base_delay=10, max_delay=1000)
        self.assertEqual(policy.decide(1, TEMPORARY, 100).retry_at, 110)
        self.assertEqual(policy.decide(2, TEMPORARY, 100).retry_at, 120)
        self.assertEqual(policy.decide(3, TEMPORARY, 100).retry_at, 140)

    def test_maximum_backoff(self):
        policy = RetryPolicy(base_delay=10, max_delay=25, max_retries=5)
        self.assertEqual(policy.decide(5, TEMPORARY, 100).retry_at, 125)

    def test_retry_after_handling(self):
        policy = RetryPolicy(base_delay=10, max_delay=100)
        decision = policy.decide(
            1, RATE_LIMITED, 100, retry_after_at=200
        )
        self.assertEqual(decision.retry_at, 200)

    def test_deterministic_jitter(self):
        policy = RetryPolicy(
            base_delay=10,
            max_delay=100,
            jitter=lambda delay: delay + 5,
        )
        self.assertEqual(policy.decide(1, TEMPORARY, 100).retry_at, 115)

    def test_maximum_retry_attempts(self):
        policy = RetryPolicy(max_retries=3)
        self.assertTrue(policy.decide(3, TEMPORARY, 100).retryable)
        self.assertFalse(policy.decide(4, TEMPORARY, 100).retryable)

    def test_completed_review_not_retried(self):
        policy = RetryPolicy()
        self.assertFalse(
            policy.decide(1, "COMPLETED", 100).retryable
        )

    def test_auth_invalid_and_unknown_not_retryable(self):
        policy = RetryPolicy()
        self.assertEqual(policy.classify(http_status=401), AUTHORIZATION)
        self.assertEqual(policy.classify(http_status=400), INVALID_REQUEST)
        self.assertEqual(policy.classify(error_code="OTHER"), UNKNOWN)
        self.assertFalse(policy.decide(1, AUTHORIZATION, 100).retryable)
        self.assertFalse(policy.decide(1, INVALID_REQUEST, 100).retryable)
        self.assertFalse(policy.decide(1, UNKNOWN, 100).retryable)

    def test_quota_exhaustion_classification(self):
        policy = RetryPolicy()
        self.assertEqual(
            policy.classify(error_code="INSUFFICIENT_QUOTA"),
            QUOTA_EXHAUSTED,
        )


if __name__ == "__main__":
    unittest.main()
