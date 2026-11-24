import sqlite3
from pathlib import Path


class WalletLedger:
    def __init__(self, location: Path):
        self.location = location
        with self.connection() as database:
            database.execute("CREATE TABLE accounts (name TEXT PRIMARY KEY, credits INTEGER NOT NULL)")
            database.executemany("INSERT INTO accounts VALUES (?,?)", [("writer",100), ("reader",5)])

    def connection(self):
        return sqlite3.connect(self.location, timeout=5)

    def balance(self, name):
        with self.connection() as database:
            row = database.execute("SELECT credits FROM accounts WHERE name=?", (name,)).fetchone()
            return row[0] if row else None

    def move(self, sender, recipient, credits):
        with self.connection() as database:
            result = database.execute("UPDATE accounts SET credits=credits-? WHERE name=? AND credits>=?",
                                      (credits,sender,credits))
            if result.rowcount == 0:
                raise ValueError("insufficient credits")
        with self.connection() as database:
            result = database.execute("UPDATE accounts SET credits=credits+? WHERE name=?", (credits,recipient))
            if result.rowcount == 0:
                raise LookupError("unknown recipient")
