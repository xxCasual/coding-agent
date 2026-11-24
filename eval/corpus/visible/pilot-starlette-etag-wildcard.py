from starlette.staticfiles import StaticFiles
from starlette.testclient import TestClient

def test_static_file_matches_wildcard(tmp_path):
    (tmp_path / "config.txt").write_text("payload")
    response = TestClient(StaticFiles(directory=tmp_path)).get("/config.txt", headers={"If-None-Match": "*"})
    assert response.status_code == 304
    assert response.content == b""
