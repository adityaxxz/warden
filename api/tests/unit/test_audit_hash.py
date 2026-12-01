from warden.observability.audit import args_hash


def test_hash_ignores_key_order() -> None:
    assert args_hash({"branch": "warden/x", "force": False}) == args_hash(
        {"force": False, "branch": "warden/x"}
    )


def test_hash_changes_with_values() -> None:
    assert args_hash({"branch": "main"}) != args_hash({"branch": "warden/x"})


def test_hash_is_sha256_hex() -> None:
    h = args_hash({})
    assert len(h) == 64
    assert all(c in "0123456789abcdef" for c in h)
