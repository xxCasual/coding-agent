from array import array
from starlette.responses import Response

def check(view, expected):
    response = Response(view)
    assert response.headers["content-length"] == str(len(expected))
    assert bytes(response.body) == expected


def test_requested_behavior():
    check(memoryview(array("H",[11,22,33])), array("H",[11,22,33]).tobytes())
