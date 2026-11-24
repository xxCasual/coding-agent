import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from fastapi.testclient import TestClient
from api import app

def client():
    return TestClient(app, raise_server_exceptions=False)

from dal import NotesDal
from service import NotesService

headers = {"x-user-id":"batch-hidden"}
assert client().post("/notes/batch", json=[], headers=headers).status_code == 422
assert client().post("/notes/batch", json=[{"title":"valid"},{"title":" "}], headers=headers).status_code == 422

class FailSecond(NotesDal):
    def insert(self, user_id, title, content):
        if title == "fail":
            raise OSError("synthetic storage error")
        return super().insert(user_id, title, content)

storage = FailSecond()
records = NotesService(storage)
assert records.create("owner", "existing", "").id == "1"
try:
    records.create_batch("owner", [("partial",""),("fail","")])
except OSError:
    pass
else:
    raise AssertionError("The batch must report the storage failure")
assert [n.title for n in records.list("owner")] == ["existing"]
assert records.create("owner", "next", "").id == "2"
