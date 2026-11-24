import tempfile
from pathlib import Path
from fastapi.testclient import TestClient
from api import create_app
from ledger import WalletLedger

def credits(client, name):
    return client.get("/balances/"+name).json()["credits"]

def transfer(client, ident, credits=8, target="reader"):
    return client.post("/transfers",json={"sender":"writer","recipient":target,"credits":credits,"transfer_id":ident})


def test_requested_behavior():
    with tempfile.TemporaryDirectory() as location:
        client = TestClient(create_app(WalletLedger(Path(location) / "ledger.sqlite")))
        assert transfer(client,"missing",target="absent").status_code == 404
        assert credits(client,"writer") == 100
