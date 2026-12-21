from watchtower.providers.circuit_breaker import ProviderCircuitBreakers


def test_breaker_opens_after_threshold_and_allows_one_half_open_probe():
    now = [10.0]
    breakers = ProviderCircuitBreakers(
        failure_threshold=2,
        open_s=30,
        clock=lambda: now[0],
    )

    assert breakers.allow("fake", tenant_id=None)
    breakers.transient_failure("fake", tenant_id=None)
    assert breakers.is_available("fake", tenant_id=None)
    breakers.transient_failure("fake", tenant_id=None)
    assert not breakers.allow("fake", tenant_id=None)

    now[0] += 30
    assert breakers.allow("fake", tenant_id=None)
    assert not breakers.allow("fake", tenant_id=None)
    breakers.success("fake", tenant_id=None)
    assert breakers.allow("fake", tenant_id=None)


def test_breaker_state_is_scoped_by_tenant_for_byok():
    breakers = ProviderCircuitBreakers(failure_threshold=1, open_s=30)
    breakers.transient_failure("gemini", tenant_id="tenant-a")

    assert not breakers.allow("gemini", tenant_id="tenant-a")
    assert breakers.allow("gemini", tenant_id="tenant-b")
    assert breakers.allow("gemini", tenant_id=None)
