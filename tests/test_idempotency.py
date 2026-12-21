from watchtower.core.idempotency import canonical_request_hash


def test_canonical_request_hash_ignores_object_key_order():
    first = {"tools": ["lookup"], "limits": {"max_steps": 4}}
    second = {"limits": {"max_steps": 4}, "tools": ["lookup"]}

    assert canonical_request_hash(first) == canonical_request_hash(second)


def test_canonical_request_hash_changes_when_request_changes():
    first = {"input": "hello"}
    second = {"input": "goodbye"}

    assert canonical_request_hash(first) != canonical_request_hash(second)
