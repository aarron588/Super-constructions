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
        if self.value is None:
            return None
        return self.value if isinstance(self.value, tuple) else (self.value,)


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
        self.rows = []
        if query.startswith("INSERT INTO admin_users"):
            self.connection.database.setdefault("admin_users", []).append({
                "login_id": parameters[0],
                "password_hash": parameters[1],
            })
        elif query.startswith("INSERT"):
            for index in range(0, len(parameters), 2):
                collection, value = parameters[index:index + 2]
                records = json.loads(value)
                if "DO NOTHING" in query:
                    self.connection.database.setdefault(collection, records)
                else:
                    self.connection.database[collection] = records
        if query.startswith("SELECT EXISTS"):
            self.result = FakeResult(bool(self.connection.database.get("admin_users")))
        elif query.startswith("SELECT login_id, password_hash"):
            login_id = parameters[0].casefold()
            admin = next(
                (item for item in self.connection.database.get("admin_users", [])
                 if item["login_id"].casefold() == login_id),
                None,
            )
            self.result = FakeResult(
                None if admin is None else (admin["login_id"], admin["password_hash"])
            )
        elif query.startswith("SELECT collection, records"):
            self.rows = list(self.connection.database.items())
        elif query.startswith("SELECT"):
            self.result = FakeResult(self.connection.database.get(parameters[0]))

    def fetchone(self):
        return self.result.fetchone()

    def fetchall(self):
        return self.rows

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

    def test_cached_store_reads_reuse_one_connection_per_operation(self):
        database = {}
        connections = []

        def connect(**kwargs):
            connection = FakeConnection(database)
            connections.append(connection)
            return connection

        fake_pg8000 = SimpleNamespace(dbapi=SimpleNamespace(connect=connect))
        with tempfile.TemporaryDirectory() as temp_dir:
            projects_path = Path(temp_dir) / "projects.json"
            invoices_path = Path(temp_dir) / "invoices.json"
            projects_path.write_text('[{"id": "PRJ-001"}]', encoding="utf-8")
            invoices_path.write_text('[{"id": "INV-001"}]', encoding="utf-8")

            @app.cache_store_reads
            def read_collections():
                projects = app.read_store(projects_path)
                self.assertIs(app.read_store(projects_path), projects)
                return projects, app.read_store(invoices_path)

            with patch.dict(os.environ, {"DATABASE_URL": "postgresql://test"}):
                with patch.dict(sys.modules, {"pg8000": fake_pg8000}):
                    projects, invoices = read_collections()

            self.assertEqual(projects, [{"id": "PRJ-001"}])
            self.assertEqual(invoices, [{"id": "INV-001"}])
            self.assertEqual(len(connections), 1)
            self.assertEqual(database, {
                "projects": [{"id": "PRJ-001"}],
                "invoices": [{"id": "INV-001"}],
            })


class NeonAdminAccountTests(unittest.TestCase):
    def test_first_admin_is_saved_as_a_hash_and_setup_cannot_be_repeated(self):
        database = {}
        fake_pg8000 = SimpleNamespace(
            dbapi=SimpleNamespace(
                connect=lambda **kwargs: FakeConnection(database)
            )
        )
        password = "strong-test-password"
        password_hash = app.hash_password(password)

        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://test"}):
            with patch.dict(sys.modules, {"pg8000": fake_pg8000}):
                self.assertTrue(app.create_first_admin("owner", password_hash))
                self.assertTrue(app.admin_accounts_exist())
                self.assertEqual(app.read_admin_user("OWNER"), {
                    "login_id": "owner",
                    "password_hash": password_hash,
                })
                self.assertFalse(app.create_first_admin("attacker", app.hash_password(password)))

        self.assertEqual(len(database["admin_users"]), 1)
        self.assertNotEqual(database["admin_users"][0]["password_hash"], password)
        self.assertTrue(app.verify_password(password, database["admin_users"][0]["password_hash"]))


class CustomerProjectMigrationTests(unittest.TestCase):
    def test_legacy_customers_and_projects_migrate_once_without_losing_assignments(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir)
            projects_file = data_dir / "projects.json"
            customers_file = data_dir / "customers.json"
            customer_projects_file = data_dir / "customer_projects.json"
            projects_file.write_text(json.dumps([
                {"id": "PRJ-001", "name": "First project"},
                {"id": "PRJ-002", "name": "Second project"},
            ]), encoding="utf-8")
            customers_file.write_text(json.dumps([
                {
                    "id": "CUS-001",
                    "login_id": "CUS-001",
                    "name": "Customer with projects",
                    "password_hash": app.hash_password("customer-password"),
                    "project_ids": ["PRJ-001", "PRJ-002"],
                },
                {
                    "id": "CUS-002",
                    "login_id": "CUS-002",
                    "name": "Customer without a project",
                    "password_hash": app.hash_password("another-password"),
                    "project_ids": [],
                },
            ]), encoding="utf-8")

            with patch.dict(os.environ, {"DATABASE_URL": ""}):
                with patch.object(app, "PROJECTS_FILE", projects_file):
                    with patch.object(app, "CUSTOMERS_FILE", customers_file):
                        with patch.object(app, "CUSTOMER_PROJECTS_FILE", customer_projects_file):
                            records = app.read_customer_project_records()
                            migrated_customers = app.read_customers()
                            migrated_projects = app.read_projects()
                            reread_records = app.read_customer_project_records()

            self.assertEqual(len(records), 3)
            self.assertEqual(len(reread_records), 3)
            self.assertEqual({project["id"] for project in migrated_projects}, {"PRJ-001", "PRJ-002"})
            customer_with_projects = next(
                item for item in migrated_customers if item["id"] == "CUS-001"
            )
            self.assertEqual(set(customer_with_projects["project_ids"]), {"PRJ-001", "PRJ-002"})
            customer_without_project = next(
                item for item in migrated_customers if item["id"] == "CUS-002"
            )
            self.assertEqual(customer_without_project["project_ids"], [])
            self.assertTrue(customer_projects_file.exists())


if __name__ == "__main__":
    unittest.main()
