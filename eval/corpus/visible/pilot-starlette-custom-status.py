from starlette.exceptions import HTTPException

def test_unknown_status_constructs_an_exception():
    assert HTTPException(460).status_code == 460
    assert HTTPException(460).detail == ""
