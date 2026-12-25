import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import app


class QuietConstructionHandler(app.ConstructionHandler):
    def log_message(self, format_string, *args):
        pass


class RemainingModuleApiTests(unittest.TestCase):
    FILE_NAMES = (
        "CUSTOMERS_FILE",
        "PROJECTS_FILE",
        "CUSTOMER_PROJECTS_FILE",
        "ESTIMATES_FILE",
        "INVOICES_FILE",
        "MATERIALS_FILE",
        "EXPENSES_FILE",
        "SUPPLIERS_FILE",
        "EMPLOYEES_FILE",
        "PROGRESS_FILE",
        "PAYMENTS_FILE",
    )

    @classmethod
    def setUpClass(cls):
        cls.original_database_url = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = ""
        cls.original_admin_accounts_exist = app.admin_accounts_exist
        cls.original_read_admin_user = app.read_admin_user
        cls.original_create_first_admin = app.create_first_admin
        cls.admin_accounts = {
            "test-admin": {
                "login_id": "test-admin",
                "password_hash": app.hash_password("test-admin-password"),
            }
        }
        app.admin_accounts_exist = lambda: bool(cls.admin_accounts)
        app.read_admin_user = lambda login_id: cls.admin_accounts.get(login_id.casefold())

        def create_first_admin(login_id, password_hash):
            if cls.admin_accounts:
                return False
            cls.admin_accounts[login_id.casefold()] = {
                "login_id": login_id,
                "password_hash": password_hash,
            }
            return True

        app.create_first_admin = create_first_admin
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.original_files = {name: getattr(app, name) for name in cls.FILE_NAMES}
        for name in cls.FILE_NAMES:
            setattr(app, name, Path(cls.temp_dir.name) / (name.lower() + ".json"))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietConstructionHandler)
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        cls.base_url = "http://127.0.0.1:{}".format(cls.server.server_address[1])
        request = urllib.request.Request(
            cls.base_url + "/api/admin/login",
            data=json.dumps({
                "login_id": "test-admin",
                "password": "test-admin-password",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with patch.object(app, "get_database_url", return_value="postgresql://test"):
            with urllib.request.urlopen(request) as response:
                cls.admin_cookie = response.headers.get("Set-Cookie").split(";", 1)[0]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        for name, value in cls.original_files.items():
            setattr(app, name, value)
        app.admin_accounts_exist = cls.original_admin_accounts_exist
        app.read_admin_user = cls.original_read_admin_user
        app.create_first_admin = cls.original_create_first_admin
        if cls.original_database_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = cls.original_database_url
        cls.temp_dir.cleanup()

    def setUp(self):
        for name in self.FILE_NAMES:
            getattr(app, name).write_text("[]", encoding="utf-8")
        app.write_projects([{
            "id": "PRJ-900",
            "name": "Module test project",
            "location": "Test site",
            "start_date": "2026-01-01",
            "expected_completion_date": "2026-12-31",
            "budget": 100000,
            "contract_amount": 150000,
            "status": "In progress",
            "progress": 0,
            "supervisor": "",
        }, {
            "id": "PRJ-901",
            "name": "Unassigned test project",
            "location": "Other site",
            "start_date": "2026-01-01",
            "expected_completion_date": "2026-12-31",
            "budget": 100000,
            "contract_amount": 150000,
            "status": "In progress",
            "progress": 0,
            "supervisor": "",
        }])
        app.write_invoices([{
            "id": "INV-900",
            "project_id": "PRJ-900",
            "project_name": "Module test project",
            "total": 2000,
            "gst_amount": 0,
            "paid_amount": 0,
            "balance": 2000,
            "payments": [],
            "issue_date": "2026-04-05",
        }])

    def request(self, path, method="GET", payload=None, cookie=None):
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(self.base_url + path, data=body, method=method)
        if cookie is None:
            cookie = self.admin_cookie
        if cookie:
            request.add_header("Cookie", cookie)
        if body is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def request_for_cookie(self, path, payload, method="POST"):
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=body,
            headers={"Content-Type": "application/json"},
            method=method,
        )
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read()), response.headers.get("Set-Cookie", "").split(";", 1)[0]
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read()), ""

    def test_admin_config_status_is_public_and_reports_database_account(self):
        with patch.object(app, "get_database_url", return_value="postgresql://test"):
            with patch.object(app, "admin_accounts_exist", return_value=True):
                status, result = self.request("/api/admin/config-status", cookie="")

        self.assertEqual(status, 200)
        self.assertEqual(result, {"configured": True, "setup_available": False})

        with patch.object(app, "get_database_url", return_value="postgresql://test"):
            with patch.object(app, "admin_accounts_exist", return_value=True):
                with urllib.request.urlopen(self.base_url + "/admin-setup") as response:
                    self.assertTrue(response.geturl().endswith("/admin-login"))

        with urllib.request.urlopen(self.base_url + "/admin-config-status") as response:
            page = response.read().decode("utf-8")
        self.assertIn("Admin account status", page)
        self.assertNotIn("ADMIN_PASSWORD", page)

    def test_phone_regions_include_india_and_international_dialing_codes(self):
        status, regions = self.request("/api/phone-regions")

        self.assertEqual(status, 200)
        india = next(region for region in regions if region["region"] == "IN")
        united_states = next(region for region in regions if region["region"] == "US")
        self.assertEqual(india["calling_code"], "91")
        self.assertEqual(india["possible_lengths"], [10])
        self.assertEqual(united_states["calling_code"], "1")
        self.assertIn(10, united_states["possible_lengths"])
        self.assertGreater(len(regions), 200)

    def test_admin_config_status_reports_available_first_account_setup(self):
        with patch.object(app, "get_database_url", return_value="postgresql://test"):
            with patch.object(app, "admin_accounts_exist", return_value=False):
                status, result = self.request("/api/admin/config-status", cookie="")

        self.assertEqual(status, 200)
        self.assertEqual(result, {"configured": False, "setup_available": True})
        with urllib.request.urlopen(self.base_url + "/admin-setup") as response:
            page = response.read().decode("utf-8")
        self.assertIn("Create admin account", page)

    def test_admin_login_authenticates_against_database_hash(self):
        with patch.dict(os.environ, {
            "ADMIN_LOGIN_ID": "not-the-database-admin",
            "ADMIN_PASSWORD": "not-the-database-password",
        }):
            with patch.object(app, "get_database_url", return_value="postgresql://test"):
                status, _, cookie = self.request_for_cookie("/api/admin/login", {
                    "login_id": "test-admin",
                    "password": "test-admin-password",
                })
                self.assertEqual(status, 200)
                self.assertTrue(cookie.startswith("admin_session="))

                status, error, _ = self.request_for_cookie("/api/admin/login", {
                    "login_id": "test-admin",
                    "password": "wrong-password",
                })
        self.assertEqual(status, 401)
        self.assertIn("incorrect", error["error"])

    def test_first_admin_setup_saves_a_password_hash_once(self):
        stored = {}

        def save_first_admin(login_id, password_hash):
            stored.update({"login_id": login_id, "password_hash": password_hash})
            return True

        password = "long-enough-test-password"
        with patch.object(app, "get_database_url", return_value="postgresql://test"):
            with patch.object(app, "create_first_admin", side_effect=save_first_admin):
                status, result = self.request("/api/admin/setup", "POST", {
                    "login_id": "new-admin",
                    "password": password,
                }, cookie="")

        self.assertEqual(status, 201)
        self.assertEqual(result, {"created": True})
        self.assertEqual(stored["login_id"], "new-admin")
        self.assertNotEqual(stored["password_hash"], password)
        self.assertTrue(app.verify_password(password, stored["password_hash"]))

    def test_first_admin_setup_rejects_short_passwords_and_closed_setup(self):
        with patch.object(app, "get_database_url", return_value="postgresql://test"):
            status, error = self.request("/api/admin/setup", "POST", {
                "login_id": "new-admin",
                "password": "short",
            }, cookie="")
            self.assertEqual(status, 400)
            self.assertIn("12 to 1024", error["error"])

            with patch.object(app, "create_first_admin", return_value=False):
                status, error = self.request("/api/admin/setup", "POST", {
                    "login_id": "new-admin",
                    "password": "long-enough-test-password",
                }, cookie="")
        self.assertEqual(status, 409)
        self.assertIn("already complete", error["error"])

    def test_supplier_bill_payment_is_listed_in_payment_ledger(self):
        status, supplier = self.request("/api/suppliers", "POST", {
            "name": "Test supplier",
            "contact_number": "555-0100",
            "email": "supplier@example.com",
            "address": "",
            "gst_number": "",
            "materials_supplied": ["Cement"],
            "payment_terms_days": 14,
        })
        self.assertEqual(status, 201)
        status, bill = self.request("/api/suppliers/{}/bills".format(supplier["id"]), "POST", {
            "description": "Cement delivery",
            "invoice_number": "SUP-INV-1",
            "date": "2026-04-10",
            "due_date": "2026-04-24",
            "amount": 1000,
            "project_id": "PRJ-900",
        })
        self.assertEqual(status, 201)

        status, result = self.request("/api/payments", "POST", {
            "kind": "Supplier",
            "supplier_id": supplier["id"],
            "bill_id": bill["id"],
            "amount": 400,
            "method": "UPI",
            "date": "2026-04-12",
        })
        self.assertEqual(status, 201)
        self.assertEqual(result["balance"], 600)
        ledger = self.request("/api/payments")[1]
        self.assertEqual(len(ledger), 1)
        self.assertEqual(ledger[0]["direction"], "Outgoing")
        self.assertEqual(ledger[0]["reference"], "SUP-INV-1")

    def test_project_advance_is_applied_to_invoices_once_and_carries_forward(self):
        status, advance = self.request("/api/payments", "POST", {
            "kind": "Advance",
            "party_name": "Test customer",
            "project_id": "PRJ-900",
            "amount": 700,
            "method": "UPI",
            "date": "2026-04-10",
            "reference": "ADV-001",
            "notes": "",
        })
        self.assertEqual(status, 201)
        self.assertEqual(advance["direction"], "Incoming")
        self.assertEqual(advance["kind"], "Advance")

        def create_invoice(project_id, amount):
            status, estimate = self.request("/api/estimates", "POST", {
                "project_id": project_id,
                "valid_until": "2099-12-31",
                "status": "Accepted",
                "discount_percent": 0,
                "gst_percent": 0,
                "notes": "",
                "items": [{
                    "description": "Construction work",
                    "category": "Labour",
                    "quantity": 1,
                    "unit": "job",
                    "unit_price": amount,
                }],
            })
            self.assertEqual(status, 201)
            return self.request(
                "/api/estimates/{}/convert".format(estimate["id"]), "POST"
            )

        status, first_invoice = create_invoice("PRJ-900", 500)
        self.assertEqual(status, 201)
        self.assertEqual(first_invoice["advance_amount"], 500)
        self.assertEqual(first_invoice["paid_amount"], 500)
        self.assertEqual(first_invoice["balance"], 0)

        status, second_invoice = create_invoice("PRJ-900", 500)
        self.assertEqual(status, 201)
        self.assertEqual(second_invoice["advance_amount"], 200)
        self.assertEqual(second_invoice["balance"], 300)

        status, unrelated_invoice = create_invoice("PRJ-901", 100)
        self.assertEqual(status, 201)
        self.assertEqual(unrelated_invoice["advance_amount"], 0)
        self.assertEqual(unrelated_invoice["balance"], 100)

    def test_attendance_wage_snapshot_drives_payroll_and_project_report(self):
        status, employee = self.request("/api/employees", "POST", {
            "name": "Test worker",
            "phone": "555-0123",
            "role": "Mason",
            "joined_on": "2026-01-01",
            "daily_wage": 800,
            "status": "Active",
        })
        self.assertEqual(status, 201)
        status, attendance = self.request(
            "/api/employees/{}/attendance".format(employee["id"]),
            "POST",
            {
                "date": "2026-04-10",
                "status": "Present",
                "project_id": "PRJ-900",
                "notes": "",
            },
        )
        self.assertEqual(status, 201)

        self.assertEqual(self.request(
            "/api/employees/{}".format(employee["id"]),
            "PUT",
            {"daily_wage": 1000},
        )[0], 200)
        status, result = self.request("/api/payments", "POST", {
            "kind": "Salary",
            "employee_id": employee["id"],
            "month": "2026-04",
            "amount": 300,
            "method": "Cash",
            "date": "2026-04-30",
        })
        self.assertEqual(status, 201)
        self.assertEqual(result["balance"], 500)

        report = self.request("/api/reports?month=2026-04")[1]
        self.assertEqual(report["payroll"][0]["earned"], 800)
        self.assertEqual(report["payroll"][0]["paid"], 300)
        self.assertEqual(report["project_profit_loss"][0]["payroll"], 800)
        self.assertEqual(attendance["daily_wage"], 800)

    def test_progress_update_updates_project_and_prevents_deletion(self):
        status, update = self.request("/api/progress", "POST", {
            "project_id": "PRJ-900",
            "date": "2026-04-15",
            "progress": 35,
            "summary": "Foundation complete",
            "completed_tasks": ["Foundation"],
            "pending_tasks": ["Walls"],
            "notes": "Inspection passed",
        })
        self.assertEqual(status, 201)
        self.assertEqual(self.request("/api/projects")[1][0]["progress"], 35)
        self.assertEqual(self.request("/api/progress")[1], [update])
        status, error = self.request("/api/projects/PRJ-900", "DELETE")
        self.assertEqual(status, 409)
        self.assertIn("cannot be deleted", error["error"])

    def test_customer_account_login_only_returns_updates_for_assigned_projects(self):
        self.assertEqual(self.request("/api/customer/updates", cookie="")[0], 401)
        for project_id, summary in (
            ("PRJ-900", "Customer-visible progress"),
            ("PRJ-901", "Another customer's progress"),
        ):
            status, _ = self.request("/api/progress", "POST", {
                "project_id": project_id,
                "date": "2026-04-15",
                "progress": 35,
                "summary": summary,
                "completed_tasks": ["Foundation"],
                "pending_tasks": ["Walls"],
                "notes": "Private admin note",
            })
            self.assertEqual(status, 201)

        status, created = self.request("/api/customers", "POST", {
            "name": "Portal customer",
            "phone": "555-0100",
            "project_ids": ["PRJ-900"],
        })
        self.assertEqual(status, 201)
        self.assertEqual(created["customer"]["login_id"], "CUS-001")
        self.assertNotIn("password_hash", created["customer"])
        stored_customer = app.read_customers()[0]
        self.assertTrue(stored_customer["password_hash"].startswith("pbkdf2_sha256$"))
        self.assertNotIn("initial_password", stored_customer)
        self.assertEqual(self.request("/api/projects/PRJ-900", "DELETE")[0], 409)

        status, _, customer_cookie = self.request_for_cookie("/api/customer/login", {
            "login_id": created["customer"]["login_id"],
            "password": created["initial_password"],
        })
        self.assertEqual(status, 200)
        self.assertTrue(customer_cookie.startswith("customer_session="))
        status, portal = self.request("/api/customer/updates", cookie=customer_cookie)
        self.assertEqual(status, 200)
        self.assertEqual([project["id"] for project in portal["projects"]], ["PRJ-900"])
        self.assertEqual([update["summary"] for update in portal["updates"]], ["Customer-visible progress"])
        self.assertNotIn("notes", portal["updates"][0])

        status, error = self.request("/api/customers", "POST", {
            "name": "Unauthenticated account",
            "project_ids": [],
        }, cookie="")
        self.assertEqual(status, 401)
        self.assertIn("Admin sign-in", error["error"])

    def test_customer_creation_accepts_custom_password_without_storing_plaintext(self):
        status, error = self.request("/api/customers", "POST", {
            "name": "Short password customer",
            "project_ids": [],
            "password": "short",
        })
        self.assertEqual(status, 400)
        self.assertIn("12 and 1024", error["error"])

        password = "customer-chosen-password"
        status, created = self.request("/api/customers", "POST", {
            "name": "Custom password customer",
            "project_ids": [],
            "password": password,
        })
        self.assertEqual(status, 201)
        self.assertEqual(created["customer"]["id"], "CUS-001")
        self.assertEqual(created["customer"]["login_id"], "CUS-001")
        self.assertEqual(created["initial_password"], password)

        stored_customer = app.read_customers()[0]
        self.assertNotIn("password", stored_customer)
        self.assertNotEqual(stored_customer["password_hash"], password)
        self.assertTrue(app.verify_password(password, stored_customer["password_hash"]))
        status, _, cookie = self.request_for_cookie("/api/customer/login", {
            "login_id": "CUS-001",
            "password": password,
        })
        self.assertEqual(status, 200)
        self.assertTrue(cookie.startswith("customer_session="))

    def test_create_and_update_customer_project_as_one_record(self):
        project = {
            "name": "Combined project",
            "location": "Test site",
            "supervisor": "",
            "start_date": "2026-01-01",
            "expected_completion_date": "2026-12-31",
            "budget": 100000,
            "contract_amount": 150000,
            "status": "Planning",
            "progress": 0,
        }
        password = "combined-customer-password"
        status, created = self.request("/api/customer-projects", "POST", {
            "customer": {
                "name": "Combined customer",
                "phone": "555-0150",
                "password": password,
            },
            "project": project,
        })

        self.assertEqual(status, 201)
        self.assertEqual(created["record"]["id"], "CPR-003")
        self.assertEqual(created["record"]["customer"]["id"], "CUS-001")
        self.assertEqual(created["record"]["customer"]["login_id"], "CUS-001")
        self.assertNotIn("password_hash", created["record"]["customer"])
        self.assertEqual(created["record"]["project"]["id"], "PRJ-902")
        self.assertEqual(created["initial_password"], password)
        stored = next(
            item for item in app.read_customer_project_records()
            if item["id"] == "CPR-003"
        )
        self.assertNotIn("password", stored["customer"])
        self.assertTrue(app.verify_password(password, stored["customer"]["password_hash"]))
        self.assertEqual(
            next(
                item["id"] for item in self.request("/api/customer-projects")[1]
                if item["project"] and item["project"]["id"] == "PRJ-902"
            ),
            "CPR-003",
        )

        project["name"] = "Updated combined project"
        status, updated = self.request("/api/customer-projects/CPR-003", "PUT", {
            "customer": {"name": "Updated combined customer", "phone": "555-0151"},
            "project": project,
        })
        self.assertEqual(status, 200)
        self.assertEqual(updated["record"]["customer"]["name"], "Updated combined customer")
        self.assertEqual(updated["record"]["project"]["name"], "Updated combined project")
        self.assertEqual(app.read_customers()[0]["project_ids"], ["PRJ-902"])

    def test_delete_customer_project_with_unassigned_projects(self):
        status, created = self.request("/api/customers", "POST", {
            "name": "Customer to delete",
            "phone": "555-0152",
            "project_ids": ["PRJ-901"],
        })
        self.assertEqual(status, 201)
        record = next(
            item for item in self.request("/api/customer-projects")[1]
            if item["customer"] and item["customer"]["id"] == created["customer"]["id"]
        )

        status, result = self.request(
            "/api/customer-projects/{}".format(record["id"]),
            "DELETE",
        )

        self.assertEqual(status, 200)
        self.assertEqual(result["deleted"], record["id"])
        self.assertIn("PRJ-901", {project["id"] for project in app.read_projects()})
        self.assertEqual(
            next(
                customer["project_ids"] for customer in app.read_customers()
                if customer["id"] == created["customer"]["id"]
            ),
            [],
        )
        customer_record = next(
            item for item in self.request("/api/customer-projects")[1]
            if item["customer"] and item["customer"]["id"] == created["customer"]["id"]
        )
        self.assertIsNone(customer_record["project"])

        status, result = self.request(
            "/api/customer-projects/{}".format(customer_record["id"]),
            "DELETE",
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["deleted"], customer_record["id"])
        self.assertEqual(
            [customer["id"] for customer in app.read_customers()],
            [],
        )
        status, result = self.request("/api/projects/PRJ-901", "DELETE")
        self.assertEqual(status, 200)
        self.assertEqual(result["deleted"], "PRJ-901")

    def test_monthly_report_separates_material_purchases_from_usage(self):
        status, material = self.request("/api/materials", "POST", {
            "name": "Cement",
            "category": "Cement",
            "unit": "bag",
            "purchase_price": 50,
            "minimum_stock": 0,
            "supplier_name": "",
        })
        self.assertEqual(status, 201)
        status, _ = self.request("/api/materials/{}/movements".format(material["id"]), "POST", {
            "movement": {
                "type": "Stock in",
                "quantity": 20,
                "date": "2026-04-01",
                "supplier_name": "",
                "unit_price": 50,
                "project_id": "",
                "note": "",
            },
        })
        self.assertEqual(status, 200)
        status, _ = self.request("/api/materials/{}/movements".format(material["id"]), "POST", {
            "movement": {
                "type": "Stock out",
                "quantity": 4,
                "date": "2026-04-15",
                "project_id": "PRJ-900",
                "note": "",
            },
        })
        self.assertEqual(status, 200)

        report = self.request("/api/reports?month=2026-04")[1]
        self.assertEqual(report["summary"]["material_purchases"], 1000)
        self.assertEqual(report["summary"]["material_usage"], 200)
        self.assertEqual(report["project_profit_loss"][0]["material_usage"], 200)

    def test_rejects_invalid_report_month(self):
        status, result = self.request("/api/reports?month=2026-13")
        self.assertEqual(status, 400)
        self.assertIn("valid report month", result["error"])


if __name__ == "__main__":
    unittest.main()
