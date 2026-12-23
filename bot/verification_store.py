"""Небольшое постоянное хранилище состояния проверок."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path


class VerificationStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS verification (chat INTEGER, user INTEGER, payload TEXT NOT NULL, PRIMARY KEY(chat,user))")
            db.commit()

    def load(self):
        with closing(sqlite3.connect(self.path)) as db:
            return [(chat, user, json.loads(payload)) for chat, user, payload in db.execute("SELECT chat,user,payload FROM verification")]

    def save(self, key, payload):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO verification VALUES (?,?,?)", (*key, json.dumps(payload)))

    def remove(self, key):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM verification WHERE chat=? AND user=?", key)

    def close(self):
        pass
