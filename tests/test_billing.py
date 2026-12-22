import pytest

from watchtower.engine.billing import Price, calculate_cost, ceil_div, estimate_input_tokens


def test_cost_uses_ceiling_integer_micro_dollars_for_managed_and_byok():
    price = Price("fake", "fake-v1", 101, 203)

    managed = calculate_cost(
        input_tokens=3,
        output_tokens=5,
        price=price,
        key_source="platform",
        markup_bps=2_000,
        platform_fee_micros=1_000,
    )
    byok = calculate_cost(
        input_tokens=3,
        output_tokens=5,
        price=price,
        key_source="tenant",
        markup_bps=2_000,
        platform_fee_micros=1_000,
    )

    assert managed.provider_cost_micros == 3
    assert managed.markup_micros == 1
    assert managed.billed_micros == 1_004
    assert byok.provider_cost_micros == 3
    assert byok.markup_micros == 0
    assert byok.fee_micros == 0
    assert byok.billed_micros == 0


@pytest.mark.parametrize("numerator,denominator,result", [(0, 7, 0), (1, 7, 1), (14, 7, 2)])
def test_ceil_div(numerator, denominator, result):
    assert ceil_div(numerator, denominator) == result


def test_input_token_bound_is_conservative_and_rejects_oversized_prompts():
    assert estimate_input_tokens([{"role": "user", "content": "hello"}]) >= len(
        b'[{"role":"user","content":"hello"}]'
    )
    with pytest.raises(ValueError, match="supported billing bound"):
        estimate_input_tokens([{"content": "x" * 1_048_577}])
