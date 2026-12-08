from backend.core.cache import cache_key


def make_key(**overrides):
    parts = {
        "stage_id": "speech",
        "impl_version": "1",
        "upstream_hashes": {"probe_report": "abc"},
        "config": {"model_version": "v1", "language": "ar", "unlisted": "x"},
        "cache_key_fields": ["model_version", "language"],
    }
    parts.update(overrides)
    return cache_key(**parts)


def test_key_is_stable():
    assert make_key() == make_key()


def test_key_changes_with_impl_version():
    assert make_key() != make_key(impl_version="2")


def test_key_changes_with_stage():
    assert make_key() != make_key(stage_id="visual")


def test_key_changes_with_upstream_hash():
    assert make_key() != make_key(upstream_hashes={"probe_report": "xyz"})


def test_key_changes_with_listed_config_value():
    config = {"model_version": "v2", "language": "ar", "unlisted": "x"}
    assert make_key() != make_key(config=config)


def test_key_ignores_unlisted_config_value():
    config = {"model_version": "v1", "language": "ar", "unlisted": "changed"}
    assert make_key() == make_key(config=config)
