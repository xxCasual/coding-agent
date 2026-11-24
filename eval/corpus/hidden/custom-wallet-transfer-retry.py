import os
import sys

sys.path.insert(0, os.environ["EVAL_WORKSPACE"])

import tempfile
from pathlib import Path
from fastapi.testclient import TestClient
from api import create_app
from ledger import WalletLedger

def credits(client, name):
    return client.get("/balances/"+name).json()["credits"]

def transfer(client, ident, credits=8, target="reader"):
    return client.post("/transfers",json={"sender":"writer","recipient":target,"credits":credits,"transfer_id":ident})

from concurrent.futures import ThreadPoolExecutor
with tempfile.TemporaryDirectory() as location:
    client = TestClient(create_app(WalletLedger(Path(location) / "ledger.sqlite")))
    assert transfer(client,"recoverable",11,target="absent").status_code == 404
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda unused: transfer(client, "recoverable",11), range(2)))
    assert all(response.status_code == 200 for response in responses)
    assert transfer(client,"recoverable",5).status_code == 409
    assert credits(client,"writer") == 89 and credits(client,"reader") == 16
