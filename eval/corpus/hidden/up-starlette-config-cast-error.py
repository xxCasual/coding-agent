import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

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

class Parser:
    def __call__(self, value):
        return int(value)
assert_value_error("SERVICE_PORT", "bad", Parser())
