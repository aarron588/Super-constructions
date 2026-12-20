import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import app


class FakeResult:
    def __init__(self, value=None):
        self.value = value

    def fetchone(self):
        return None if self.value is None else (self.value,)


class FakeConnection:
    def __init__(self, database):
        self.database = database

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        pass

    def close(self):
        pass


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, parameters=None):
        self.result = FakeResult()
        if query.startswith("INSERT"):
            collection, value = parameters
            records = json.loads(value)
            if "DO NOTHING" in query:
                self.connection.database.setdefault(collection, records)
            else:
                self.connection.database[collection] = records
        if query.startswith("SELECT"):
            self.result = FakeResult(self.connection.database.get(parameters[0]))

    def fetchone(self):
        return self.result.fetchone()

    def close(self):
        pass


class NeonStoreTests(unittest.TestCase):
    def test_imports_existing_json_once_then_reads_and_writes_neon(self):
        database = {}
        fake_pg8000 = SimpleNamespace(
            dbapi=SimpleNamespace(
                connect=lambda **kwargs: FakeConnection(database)
            )
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            file_path = Path(temp_dir) / "projects.json"
            original_records = [{"id": "PRJ-001", "name": "Legacy project"}]
            file_path.write_text(json.dumps(original_records), encoding="utf-8")
            updated_records = [{"id": "PRJ-002", "name": "Neon project"}]

            with patch.dict(os.environ, {"DATABASE_URL": "postgresql://test"}):
                with patch.dict(sys.modules, {"pg8000": fake_pg8000}):
                    self.assertEqual(app.read_store(file_path), original_records)
                    app.write_store(file_path, updated_records)
                    self.assertEqual(app.read_store(file_path), updated_records)

            self.assertEqual(database["projects"], updated_records)
            self.assertEqual(json.loads(file_path.read_text(encoding="utf-8")), original_records)


if __name__ == "__main__":
    unittest.main()
