import functools
from starlette.config import Config

def assert_value_error(setting, value, cast):
    config = Config(environ={setting: value})
    try:
        config(setting, cast=cast)
    except ValueError as error:
        assert setting in str(error)
    else:
        raise AssertionError("Expected a setting-specific ValueError")


def test_requested_behavior():
    assert_value_error("RETRIES", "wrong", functools.partial(int, base=10))
