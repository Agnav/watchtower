from typing import Any, cast
from uuid import UUID

from redis.asyncio import Redis

RATE_LIMIT_SCRIPT = """
local values = redis.call('HMGET', KEYS[1], 'tokens', 'updated_at')
local capacity = tonumber(ARGV[1])
local refill_per_ms = tonumber(ARGV[2])
local redis_time = redis.call('TIME')
local now_ms = tonumber(redis_time[1]) * 1000 + math.floor(tonumber(redis_time[2]) / 1000)
local tokens = tonumber(values[1])
local updated_at = tonumber(values[2])
if tokens == nil then
  tokens = capacity
  updated_at = now_ms
end
tokens = math.min(capacity, tokens + math.max(0, now_ms - updated_at) * refill_per_ms)
local allowed = 0
local retry_after = 0
if tokens >= 1 then
  tokens = tokens - 1
  allowed = 1
else
  retry_after = math.ceil((1 - tokens) / refill_per_ms / 1000)
end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'updated_at', now_ms)
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]))
return {allowed, retry_after}
"""


async def consume_submission_token(
    redis: Redis,
    tenant_id: UUID,
    *,
    capacity: int,
    window_s: int,
) -> int | None:
    """Return None when admitted, otherwise the required whole-second delay."""
    result = await cast(Any, redis).eval(
        RATE_LIMIT_SCRIPT,
        1,
        f"watchtower:submission-rate:{tenant_id}",
        capacity,
        capacity / (window_s * 1000),
        max(window_s * 2, 60),
    )
    allowed = int(result[0])
    retry_after = int(result[1])
    return None if allowed else max(1, retry_after)
