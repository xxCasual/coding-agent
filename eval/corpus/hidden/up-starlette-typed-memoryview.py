import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from array import array
from starlette.responses import Response

def check(view, expected):
    response = Response(view)
    assert response.headers["content-length"] == str(len(expected))
    assert bytes(response.body) == expected

original = array("I",[101,102,103,104])
check(memoryview(original), original.tobytes())
check(memoryview(b"87654321")[::2], b"8642")
