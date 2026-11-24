import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

from fastapi.testclient import TestClient
from api import app

def fixture():
    client = TestClient(app)
    headers = {"x-user-id":"writer"}
    created = client.post("/notes", json={"title":"initial"}, headers=headers)
    return client, headers, "/notes/" + created.json()["id"]

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

client, headers, path = fixture()
start = Barrier(2)
def update(text):
    start.wait(timeout=5)
    return client.patch(path, json={"title":text,"body":"value","revision":1}, headers=headers)
with ThreadPoolExecutor(max_workers=2) as pool:
    responses = list(pool.map(update, ["first","second"]))
assert sorted(r.status_code for r in responses) == [200,409]
accepted = [r.json() for r in responses if r.status_code == 200][0]
assert accepted["revision"] == 2
assert client.get(path, headers=headers).json() == accepted
assert client.patch("/notes/absent", json={"title":"x","body":"","revision":1}, headers=headers).status_code == 404
