from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from ledger import WalletLedger


class CreditTransfer(BaseModel):
    sender: str
    recipient: str
    credits: int = Field(gt=0)
    transfer_id: str


def create_app(ledger: WalletLedger):
    app = FastAPI()

    @app.get("/balances/{name}")
    def balance(name: str):
        value = ledger.balance(name)
        if value is None:
            raise HTTPException(404)
        return {"credits":value}

    @app.post("/transfers")
    def transfer(payload: CreditTransfer):
        try:
            ledger.move(payload.sender,payload.recipient,payload.credits)
        except LookupError as error:
            raise HTTPException(404, str(error)) from error
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        return {"accepted":True}

    return app
