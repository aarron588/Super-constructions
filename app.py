import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import time
from datetime import date, timedelta
from contextlib import contextmanager
from functools import wraps
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from threading import Lock, local
from urllib.parse import parse_qs, unquote, urlparse

import phonenumbers
from phonenumbers.phonemetadata import PhoneMetadata
from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
STATIC_DIR = ROOT / "static"
CUSTOMERS_FILE = ROOT / "data" / "customers.json"
PROJECTS_FILE = ROOT / "data" / "projects.json"
CUSTOMER_PROJECTS_FILE = ROOT / "data" / "customer_projects.json"
ESTIMATES_FILE = ROOT / "data" / "estimates.json"
INVOICES_FILE = ROOT / "data" / "invoices.json"
MATERIALS_FILE = ROOT / "data" / "materials.json"
EXPENSES_FILE = ROOT / "data" / "expenses.json"
SUPPLIERS_FILE = ROOT / "data" / "suppliers.json"
EMPLOYEES_FILE = ROOT / "data" / "employees.json"
PROGRESS_FILE = ROOT / "data" / "progress.json"
PAYMENTS_FILE = ROOT / "data" / "payments.json"
SESSION_COOKIE_MAX_AGE = 12 * 60 * 60
_sessions = {}
_sessions_lock = Lock()
_database_pool_lock = Lock()
_database_pool = None
_database_pool_url = None
PROJECTS_FILE.parent.mkdir(exist_ok=True)
_store_read_state = local()


def read_store(file_path):
    state = getattr(_store_read_state, "value", None)
    cache_key = str(file_path.resolve())
    if state is not None and cache_key in state["records"]:
        return state["records"][cache_key]

    database_url = get_database_url()
    if database_url:
        if state is not None:
            load_database_cache(state, database_url)
            collection = file_path.stem
            if collection not in state["database_records"]:
                records = read_store_from_file(file_path)
                state["database_records"][collection] = records
                state["pending_seeds"][collection] = records
            else:
                records = state["database_records"][collection]
        else:
            records = read_database_store(file_path, database_url)
    else:
        records = read_store_from_file(file_path)

    if state is not None:
        state["records"][cache_key] = records
    return records


def load_database_cache(state, database_url):
    if state["database_loaded"]:
        return

    connection = state["connection"]
    if connection is None:
        raise RuntimeError("A database connection is required to load application data")
    ensure_database_table(connection)
    cursor = connection.cursor()
    try:
        cursor.execute("SELECT collection, records FROM app_data")
        rows = cursor.fetchall()
    finally:
        cursor.close()
    state["database_records"] = {
        collection: json.loads(records) if isinstance(records, str) else records
        for collection, records in rows
    }
    state["database_loaded"] = True


def save_database_seeds(state):
    pending = state["pending_seeds"]
    if not pending:
        return

    values = []
    parameters = []
    for collection, records in pending.items():
        values.append("(%s, %s::jsonb)")
        parameters.extend((collection, json.dumps(records)))
    query = (
        "INSERT INTO app_data (collection, records) VALUES "
        + ", ".join(values)
        + " ON CONFLICT (collection) DO NOTHING"
    )
    execute_database(state["connection"], query, tuple(parameters))


def cache_store_reads(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        if getattr(_store_read_state, "value", None) is not None:
            return function(*args, **kwargs)

        state = {
            "records": {},
            "database_loaded": False,
            "database_records": {},
            "pending_seeds": {},
            "connection": None,
        }
        _store_read_state.value = state
        try:
            if get_database_url():
                with database_connection() as connection:
                    state["connection"] = connection
                    result = function(*args, **kwargs)
                    save_database_seeds(state)
                    return result
            return function(*args, **kwargs)
        finally:
            _store_read_state.value = None

    return wrapped


def get_database_url():
    return os.environ.get("DATABASE_URL", "").strip()


def database_connection_kwargs(database_url):
    parsed_url = urlparse(database_url)
    if parsed_url.scheme not in {"postgres", "postgresql"} or not parsed_url.hostname:
        raise ValueError("DATABASE_URL must be a PostgreSQL connection URL")

    query = parse_qs(parsed_url.query)
    sslmode = query.get("sslmode", ["prefer"])[0]
    return {
        "user": unquote(parsed_url.username or ""),
        "password": unquote(parsed_url.password or ""),
        "host": parsed_url.hostname,
        "port": parsed_url.port or 5432,
        "database": unquote(parsed_url.path.lstrip("/")),
        "sslmode": sslmode,
        "connect_timeout": 20,
    }


def get_database_pool():
    global _database_pool, _database_pool_url
    database_url = get_database_url()
    connection_kwargs = database_connection_kwargs(database_url)

    with _database_pool_lock:
        if _database_pool is not None and _database_pool_url == database_url:
            return _database_pool

        if _database_pool is not None:
            _database_pool.close()

        try:
            from psycopg_pool import ConnectionPool
        except ImportError as error:
            raise RuntimeError(
                "DATABASE_URL is set, but psycopg is not installed. "
                "Install the project dependencies with `python -m pip install -r requirements.txt`."
            ) from error

        _database_pool = ConnectionPool(
            kwargs=connection_kwargs,
            min_size=1,
            max_size=10,
            timeout=20,
            open=True,
        )
        _database_pool_url = database_url
        return _database_pool


def warm_database_pool():
    if not get_database_url():
        return
    with database_connection() as connection:
        ensure_database_table(connection)
        ensure_admin_users_table(connection)


@contextmanager
def database_connection():
    with get_database_pool().connection() as connection:
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise


def execute_database(connection, query, parameters=None, fetchone=False):
    cursor = connection.cursor()
    try:
        if parameters is None:
            cursor.execute(query)
        else:
            cursor.execute(query, parameters)
        return cursor.fetchone() if fetchone else None
    finally:
        cursor.close()


def ensure_database_table(connection):
    execute_database(
        connection,
        "CREATE TABLE IF NOT EXISTS app_data "
        "(collection TEXT PRIMARY KEY, records JSONB NOT NULL)"
    )


def ensure_admin_users_table(connection):
    execute_database(
        connection,
        "CREATE TABLE IF NOT EXISTS admin_users ("
        "id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, "
        "login_id TEXT NOT NULL, "
        "password_hash TEXT NOT NULL, "
        "created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)"
    )
    execute_database(
        connection,
        "CREATE UNIQUE INDEX IF NOT EXISTS admin_users_login_id_lower_idx "
        "ON admin_users (LOWER(login_id))"
    )


def admin_accounts_exist():
    database_url = get_database_url()
    if not database_url:
        raise RuntimeError("DATABASE_URL is not configured")
    with database_connection() as connection:
        ensure_admin_users_table(connection)
        row = execute_database(
            connection,
            "SELECT EXISTS (SELECT 1 FROM admin_users)",
            fetchone=True,
        )
        return bool(row and row[0])


def read_admin_user(login_id):
    database_url = get_database_url()
    if not database_url:
        raise RuntimeError("DATABASE_URL is not configured")
    with database_connection() as connection:
        ensure_admin_users_table(connection)
        row = execute_database(
            connection,
            "SELECT login_id, password_hash FROM admin_users "
            "WHERE LOWER(login_id) = LOWER(%s)",
            (login_id,),
            fetchone=True,
        )
        if row is None:
            return None
        return {"login_id": row[0], "password_hash": row[1]}


def create_first_admin(login_id, password_hash):
    database_url = get_database_url()
    if not database_url:
        raise RuntimeError("DATABASE_URL is not configured")
    with database_connection() as connection:
        ensure_admin_users_table(connection)
        execute_database(connection, "LOCK TABLE admin_users IN EXCLUSIVE MODE")
        row = execute_database(
            connection,
            "SELECT EXISTS (SELECT 1 FROM admin_users)",
            fetchone=True,
        )
        if row and row[0]:
            return False
        execute_database(
            connection,
            "INSERT INTO admin_users (login_id, password_hash) VALUES (%s, %s)",
            (login_id, password_hash),
        )
        return True


def read_database_store(file_path, database_url):
    collection = file_path.stem
    seed_records = read_store_from_file(file_path)
    with database_connection() as connection:
        ensure_database_table(connection)
        execute_database(
            connection,
            "INSERT INTO app_data (collection, records) VALUES (%s, %s::jsonb) "
            "ON CONFLICT (collection) DO NOTHING",
            (collection, json.dumps(seed_records)),
        )
        row = execute_database(
            connection,
            "SELECT records FROM app_data WHERE collection = %s",
            (collection,),
            fetchone=True,
        )
    if row is None:
        raise RuntimeError(f"Database collection {collection!r} could not be loaded")
    return json.loads(row[0]) if isinstance(row[0], str) else row[0]


def read_store_from_file(file_path):
    if not file_path.exists():
        return []
    content = file_path.read_text(encoding="utf-8")
    return json.loads(content) if content.strip() else []


def write_store(file_path, records):
    database_url = get_database_url()
    if database_url:
        with database_connection() as connection:
            ensure_database_table(connection)
            execute_database(
                connection,
                "INSERT INTO app_data (collection, records) VALUES (%s, %s::jsonb) "
                "ON CONFLICT (collection) DO UPDATE SET records = EXCLUDED.records",
                (file_path.stem, json.dumps(records)),
            )
        return
    file_path.write_text(json.dumps(records, indent=2), encoding="utf-8")


def database_collection_exists(file_path):
    database_url = get_database_url()
    if not database_url:
        return file_path.exists()
    with database_connection() as connection:
        ensure_database_table(connection)
        row = execute_database(
            connection,
            "SELECT collection FROM app_data WHERE collection = %s",
            (file_path.stem,),
            fetchone=True,
        )
        return row is not None


def new_customer_project_record(records, project=None, customer=None):
    return {
        "id": next_id(records, "CPR"),
        "project": project,
        "customer": customer,
    }


def read_customer_project_records():
    if database_collection_exists(CUSTOMER_PROJECTS_FILE):
        return read_store(CUSTOMER_PROJECTS_FILE)

    legacy_projects = read_store(PROJECTS_FILE)
    legacy_customers = read_store(CUSTOMERS_FILE)
    projects_by_id = {
        project.get("id"): dict(project)
        for project in legacy_projects
        if project.get("id")
    }
    customers = []
    customers_by_project = {}

    for customer in legacy_customers:
        account = {
            key: value for key, value in customer.items()
            if key not in {"project_ids", "projects", "password", "initial_password"}
        }
        account.setdefault("active", True)
        if not account.get("id"):
            account["id"] = next_id(customers, "CUS")
        account.setdefault("login_id", account["id"])
        customers.append(account)

        project_ids = set(customer.get("project_ids", []))
        for old_project in customer.get("projects", []):
            project_id = old_project.get("id")
            if not project_id:
                continue
            project_ids.add(project_id)
            projects_by_id.setdefault(project_id, dict(old_project))
        for project_id in project_ids:
            customers_by_project.setdefault(project_id, []).append(account)

    records = []
    assigned_customers = set()
    for project in projects_by_id.values():
        project.pop("customer_id", None)
        project.pop("customer_name", None)
        assigned = customers_by_project.get(project["id"], [])
        if not assigned:
            records.append(new_customer_project_record(records, project=project))
            continue
        for customer in assigned:
            records.append(new_customer_project_record(
                records,
                project=project,
                customer=customer,
            ))
            assigned_customers.add(customer["id"])

    for customer in customers:
        if customer["id"] not in assigned_customers:
            records.append(new_customer_project_record(records, customer=customer))

    write_store(CUSTOMER_PROJECTS_FILE, records)
    return records


def write_customer_project_records(records):
    write_store(CUSTOMER_PROJECTS_FILE, records)


def read_projects():
    projects = {}
    for record in read_customer_project_records():
        project = record.get("project")
        if isinstance(project, dict) and project.get("id"):
            projects[project["id"]] = project
    return list(projects.values())


def write_projects(projects):
    projects_by_id = {project["id"]: project for project in projects}
    records = read_customer_project_records()
    updated_records = []
    existing_project_ids = set()

    for record in records:
        existing_project = record.get("project")
        if not existing_project:
            updated_records.append(record)
            continue
        project_id = existing_project["id"]
        if project_id in projects_by_id:
            record["project"] = projects_by_id[project_id]
            updated_records.append(record)
            existing_project_ids.add(project_id)
        elif record.get("customer"):
            record["project"] = None
            updated_records.append(record)

    for project in projects:
        if project["id"] not in existing_project_ids:
            updated_records.append(new_customer_project_record(updated_records, project=project))
            existing_project_ids.add(project["id"])
    write_store(CUSTOMER_PROJECTS_FILE, updated_records)


def read_customers():
    customers = {}
    for record in read_customer_project_records():
        customer = record.get("customer")
        if not isinstance(customer, dict) or not customer.get("id"):
            continue
        account = customers.setdefault(customer["id"], {
            **customer,
            "project_ids": [],
        })
        project = record.get("project")
        if isinstance(project, dict) and project.get("id") not in account["project_ids"]:
            account["project_ids"].append(project["id"])
    return list(customers.values())


def write_customers(customers):
    accounts = {customer["id"]: customer for customer in customers}
    records = read_customer_project_records()
    projects_by_id = {
        record["project"]["id"]: record["project"]
        for record in records
        if isinstance(record.get("project"), dict) and record["project"].get("id")
    }
    updated_records = []
    attached = set()

    for record in records:
        old_customer = record.get("customer")
        if not old_customer or old_customer.get("id") not in accounts:
            updated_records.append(record)
            continue
        customer = accounts[old_customer["id"]]
        project = record.get("project")
        project_id = project.get("id") if isinstance(project, dict) else None
        project_ids = set(customer.get("project_ids", []))
        if project_id and project_id in project_ids:
            record["customer"] = {
                key: value for key, value in customer.items()
                if key != "project_ids"
            }
            updated_records.append(record)
            attached.add((customer["id"], project_id))
        elif project is None and not project_ids:
            record["customer"] = {
                key: value for key, value in customer.items()
                if key != "project_ids"
            }
            updated_records.append(record)
            attached.add((customer["id"], None))
        elif project:
            record["customer"] = None
            updated_records.append(record)

    for customer in customers:
        account = {
            key: value for key, value in customer.items()
            if key not in {"project_ids", "password", "initial_password"}
        }
        project_ids = list(dict.fromkeys(customer.get("project_ids", [])))
        if not project_ids and (customer["id"], None) not in attached:
            updated_records.append(new_customer_project_record(updated_records, customer=account))
            attached.add((customer["id"], None))
        for project_id in project_ids:
            if project_id not in projects_by_id or (customer["id"], project_id) in attached:
                continue
            updated_records.append(new_customer_project_record(
                updated_records,
                project=projects_by_id[project_id],
                customer=account,
            ))
            attached.add((customer["id"], project_id))
    write_store(CUSTOMER_PROJECTS_FILE, updated_records)


def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310_000)
    return "pbkdf2_sha256${}${}".format(
        base64.urlsafe_b64encode(salt).decode("ascii"),
        base64.urlsafe_b64encode(digest).decode("ascii"),
    )


def verify_password(password, stored_hash):
    try:
        algorithm, encoded_salt, encoded_digest = stored_hash.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        salt = base64.urlsafe_b64decode(encoded_salt.encode("ascii"))
        expected = base64.urlsafe_b64decode(encoded_digest.encode("ascii"))
    except (AttributeError, ValueError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310_000)
    return hmac.compare_digest(actual, expected)


def phone_region_data(region):
    metadata = PhoneMetadata.metadata_for_region(region)
    phone_description = metadata.mobile if metadata and metadata.mobile else (
        metadata.general_desc if metadata else None
    )
    possible_lengths = phone_description.possible_length if phone_description else ()
    if not any(length > 0 for length in possible_lengths) and metadata:
        possible_lengths = metadata.general_desc.possible_length
    return {
        "region": region,
        "calling_code": str(phonenumbers.country_code_for_region(region)),
        "possible_lengths": sorted({length for length in possible_lengths if length > 0}),
    }


def validate_customer(customer):
    if not isinstance(customer, dict):
        raise ValueError("Customer details must be an object")
    name = str(customer.get("name", "")).strip()
    phone = str(customer.get("phone", "")).strip()
    project_ids = customer.get("project_ids", [])
    password = customer.get("password")
    if not name or len(name) > 120:
        raise ValueError("Enter a customer name of 1 to 120 characters")
    if len(phone) > 40:
        raise ValueError("Phone number must be 40 characters or fewer")
    if password is not None and (
        not isinstance(password, str) or len(password) < 12 or len(password) > 1024
    ):
        raise ValueError("A custom password must be between 12 and 1024 characters")
    if not isinstance(project_ids, list) or len(project_ids) > 100:
        raise ValueError("Choose valid projects for this customer")
    project_ids = list(dict.fromkeys(str(project_id).strip() for project_id in project_ids))
    available_ids = {project.get("id") for project in read_projects()}
    if any(not project_id or project_id not in available_ids for project_id in project_ids):
        raise ValueError("Select existing projects for this customer")
    customer.update({"name": name, "phone": phone, "project_ids": project_ids})


def public_customer(customer):
    result = {
        key: value for key, value in customer.items()
        if key not in {"password_hash", "initial_password"}
    }
    result.setdefault("active", True)
    return result


def public_customer_project(record):
    customer = record.get("customer")
    return {
        "id": record["id"],
        "customer": public_customer(customer) if isinstance(customer, dict) else None,
        "project": record.get("project"),
    }


def next_customer_id():
    return next_id(read_customers(), "CUS")


def parse_json_request(handler):
    content_length = int(handler.headers.get("Content-Length", "0"))
    if content_length <= 0 or content_length > 1024 * 1024:
        raise ValueError("Request must be between 1 byte and 1 MB")
    return json.loads(handler.rfile.read(content_length).decode("utf-8"))


def validate_project(project):
    if not isinstance(project, dict):
        raise ValueError("Project details must be an object")

    required = ("name", "location", "start_date", "expected_completion_date")
    if any(not str(project.get(field, "")).strip() for field in required):
        raise ValueError("Project name, location and dates are required")
    project.pop("customer_id", None)
    project.pop("customer_name", None)

    try:
        start = date.fromisoformat(project["start_date"])
        completion = date.fromisoformat(project["expected_completion_date"])
    except (TypeError, ValueError):
        raise ValueError("Enter valid project dates")
    if completion < start:
        raise ValueError("Expected completion date must be on or after the start date")

    if project.get("status", "Planning") not in {"Planning", "In progress", "On hold", "Completed"}:
        raise ValueError("Select a valid project status")
    try:
        progress = int(project.get("progress", 0))
        budget = float(project.get("budget", 0))
        contract_amount = float(project.get("contract_amount", 0))
    except (TypeError, ValueError):
        raise ValueError("Progress and amounts must be valid numbers")
    if progress < 0 or progress > 100:
        raise ValueError("Progress must be between 0 and 100")
    if not math.isfinite(budget) or not math.isfinite(contract_amount) or budget < 0 or contract_amount < 0:
        raise ValueError("Budget and contract amount must be zero or greater")

    project["progress"] = progress
    project["budget"] = budget
    project["contract_amount"] = contract_amount
    project["status"] = project.get("status", "Planning")
    project["supervisor"] = str(project.get("supervisor", "")).strip()


def next_project_id():
    numbers = [
        int(item["id"].split("-")[-1])
        for item in read_projects()
        if re.fullmatch(r"PRJ-\d+", item.get("id", ""))
    ]
    return f"PRJ-{max(numbers, default=0) + 1:03d}"


def read_estimates():
    return read_store(ESTIMATES_FILE)


def write_estimates(estimates):
    write_store(ESTIMATES_FILE, estimates)


def read_invoices():
    return read_store(INVOICES_FILE)


def write_invoices(invoices):
    write_store(INVOICES_FILE, invoices)


def read_materials():
    return read_store(MATERIALS_FILE)


def write_materials(materials):
    write_store(MATERIALS_FILE, materials)


def read_expenses():
    return read_store(EXPENSES_FILE)


def write_expenses(expenses):
    write_store(EXPENSES_FILE, expenses)


def read_suppliers():
    return read_store(SUPPLIERS_FILE)


def write_suppliers(suppliers):
    write_store(SUPPLIERS_FILE, suppliers)


def read_employees():
    return read_store(EMPLOYEES_FILE)


def write_employees(employees):
    write_store(EMPLOYEES_FILE, employees)


def read_progress():
    return read_store(PROGRESS_FILE)


def write_progress(entries):
    write_store(PROGRESS_FILE, entries)


def read_payments():
    return read_store(PAYMENTS_FILE)


def write_payments(payments):
    write_store(PAYMENTS_FILE, payments)


def validate_estimate(estimate):
    if not isinstance(estimate, dict):
        raise ValueError("Estimate details must be an object")

    required = ("project_id", "valid_until")
    if any(not str(estimate.get(field, "")).strip() for field in required):
        raise ValueError("Select a project and validity date")
    project = next((item for item in read_projects() if item.get("id") == estimate["project_id"]), None)
    if not project:
        raise ValueError("Select an existing project")

    try:
        date.fromisoformat(estimate["valid_until"])
    except (TypeError, ValueError):
        raise ValueError("Enter a valid estimate validity date")

    items = estimate.get("items")
    allowed_categories = {"Material", "Labour", "Equipment", "Transport", "Other"}
    if not isinstance(items, list) or not items or len(items) > 100:
        raise ValueError("Add between 1 and 100 estimate items")

    subtotal = 0
    validated_items = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each estimate item must be an object")
        description = str(item.get("description", "")).strip()
        category = item.get("category")
        if not description or category not in allowed_categories:
            raise ValueError("Each item needs a description and valid category")
        try:
            quantity = float(item.get("quantity", 0))
            unit_price = float(item.get("unit_price", 0))
        except (TypeError, ValueError):
            raise ValueError("Item quantities and rates must be valid numbers")
        if not math.isfinite(quantity) or not math.isfinite(unit_price) or quantity <= 0 or unit_price < 0:
            raise ValueError("Item quantities must be greater than zero and rates cannot be negative")
        amount = quantity * unit_price
        if not math.isfinite(amount):
            raise ValueError("Estimate item amount is too large")
        amount = round(amount, 2)
        subtotal += amount
        if not math.isfinite(subtotal):
            raise ValueError("Estimate subtotal is too large")
        validated_items.append({
            "description": description,
            "category": category,
            "quantity": quantity,
            "unit": str(item.get("unit", "unit")).strip() or "unit",
            "unit_price": unit_price,
            "amount": amount,
        })

    try:
        discount_percent = float(estimate.get("discount_percent", 0))
        gst_percent = float(estimate.get("gst_percent", 0))
    except (TypeError, ValueError):
        raise ValueError("Discount and GST must be valid percentages")
    if (not math.isfinite(discount_percent) or not math.isfinite(gst_percent)
            or discount_percent < 0 or discount_percent > 100
            or gst_percent < 0 or gst_percent > 100):
        raise ValueError("Discount and GST must be between 0 and 100 percent")

    discount_amount = round(subtotal * (discount_percent / 100), 2)
    taxable_amount = subtotal - discount_amount
    gst_amount = round(taxable_amount * (gst_percent / 100), 2)
    if not math.isfinite(gst_amount) or not math.isfinite(taxable_amount + gst_amount):
        raise ValueError("Estimate total is too large")
    estimate.update({
        "project_name": project["name"],
        "items": validated_items,
        "discount_percent": discount_percent,
        "gst_percent": gst_percent,
        "subtotal": round(subtotal, 2),
        "discount_amount": discount_amount,
        "gst_amount": gst_amount,
        "total": round(taxable_amount + gst_amount, 2),
        "notes": str(estimate.get("notes", "")).strip(),
        "status": estimate.get("status", "Draft"),
    })
    if estimate["status"] not in {"Draft", "Sent", "Accepted", "Rejected"}:
        raise ValueError("Select a valid estimate status")


def next_estimate_id():
    numbers = [
        int(item["id"].split("-")[-1])
        for item in read_estimates()
        if re.fullmatch(r"EST-\d+", item.get("id", ""))
    ]
    return f"EST-{max(numbers, default=0) + 1:03d}"


def next_invoice_id():
    numbers = [
        int(item["id"].split("-")[-1])
        for item in read_invoices()
        if re.fullmatch(r"INV-\d+", item.get("id", ""))
    ]
    return f"INV-{max(numbers, default=0) + 1:03d}"


def validate_invoice_payment(invoice, payment):
    if not isinstance(payment, dict):
        raise ValueError("Payment details must be an object")
    try:
        amount = float(payment.get("amount", 0))
    except (TypeError, ValueError):
        raise ValueError("Payment amount must be a valid number")
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("Payment amount must be greater than zero")
    amount = round(amount, 2)
    balance = round(float(invoice.get("balance", 0)), 2)
    if amount > balance:
        raise ValueError("Payment amount cannot exceed the remaining balance")

    method = payment.get("method")
    if method not in {"Cash", "UPI", "Bank transfer", "Other"}:
        raise ValueError("Select a valid payment method")
    payment_date = str(payment.get("date", "")).strip()
    try:
        date.fromisoformat(payment_date)
    except ValueError:
        raise ValueError("Enter a valid payment date")

    entry = {
        "amount": amount,
        "method": method,
        "date": payment_date,
    }
    payments = invoice.setdefault("payments", [])
    payments.append(entry)
    invoice["paid_amount"] = round(float(invoice.get("paid_amount", 0)) + amount, 2)
    invoice["balance"] = round(float(invoice["total"]) - invoice["paid_amount"], 2)
    invoice["status"] = "Paid" if invoice["balance"] == 0 else "Partially paid"


def allocate_project_advances(project_id, invoice_total, payments, invoices):
    applied_by_advance = {}
    for invoice in invoices:
        for payment in invoice.get("payments", []):
            advance_id = payment.get("advance_payment_id")
            if advance_id:
                applied_by_advance[advance_id] = round(
                    applied_by_advance.get(advance_id, 0) + float(payment.get("amount", 0)), 2
                )

    remaining_invoice_balance = round(float(invoice_total), 2)
    applied_payments = []
    advances = sorted(
        (
            payment for payment in payments
            if payment.get("kind") == "Advance"
            and payment.get("direction") == "Incoming"
            and payment.get("project_id") == project_id
        ),
        key=lambda payment: (payment.get("date", ""), payment.get("id", "")),
    )
    for advance in advances:
        available = round(
            float(advance.get("amount", 0)) - applied_by_advance.get(advance.get("id"), 0), 2
        )
        amount = min(remaining_invoice_balance, max(0, available))
        if amount <= 0:
            continue
        applied_payments.append({
            "amount": amount,
            "method": advance.get("method", ""),
            "date": advance.get("date", ""),
            "kind": "Advance",
            "advance_payment_id": advance.get("id", ""),
        })
        remaining_invoice_balance = round(remaining_invoice_balance - amount, 2)
        if remaining_invoice_balance <= 0:
            break
    applied_amount = round(float(invoice_total) - remaining_invoice_balance, 2)
    return applied_payments, applied_amount, remaining_invoice_balance


def validate_material(material):
    if not isinstance(material, dict):
        raise ValueError("Material details must be an object")

    name = str(material.get("name", "")).strip()
    category = material.get("category")
    unit = str(material.get("unit", "unit")).strip()
    if not name or len(name) > 120 or not isinstance(category, str) or category not in {
        "Cement", "Steel", "Sand", "Bricks", "Gravel", "Paint", "Tiles", "Other"
    } or not unit or len(unit) > 24:
        raise ValueError("Enter a material name, valid category, and unit")

    try:
        purchase_price = float(material.get("purchase_price", 0))
        minimum_stock = float(material.get("minimum_stock", 0))
    except (TypeError, ValueError):
        raise ValueError("Purchase price and minimum stock must be valid numbers")
    if (not math.isfinite(purchase_price) or not math.isfinite(minimum_stock)
            or purchase_price < 0 or purchase_price > 1_000_000_000_000
            or minimum_stock < 0 or minimum_stock > 1_000_000_000):
        raise ValueError("Purchase price and minimum stock must be within supported limits")

    supplier_name = str(material.get("supplier_name", "")).strip()
    if len(supplier_name) > 120:
        raise ValueError("Supplier name must be 120 characters or fewer")

    material.update({
        "name": name,
        "category": category,
        "unit": unit,
        "purchase_price": round(purchase_price, 2),
        "minimum_stock": round(minimum_stock, 3),
        "supplier_name": supplier_name,
    })


def next_material_id():
    numbers = [
        int(item["id"].split("-")[-1])
        for item in read_materials()
        if re.fullmatch(r"MAT-\d+", item.get("id", ""))
    ]
    return f"MAT-{max(numbers, default=0) + 1:03d}"


def validate_stock_movement(material, movement):
    if not isinstance(movement, dict):
        raise ValueError("Stock movement details must be an object")
    movement_type = movement.get("type")
    if not isinstance(movement_type, str) or movement_type not in {"Stock in", "Stock out"}:
        raise ValueError("Select Stock in or Stock out")

    try:
        quantity = float(movement.get("quantity", 0))
    except (TypeError, ValueError):
        raise ValueError("Movement quantity must be a valid number")
    if not math.isfinite(quantity) or quantity <= 0:
        raise ValueError("Movement quantity must be greater than zero")
    quantity = round(quantity, 3)
    if quantity <= 0:
        raise ValueError("Movement quantity must be at least 0.001")
    if movement_type == "Stock out" and quantity > float(material.get("quantity", 0)):
        raise ValueError("Stock out quantity cannot exceed the available quantity")

    movement_date = str(movement.get("date", "")).strip()
    try:
        date.fromisoformat(movement_date)
    except (TypeError, ValueError):
        raise ValueError("Enter a valid movement date")

    project_id = str(movement.get("project_id", "")).strip()
    project = None
    if project_id:
        if movement_type != "Stock out":
            raise ValueError("Projects can only be assigned to stock out movements")
        project = next((item for item in read_projects() if item.get("id") == project_id), None)
        if not project:
            raise ValueError("Select an existing project")

    supplier_name = str(movement.get("supplier_name", "")).strip()
    if movement_type == "Stock in":
        supplier_name = supplier_name or material.get("supplier_name", "")
        try:
            unit_price = float(movement.get("unit_price", material.get("purchase_price", 0)))
        except (TypeError, ValueError):
            raise ValueError("Unit purchase price must be a valid number")
        if not math.isfinite(unit_price) or unit_price < 0 or unit_price > 1_000_000_000_000:
            raise ValueError("Unit purchase price must be within supported limits")
        unit_price = round(unit_price, 2)
    else:
        unit_price = round(float(material.get("purchase_price", 0)), 2)

    note = str(movement.get("note", "")).strip()
    if len(note) > 500:
        raise ValueError("Movement notes must be 500 characters or fewer")

    entry = {
        "id": f"{material['id']}-MOV-{len(material.get('movements', [])) + 1:03d}",
        "type": movement_type,
        "quantity": quantity,
        "date": movement_date,
        "supplier_name": supplier_name if movement_type == "Stock in" else "",
        "project_id": project["id"] if project else "",
        "project_name": project["name"] if project else "",
        "unit_price": unit_price,
        "note": note,
    }

    current_quantity = round(float(material.get("quantity", 0)), 3)
    if movement_type == "Stock in":
        new_quantity = round(current_quantity + quantity, 3)
        if new_quantity > 1_000_000_000:
            raise ValueError("Available stock cannot exceed 1,000,000,000 units")
        if new_quantity > 0:
            total_cost = current_quantity * float(material.get("purchase_price", 0)) + quantity * unit_price
            if not math.isfinite(total_cost):
                raise ValueError("Stock value is too large")
            material["purchase_price"] = round(total_cost / new_quantity, 2)
        material["quantity"] = new_quantity
        if supplier_name:
            material["supplier_name"] = supplier_name
    else:
        material["quantity"] = round(current_quantity - quantity, 3)
    material.setdefault("movements", []).append(entry)


def validate_expense(expense):
    if not isinstance(expense, dict):
        raise ValueError("Expense details must be an object")

    description = str(expense.get("description", "")).strip()
    category = expense.get("category")
    allowed_categories = {
        "Material", "Labour", "Transportation", "Equipment",
        "Electricity", "Maintenance", "Other",
    }
    if not description or len(description) > 160 or not isinstance(category, str) or category not in allowed_categories:
        raise ValueError("Enter a description and valid expense category")

    expense_date = str(expense.get("date", "")).strip()
    try:
        date.fromisoformat(expense_date)
    except (TypeError, ValueError):
        raise ValueError("Enter a valid expense date")

    try:
        amount = float(expense.get("amount", 0))
    except (TypeError, ValueError):
        raise ValueError("Expense amount must be a valid number")
    if not math.isfinite(amount) or amount <= 0 or amount > 1_000_000_000_000:
        raise ValueError("Expense amount must be greater than zero and within supported limits")
    amount = round(amount, 2)
    if amount <= 0:
        raise ValueError("Expense amount must be at least 0.01")

    project_id = str(expense.get("project_id", "")).strip()
    project = None
    if project_id:
        project = next((item for item in read_projects() if item.get("id") == project_id), None)
        if not project:
            raise ValueError("Select an existing project")

    payment_method = expense.get("payment_method")
    if not isinstance(payment_method, str) or payment_method not in {"Cash", "UPI", "Bank transfer", "Other"}:
        raise ValueError("Select a valid payment method")

    vendor = str(expense.get("vendor", "")).strip()
    notes = str(expense.get("notes", "")).strip()
    if len(vendor) > 120 or len(notes) > 500:
        raise ValueError("Vendor name or notes exceed the allowed length")

    expense.update({
        "description": description,
        "category": category,
        "date": expense_date,
        "amount": amount,
        "project_id": project["id"] if project else "",
        "project_name": project["name"] if project else "",
        "payment_method": payment_method,
        "vendor": vendor,
        "notes": notes,
    })


def next_expense_id():
    numbers = [
        int(item["id"].split("-")[-1])
        for item in read_expenses()
        if re.fullmatch(r"EXP-\d+", item.get("id", ""))
    ]
    return f"EXP-{max(numbers, default=0) + 1:03d}"


def next_id(records, prefix):
    numbers = [
        int(item["id"].split("-")[-1])
        for item in records
        if re.fullmatch(r"{}-\d+".format(re.escape(prefix)), item.get("id", ""))
    ]
    return "{}-{:03d}".format(prefix, max(numbers, default=0) + 1)


def validate_supplier(supplier):
    if not isinstance(supplier, dict):
        raise ValueError("Supplier details must be an object")
    name = str(supplier.get("name", "")).strip()
    contact_number = str(supplier.get("contact_number", "")).strip()
    email = str(supplier.get("email", "")).strip()
    address = str(supplier.get("address", "")).strip()
    gst_number = str(supplier.get("gst_number", "")).strip().upper()
    materials = supplier.get("materials_supplied", [])
    if isinstance(materials, str):
        materials = materials.splitlines()
    if not isinstance(materials, list):
        raise ValueError("Materials supplied must be a list")
    materials = list(dict.fromkeys(str(item).strip() for item in materials if str(item).strip()))
    if (not name or len(name) > 120 or len(contact_number) > 30 or len(email) > 120
            or len(address) > 300 or len(gst_number) > 20 or len(materials) > 30
            or any(len(item) > 80 for item in materials)):
        raise ValueError("Supplier details exceed the allowed limits")
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise ValueError("Enter a valid supplier email address")
    try:
        payment_terms_days = int(supplier.get("payment_terms_days", 0))
    except (TypeError, ValueError):
        raise ValueError("Payment terms must be a whole number of days")
    if payment_terms_days < 0 or payment_terms_days > 365:
        raise ValueError("Payment terms must be between 0 and 365 days")
    supplier.update({
        "name": name,
        "contact_number": contact_number,
        "email": email,
        "address": address,
        "gst_number": gst_number,
        "materials_supplied": materials,
        "payment_terms_days": payment_terms_days,
    })


def validate_supplier_bill(bill):
    if not isinstance(bill, dict):
        raise ValueError("Supplier bill details must be an object")
    description = str(bill.get("description", "")).strip()
    invoice_number = str(bill.get("invoice_number", "")).strip()
    bill_date = str(bill.get("date", "")).strip()
    due_date = str(bill.get("due_date", "")).strip()
    try:
        date.fromisoformat(bill_date)
        date.fromisoformat(due_date)
    except ValueError:
        raise ValueError("Enter valid bill and due dates")
    if date.fromisoformat(due_date) < date.fromisoformat(bill_date):
        raise ValueError("Bill due date cannot be before its issue date")
    if not description or len(description) > 160 or len(invoice_number) > 80:
        raise ValueError("Enter a bill description and a valid invoice number")
    try:
        amount = float(bill.get("amount", 0))
    except (TypeError, ValueError):
        raise ValueError("Bill amount must be a valid number")
    if not math.isfinite(amount) or amount <= 0 or amount > 1_000_000_000_000:
        raise ValueError("Bill amount must be greater than zero and within supported limits")
    amount = round(amount, 2)
    if amount <= 0:
        raise ValueError("Bill amount must be at least 0.01")
    project_id = str(bill.get("project_id", "")).strip()
    project = next((item for item in read_projects() if item.get("id") == project_id), None) if project_id else None
    if project_id and not project:
        raise ValueError("Select an existing project")
    bill.update({
        "description": description,
        "invoice_number": invoice_number,
        "date": bill_date,
        "due_date": due_date,
        "amount": amount,
        "project_id": project["id"] if project else "",
        "project_name": project["name"] if project else "",
        "paid_amount": 0,
        "payments": [],
    })


def validate_employee(employee):
    if not isinstance(employee, dict):
        raise ValueError("Employee details must be an object")
    name = str(employee.get("name", "")).strip()
    phone = str(employee.get("phone", "")).strip()
    role = str(employee.get("role", "")).strip()
    joined_on = str(employee.get("joined_on", "")).strip()
    status = employee.get("status", "Active")
    try:
        date.fromisoformat(joined_on)
        daily_wage = float(employee.get("daily_wage", 0))
    except (TypeError, ValueError):
        raise ValueError("Enter a valid joining date and daily wage")
    if (not name or len(name) > 120 or not role or len(role) > 80 or len(phone) > 30
            or not math.isfinite(daily_wage) or daily_wage <= 0 or daily_wage > 1_000_000_000):
        raise ValueError("Enter valid employee details and a positive daily wage")
    if not isinstance(status, str) or status not in {"Active", "Inactive"}:
        raise ValueError("Select Active or Inactive status")
    daily_wage = round(daily_wage, 2)
    if daily_wage <= 0:
        raise ValueError("Daily wage must be at least 0.01")
    employee.update({
        "name": name,
        "phone": phone,
        "role": role,
        "joined_on": joined_on,
        "daily_wage": daily_wage,
        "status": status,
    })


def validate_attendance(entry):
    if not isinstance(entry, dict):
        raise ValueError("Attendance details must be an object")
    attendance_date = str(entry.get("date", "")).strip()
    try:
        date.fromisoformat(attendance_date)
    except ValueError:
        raise ValueError("Enter a valid attendance date")
    status = entry.get("status")
    if not isinstance(status, str) or status not in {"Present", "Half day", "Absent"}:
        raise ValueError("Select Present, Half day, or Absent")
    project_id = str(entry.get("project_id", "")).strip()
    project = next((item for item in read_projects() if item.get("id") == project_id), None) if project_id else None
    if project_id and not project:
        raise ValueError("Select an existing project")
    notes = str(entry.get("notes", "")).strip()
    if len(notes) > 300:
        raise ValueError("Attendance notes must be 300 characters or fewer")
    entry.update({
        "date": attendance_date,
        "status": status,
        "project_id": project["id"] if project else "",
        "project_name": project["name"] if project else "",
        "notes": notes,
    })


def payroll_summary(employee, month):
    attendance = [entry for entry in employee.get("attendance", []) if entry.get("date", "").startswith(month)]
    units = sum(1 if entry.get("status") == "Present" else 0.5 if entry.get("status") == "Half day" else 0 for entry in attendance)
    earned = round(sum(
        (1 if entry.get("status") == "Present" else 0.5 if entry.get("status") == "Half day" else 0)
        * float(entry.get("daily_wage", employee.get("daily_wage", 0)))
        for entry in attendance
    ), 2)
    payments = [payment for payment in employee.get("salary_payments", []) if payment.get("month") == month]
    paid = round(sum(float(payment.get("amount", 0)) for payment in payments), 2)
    return {
        "attendance_days": units,
        "earned": earned,
        "paid": paid,
        "balance": max(0, round(earned - paid, 2)),
    }


def apply_bill_payment(bill, payment):
    try:
        amount = round(float(payment.get("amount", 0)), 2)
    except (TypeError, ValueError):
        raise ValueError("Payment amount must be a valid number")
    balance = round(float(bill.get("amount", 0)) - float(bill.get("paid_amount", 0)), 2)
    if not math.isfinite(amount) or amount <= 0 or amount > balance:
        raise ValueError("Payment amount must be positive and cannot exceed the bill balance")
    method = payment.get("method")
    if not isinstance(method, str) or method not in {"Cash", "UPI", "Bank transfer", "Other"}:
        raise ValueError("Select a valid payment method")
    payment_date = str(payment.get("date", "")).strip()
    try:
        date.fromisoformat(payment_date)
    except ValueError:
        raise ValueError("Enter a valid payment date")
    record = {
        "id": next_id(bill.get("payments", []), "BILLPAY"),
        "date": payment_date,
        "amount": amount,
        "method": method,
    }
    bill.setdefault("payments", []).append(record)
    bill["paid_amount"] = round(float(bill.get("paid_amount", 0)) + amount, 2)
    return record, round(float(bill["amount"]) - float(bill["paid_amount"]), 2)


def apply_salary_payment(employee, payment):
    month = str(payment.get("month", "")).strip()
    try:
        date.fromisoformat(month + "-01")
    except ValueError:
        raise ValueError("Select a valid payroll month")
    if not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("Select a valid payroll month")
    summary = payroll_summary(employee, month)
    try:
        amount = round(float(payment.get("amount", 0)), 2)
    except (TypeError, ValueError):
        raise ValueError("Salary payment amount must be a valid number")
    if not math.isfinite(amount) or amount <= 0 or amount > summary["balance"]:
        raise ValueError("Salary payment cannot exceed the remaining earned salary")
    method = payment.get("method")
    if not isinstance(method, str) or method not in {"Cash", "UPI", "Bank transfer", "Other"}:
        raise ValueError("Select a valid payment method")
    payment_date = str(payment.get("date", "")).strip()
    try:
        date.fromisoformat(payment_date)
    except ValueError:
        raise ValueError("Enter a valid payment date")
    record = {
        "id": next_id(employee.get("salary_payments", []), "SALPAY"),
        "month": month,
        "date": payment_date,
        "amount": amount,
        "method": method,
    }
    employee.setdefault("salary_payments", []).append(record)
    return record, round(summary["balance"] - amount, 2)


def validate_progress_entry(entry):
    if not isinstance(entry, dict):
        raise ValueError("Progress update details must be an object")
    project_id = str(entry.get("project_id", "")).strip()
    project = next((item for item in read_projects() if item.get("id") == project_id), None)
    if not project:
        raise ValueError("Select an existing project")
    entry_date = str(entry.get("date", "")).strip()
    try:
        date.fromisoformat(entry_date)
        progress = int(entry.get("progress", -1))
    except (TypeError, ValueError):
        raise ValueError("Enter a valid date and progress percentage")
    if progress < 0 or progress > 100:
        raise ValueError("Progress must be between 0 and 100")
    summary = str(entry.get("summary", "")).strip()
    if not summary or len(summary) > 300:
        raise ValueError("Enter a work update of 1 to 300 characters")
    completed = entry.get("completed_tasks", [])
    pending = entry.get("pending_tasks", [])
    if not isinstance(completed, list) or not isinstance(pending, list):
        raise ValueError("Completed and pending tasks must be lists")
    completed = [str(task).strip() for task in completed if str(task).strip()]
    pending = [str(task).strip() for task in pending if str(task).strip()]
    if len(completed) > 30 or len(pending) > 30 or any(len(task) > 160 for task in completed + pending):
        raise ValueError("Task lists may contain up to 30 items of 160 characters each")
    notes = str(entry.get("notes", "")).strip()
    if len(notes) > 500:
        raise ValueError("Progress notes must be 500 characters or fewer")
    entry.update({
        "project_id": project["id"],
        "project_name": project["name"],
        "date": entry_date,
        "progress": progress,
        "summary": summary,
        "completed_tasks": completed,
        "pending_tasks": pending,
        "notes": notes,
    })


@cache_store_reads
def build_payment_ledger():
    ledger = []
    for invoice in read_invoices():
        for index, payment in enumerate(invoice.get("payments", []), 1):
            ledger.append({
                "id": "{}-PAY-{:03d}".format(invoice["id"], index),
                "date": payment.get("date", ""),
                "direction": "Incoming",
                "kind": "Invoice",
                "party_name": invoice.get("project_name", ""),
                "project_id": invoice.get("project_id", ""),
                "project_name": invoice.get("project_name", ""),
                "reference": invoice["id"],
                "amount": float(payment.get("amount", 0)),
                "method": payment.get("method", ""),
            })
    for supplier in read_suppliers():
        for bill in supplier.get("bills", []):
            for index, payment in enumerate(bill.get("payments", []), 1):
                ledger.append({
                    "id": "{}-PAY-{:03d}".format(bill["id"], index),
                    "date": payment.get("date", ""),
                    "direction": "Outgoing",
                    "kind": "Supplier",
                    "party_name": supplier.get("name", ""),
                    "project_id": bill.get("project_id", ""),
                    "project_name": bill.get("project_name", ""),
                    "reference": bill.get("invoice_number") or bill["id"],
                    "amount": float(payment.get("amount", 0)),
                    "method": payment.get("method", ""),
                })
    for employee in read_employees():
        for payment in employee.get("salary_payments", []):
            ledger.append({
                "id": payment["id"],
                "date": payment.get("date", ""),
                "direction": "Outgoing",
                "kind": "Salary",
                "party_name": employee.get("name", ""),
                "project_id": payment.get("project_id", ""),
                "project_name": payment.get("project_name", ""),
                "reference": payment.get("month", ""),
                "amount": float(payment.get("amount", 0)),
                "method": payment.get("method", ""),
            })
    for payment in read_payments():
        ledger.append(payment)
    return sorted(ledger, key=lambda payment: (payment.get("date", ""), payment.get("id", "")), reverse=True)


def validate_other_payment(payment):
    if not isinstance(payment, dict):
        raise ValueError("Payment details must be an object")
    direction = payment.get("direction")
    if not isinstance(direction, str) or direction not in {"Incoming", "Outgoing"}:
        raise ValueError("Select Incoming or Outgoing")
    party_name = str(payment.get("party_name", "")).strip()
    category = str(payment.get("category", "")).strip()
    if not party_name or len(party_name) > 120 or not category or len(category) > 80:
        raise ValueError("Enter a payee/payer and payment category")
    try:
        amount = round(float(payment.get("amount", 0)), 2)
    except (TypeError, ValueError):
        raise ValueError("Payment amount must be a valid number")
    if not math.isfinite(amount) or amount <= 0 or amount > 1_000_000_000_000:
        raise ValueError("Payment amount must be greater than zero and within supported limits")
    payment_date = str(payment.get("date", "")).strip()
    try:
        date.fromisoformat(payment_date)
    except ValueError:
        raise ValueError("Enter a valid payment date")
    method = payment.get("method")
    if not isinstance(method, str) or method not in {"Cash", "UPI", "Bank transfer", "Other"}:
        raise ValueError("Select a valid payment method")
    project_id = str(payment.get("project_id", "")).strip()
    project = next((item for item in read_projects() if item.get("id") == project_id), None) if project_id else None
    if project_id and not project:
        raise ValueError("Select an existing project")
    notes = str(payment.get("notes", "")).strip()
    if len(notes) > 500:
        raise ValueError("Payment notes must be 500 characters or fewer")
    payment.update({
        "direction": direction,
        "kind": "Other",
        "party_name": party_name,
        "category": category,
        "amount": amount,
        "date": payment_date,
        "method": method,
        "project_id": project["id"] if project else "",
        "project_name": project["name"] if project else "",
        "reference": str(payment.get("reference", "")).strip()[:80],
        "notes": notes,
    })


def project_payroll_cost(employee, month=None):
    entries = employee.get("attendance", [])
    if month:
        entries = [entry for entry in entries if entry.get("date", "").startswith(month)]
    return round(
        sum(
            (1 if entry.get("status") == "Present" else 0.5 if entry.get("status") == "Half day" else 0)
            * float(entry.get("daily_wage", employee.get("daily_wage", 0)))
            for entry in entries
        ),
        2,
    )


@cache_store_reads
def build_reports(month):
    try:
        date.fromisoformat(month + "-01")
    except ValueError:
        raise ValueError("Select a valid report month")
    if not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("Select a valid report month")

    projects = read_projects()
    invoices = read_invoices()
    expenses = read_expenses()
    suppliers = read_suppliers()
    employees = read_employees()
    materials = read_materials()
    payments = build_payment_ledger()
    month_invoices = [invoice for invoice in invoices if invoice.get("issue_date", "").startswith(month)]
    month_expenses = [expense for expense in expenses if expense.get("date", "").startswith(month)]
    month_bills = [
        (supplier, bill)
        for supplier in suppliers
        for bill in supplier.get("bills", [])
        if bill.get("date", "").startswith(month)
    ]
    month_material_purchases = [
        (material, movement)
        for material in materials
        for movement in material.get("movements", [])
        if movement.get("type") == "Stock in" and movement.get("date", "").startswith(month)
    ]
    month_material_usage = [
        (material, movement)
        for material in materials
        for movement in material.get("movements", [])
        if movement.get("type") == "Stock out" and movement.get("date", "").startswith(month)
    ]
    month_payments = [payment for payment in payments if payment.get("date", "").startswith(month)]
    payroll_rows = []
    for employee in employees:
        payroll = payroll_summary(employee, month)
        if payroll["attendance_days"] or payroll["paid"]:
            payroll_rows.append({
                "employee_id": employee["id"],
                "employee_name": employee["name"],
                "role": employee["role"],
                **payroll,
            })

    expenses_by_category = {}
    for expense in month_expenses:
        expenses_by_category[expense["category"]] = round(
            expenses_by_category.get(expense["category"], 0) + float(expense["amount"]), 2
        )
    material_purchases = {}
    for material, movement in month_material_purchases:
        material_name = material.get("name", "Material")
        purchase_value = round(float(movement.get("quantity", 0)) * float(movement.get("unit_price", 0)), 2)
        material_purchases[material_name] = round(material_purchases.get(material_name, 0) + purchase_value, 2)

    project_rows = []
    for project in projects:
        revenue = round(sum(float(invoice.get("total", 0)) for invoice in invoices if invoice.get("project_id") == project["id"]), 2)
        project_expenses = round(sum(float(expense.get("amount", 0)) for expense in expenses if expense.get("project_id") == project["id"]), 2)
        supplier_costs = round(sum(
            float(bill.get("amount", 0))
            for supplier in suppliers for bill in supplier.get("bills", [])
            if bill.get("project_id") == project["id"]
        ), 2)
        material_usage = round(sum(
            float(movement.get("quantity", 0)) * float(movement.get("unit_price", 0))
            for material in materials for movement in material.get("movements", [])
            if movement.get("type") == "Stock out" and movement.get("project_id") == project["id"]
        ), 2)
        payroll_cost = round(sum(
            (1 if entry.get("status") == "Present" else 0.5 if entry.get("status") == "Half day" else 0)
            * float(entry.get("daily_wage", employee.get("daily_wage", 0)))
            for employee in employees
            for entry in employee.get("attendance", [])
            if entry.get("project_id") == project["id"]
        ), 2)
        costs = round(project_expenses + supplier_costs + material_usage + payroll_cost, 2)
        project_rows.append({
            "project_id": project["id"],
            "project_name": project["name"],
            "revenue": revenue,
            "expenses": project_expenses,
            "supplier_purchases": supplier_costs,
            "material_usage": material_usage,
            "payroll": payroll_cost,
            "total_cost": costs,
            "profit": round(revenue - costs, 2),
        })

    invoice_outstanding = round(sum(float(invoice.get("balance", 0)) for invoice in invoices), 2)
    supplier_outstanding = round(sum(
        max(0, float(bill.get("amount", 0)) - float(bill.get("paid_amount", 0)))
        for supplier in suppliers for bill in supplier.get("bills", [])
    ), 2)
    return {
        "month": month,
        "summary": {
            "revenue": round(sum(float(invoice.get("total", 0)) for invoice in month_invoices), 2),
            "collected": round(sum(float(payment.get("amount", 0)) for payment in month_payments if payment.get("direction") == "Incoming"), 2),
            "expenses": round(sum(float(expense.get("amount", 0)) for expense in month_expenses), 2),
            "supplier_purchases": round(sum(float(bill.get("amount", 0)) for _, bill in month_bills), 2),
            "material_purchases": round(sum(
                float(movement.get("quantity", 0)) * float(movement.get("unit_price", 0))
                for _, movement in month_material_purchases
            ), 2),
            "material_usage": round(sum(
                float(movement.get("quantity", 0)) * float(movement.get("unit_price", 0))
                for _, movement in month_material_usage
            ), 2),
            "salary_paid": round(sum(float(payment.get("amount", 0)) for payment in month_payments if payment.get("kind") == "Salary"), 2),
            "payroll_accrued": round(sum(row["earned"] for row in payroll_rows), 2),
            "gst_collected": round(sum(float(invoice.get("gst_amount", 0)) for invoice in month_invoices), 2),
            "invoice_outstanding": invoice_outstanding,
            "supplier_outstanding": supplier_outstanding,
            "payroll_outstanding": round(sum(row["balance"] for row in payroll_rows), 2),
        },
        "expenses_by_category": [
            {"category": category, "amount": amount}
            for category, amount in sorted(expenses_by_category.items())
        ],
        "material_purchases": [
            {"material": name, "amount": amount}
            for name, amount in sorted(material_purchases.items(), key=lambda item: item[1], reverse=True)
        ],
        "payroll": payroll_rows,
        "project_profit_loss": project_rows,
        "payments": month_payments,
    }


def compact_currency(value):
    value = float(value)
    if abs(value) >= 10_000_000:
        return "₹{:.1f}Cr".format(value / 10_000_000)
    if abs(value) >= 100_000:
        return "₹{:.1f}L".format(value / 100_000)
    return "₹{:,.0f}".format(value)


@cache_store_reads
def build_dashboard_data():
    projects = read_projects()
    invoices = read_invoices()
    expenses = read_expenses()
    suppliers = read_suppliers()
    employees = read_employees()
    month = date.today().strftime("%Y-%m")
    report = build_reports(month)
    revenue = round(sum(float(invoice.get("total", 0)) for invoice in invoices), 2)
    outstanding = round(
        report["summary"]["invoice_outstanding"]
        + report["summary"]["supplier_outstanding"]
        + report["summary"]["payroll_outstanding"],
        2,
    )
    total_expenses = round(
        sum(float(expense.get("amount", 0)) for expense in expenses)
        + sum(float(bill.get("amount", 0)) for supplier in suppliers for bill in supplier.get("bills", []))
        + sum(
            float(movement.get("quantity", 0)) * float(movement.get("unit_price", 0))
            for material in read_materials()
            for movement in material.get("movements", [])
            if movement.get("type") == "Stock out"
        )
        + sum(project_payroll_cost(employee) for employee in employees),
        2,
    )
    monthly_profit = round(
        report["summary"]["revenue"] - report["summary"]["expenses"]
        - report["summary"]["supplier_purchases"] - report["summary"]["material_usage"]
        - report["summary"]["payroll_accrued"],
        2,
    )
    active_projects = sum(project.get("status") == "In progress" for project in projects)
    completed_projects = sum(project.get("status") == "Completed" for project in projects)
    metrics = [
        {"label": "Total projects", "value": str(len(projects)), "change": "In the project register", "icon": "projects", "tone": "blue"},
        {"label": "Ongoing projects", "value": str(active_projects), "change": "Currently in progress", "icon": "ongoing", "tone": "orange"},
        {"label": "Completed projects", "value": str(completed_projects), "change": "Marked complete", "icon": "completed", "tone": "green"},
        {"label": "Total revenue", "value": compact_currency(revenue), "change": "From recorded invoices", "icon": "revenue", "tone": "green"},
        {"label": "Pending payments", "value": compact_currency(outstanding), "change": "Invoices, supplier bills, payroll", "icon": "payments", "tone": "red"},
        {"label": "Total expenses", "value": compact_currency(total_expenses), "change": "Recorded costs and accrued payroll", "icon": "expenses", "tone": "yellow"},
        {"label": "Monthly profit", "value": compact_currency(monthly_profit), "change": "Invoiced revenue less recorded costs", "icon": "profit", "tone": "teal"},
    ]
    dashboard_projects = []
    for project in sorted(projects, key=lambda item: (item.get("status") == "Completed", item.get("expected_completion_date", "")))[:4]:
        dashboard_projects.append({
            "name": project["name"],
            "location": project.get("location", ""),
            "progress": project.get("progress", 0),
            "status": project.get("status", "Planning"),
            "tone": {"Completed": "green", "In progress": "blue", "On hold": "orange"}.get(project.get("status"), "neutral"),
        })
    activities = []
    for payment in build_payment_ledger():
        activities.append({
            "title": "{} payment".format("Payment received" if payment.get("direction") == "Incoming" else "Payment sent"),
            "description": "{} · {}".format(compact_currency(payment.get("amount", 0)), payment.get("party_name", "")),
            "time": payment.get("date", ""),
            "kind": "payment",
            "date": payment.get("date", ""),
        })
    for entry in read_progress():
        activities.append({
            "title": "Project progress updated",
            "description": "{} · {}% complete".format(entry.get("project_name", ""), entry.get("progress", 0)),
            "time": entry.get("date", ""),
            "kind": "project",
            "date": entry.get("date", ""),
        })
    for expense in expenses:
        activities.append({
            "title": "Expense recorded",
            "description": "{} · {}".format(compact_currency(expense.get("amount", 0)), expense.get("description", "")),
            "time": expense.get("date", ""),
            "kind": "expense",
            "date": expense.get("date", ""),
        })
    activities = sorted(activities, key=lambda item: item["date"], reverse=True)[:5]
    return {"metrics": metrics, "projects": dashboard_projects, "activities": activities}


def project_has_linked_activity(project_id):
    return (
        any(estimate.get("project_id") == project_id for estimate in read_estimates())
        or any(invoice.get("project_id") == project_id for invoice in read_invoices())
        or any(expense.get("project_id") == project_id for expense in read_expenses())
        or any(entry.get("project_id") == project_id for entry in read_progress())
        or any(
            bill.get("project_id") == project_id
            for supplier in read_suppliers()
            for bill in supplier.get("bills", [])
        )
        or any(
            entry.get("project_id") == project_id
            for employee in read_employees()
            for entry in employee.get("attendance", [])
        )
        or any(payment.get("project_id") == project_id for payment in read_payments())
        or any(
            movement.get("project_id") == project_id
            for material in read_materials()
            for movement in material.get("movements", [])
        )
    )


def create_session(role, customer_id=None):
    token = secrets.token_urlsafe(32)
    with _sessions_lock:
        expired = [key for key, session in _sessions.items() if session["expires_at"] <= time.time()]
        for key in expired:
            del _sessions[key]
        _sessions[token] = {
            "role": role,
            "customer_id": customer_id,
            "expires_at": time.time() + SESSION_COOKIE_MAX_AGE,
        }
    return token


def get_session(handler, role):
    cookie = SimpleCookie()
    try:
        cookie.load(handler.headers.get("Cookie", ""))
    except CookieError:
        return None
    cookie_name = "customer_session" if role == "customer" else "admin_session"
    morsel = cookie.get(cookie_name)
    if morsel is None:
        return None
    with _sessions_lock:
        session = _sessions.get(morsel.value)
        if not session or session["role"] != role:
            return None
        if session["expires_at"] <= time.time():
            del _sessions[morsel.value]
            return None
        return dict(session)


def remove_customer_sessions(customer_id):
    with _sessions_lock:
        expired = [
            token for token, session in _sessions.items()
            if session.get("role") == "customer" and session.get("customer_id") == customer_id
        ]
        for token in expired:
            del _sessions[token]


class ConstructionHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_json(self, payload, status=200, headers=None):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def set_session_cookie(self, role, token=None):
        cookie_name = "customer_session" if role == "customer" else "admin_session"
        value = token or ""
        cookie = "{}={}; Path=/; HttpOnly; SameSite=Lax; Max-Age={}".format(
            cookie_name, value, SESSION_COOKIE_MAX_AGE if token else 0
        )
        if self.headers.get("X-Forwarded-Proto", "").casefold() == "https" or os.environ.get(
            "COOKIE_SECURE", ""
        ).casefold() in {"1", "true", "yes"}:
            cookie += "; Secure"
        return cookie

    def has_admin_session(self):
        return get_session(self, "admin") is not None

    def require_admin_api(self):
        if self.has_admin_session():
            return True
        self.send_json({"error": "Admin sign-in is required"}, 401)
        return False

    def require_customer_api(self):
        session = get_session(self, "customer")
        if session:
            return session
        self.send_json({"error": "Customer sign-in is required"}, 401)
        return None

    def handle_admin_setup(self):
        if not get_database_url():
            self.send_json({"error": "Admin account setup requires DATABASE_URL."}, 503)
            return
        try:
            credentials = parse_json_request(self)
            if not isinstance(credentials, dict) or set(credentials) != {"login_id", "password"}:
                raise ValueError("Provide a login ID and password")
            login_id = credentials["login_id"]
            password = credentials["password"]
            if (
                not isinstance(login_id, str) or not login_id.strip() or len(login_id.strip()) > 120
                or not isinstance(password, str) or len(password) < 12 or len(password) > 1024
            ):
                raise ValueError("Provide a login ID of up to 120 characters and a password of 12 to 1024 characters")
        except (json.JSONDecodeError, ValueError) as error:
            self.send_json({"error": str(error) or "Invalid admin details"}, 400)
            return

        if not create_first_admin(login_id.strip(), hash_password(password)):
            self.send_json({"error": "Admin setup is already complete."}, 409)
            return
        self.send_json({"created": True}, 201)

    def handle_admin_login(self):
        try:
            credentials = parse_json_request(self)
            if not isinstance(credentials, dict) or set(credentials) != {"login_id", "password"}:
                raise ValueError("Provide a login ID and password")
            login_id = credentials["login_id"]
            password = credentials["password"]
            if (
                not isinstance(login_id, str) or not login_id.strip() or len(login_id) > 120
                or not isinstance(password, str) or not password or len(password) > 1024
            ):
                raise ValueError("Provide a login ID of up to 120 characters and a password of up to 1024 characters")
        except (json.JSONDecodeError, ValueError) as error:
            self.send_json({"error": str(error) or "Invalid sign-in details"}, 400)
            return

        if not get_database_url():
            self.send_json({"error": "Admin sign-in requires DATABASE_URL."}, 503)
            return
        if not admin_accounts_exist():
            self.send_json({
                "error": "Admin setup is not complete. Create the first admin account at /admin-setup."
            }, 503)
            return
        admin = read_admin_user(login_id.strip())
        stored_hash = admin["password_hash"] if admin else hash_password(
            "invalid-password", b"\0" * 16
        )
        if not admin or not verify_password(password, stored_hash):
            self.send_json({"error": "Login ID or password is incorrect"}, 401)
            return
        token = create_session("admin")
        self.send_json(
            {"authenticated": True},
            headers={"Set-Cookie": self.set_session_cookie("admin", token)},
        )

    def handle_customer_login(self):
        try:
            credentials = parse_json_request(self)
            if not isinstance(credentials, dict) or set(credentials) != {"login_id", "password"}:
                raise ValueError("Provide a login ID and password")
            login_id = credentials["login_id"]
            password = credentials["password"]
            if (
                not isinstance(login_id, str) or not login_id.strip() or len(login_id) > 120
                or not isinstance(password, str) or not password or len(password) > 1024
            ):
                raise ValueError("Provide a login ID of up to 120 characters and a password of up to 1024 characters")
            login_id = login_id.strip()
        except (json.JSONDecodeError, ValueError) as error:
            self.send_json({"error": str(error) or "Invalid sign-in details"}, 400)
            return
        customer = next(
            (item for item in read_customers() if str(item.get("login_id", "")).casefold() == login_id.casefold()),
            None,
        )
        stored_hash = customer.get("password_hash", "") if customer else hash_password(
            "invalid-password", b"\0" * 16
        )
        valid_password = verify_password(password, stored_hash)
        if not customer or not customer.get("active", True) or not valid_password:
            self.send_json({"error": "Login ID or password is incorrect"}, 401)
            return
        token = create_session("customer", customer["id"])
        self.send_json(
            {"authenticated": True, "customer": {"id": customer["id"], "name": customer["name"]}},
            headers={"Set-Cookie": self.set_session_cookie("customer", token)},
        )

    def handle_logout(self, role):
        session = get_session(self, role)
        if session:
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
            except CookieError:
                cookie = SimpleCookie()
            cookie_name = "customer_session" if role == "customer" else "admin_session"
            if cookie.get(cookie_name):
                with _sessions_lock:
                    _sessions.pop(cookie[cookie_name].value, None)
        self.send_json(
            {"authenticated": False},
            headers={"Set-Cookie": self.set_session_cookie(role)},
        )

    def customer_updates(self, session):
        customer = next(
            (item for item in read_customers() if item.get("id") == session["customer_id"]),
            None,
        )
        if not customer or not customer.get("active", True):
            self.send_json({"error": "Customer account is unavailable"}, 401)
            return
        project_ids = set(customer.get("project_ids", []))
        projects = [
            {
                key: project.get(key)
                for key in ("id", "name", "location", "start_date", "expected_completion_date", "status", "progress")
            }
            for project in read_projects()
            if project.get("id") in project_ids
        ]
        updates = [
            {
                key: entry.get(key)
                for key in ("id", "project_id", "project_name", "date", "progress", "summary", "completed_tasks", "pending_tasks")
            }
            for entry in read_progress()
            if entry.get("project_id") in project_ids
        ]
        updates.sort(key=lambda entry: (entry.get("date", ""), entry.get("id", "")), reverse=True)
        self.send_json({
            "customer": {"id": customer["id"], "name": customer["name"], "login_id": customer["login_id"]},
            "projects": projects,
            "updates": updates,
        })

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if (
            path in {"/admin-setup", "/admin-setup.html"}
            and get_database_url()
            and admin_accounts_exist()
        ):
            self.send_response(302)
            self.send_header("Location", "/admin-login")
            self.end_headers()
            return
        if path == "/api/admin/session":
            self.send_json({"authenticated": self.has_admin_session()})
            return
        if path == "/api/admin/config-status":
            if not get_database_url():
                self.send_json({"error": "Admin account status requires DATABASE_URL."}, 503)
                return
            configured = admin_accounts_exist()
            self.send_json(
                {"configured": configured, "setup_available": not configured},
                headers={"Cache-Control": "no-store"},
            )
            return
        if path == "/api/customer/session":
            session = get_session(self, "customer")
            self.send_json({"authenticated": session is not None})
            return
        if path == "/api/customer/updates":
            session = self.require_customer_api()
            if session:
                self.customer_updates(session)
            return
        if path.startswith("/api/") and not self.require_admin_api():
            return
        if path.endswith(".html") and path not in {
            "/admin-login.html", "/admin-config-status.html", "/admin-setup.html",
            "/customer-portal.html",
        }:
            if not self.has_admin_session():
                self.send_response(302)
                self.send_header("Location", "/admin-login")
                self.end_headers()
                return
        if path in {
            "/", "/customers", "/projects", "/billing", "/materials", "/expenses",
            "/suppliers", "/employees", "/progress", "/payments", "/reports",
            "/estimates", "/invoices",
        } and not self.has_admin_session():
            self.send_response(302)
            self.send_header("Location", "/admin-login")
            self.end_headers()
            return
        if path == "/api/dashboard":
            self.send_json(build_dashboard_data())
            return
        if path == "/api/customers":
            self.send_json([public_customer(customer) for customer in read_customers()])
            return
        if path == "/api/phone-regions":
            regions = [
                phone_region_data(region)
                for region in phonenumbers.SUPPORTED_REGIONS
                if phonenumbers.country_code_for_region(region)
            ]
            self.send_json(regions)
            return
        if path == "/api/customer-projects":
            self.send_json([
                public_customer_project(record)
                for record in read_customer_project_records()
            ])
            return
        if path == "/api/projects":
            self.send_json(read_projects())
            return
        if path == "/api/estimates":
            self.send_json(read_estimates())
            return
        if path == "/api/invoices":
            self.send_json(read_invoices())
            return
        if path == "/api/materials":
            self.send_json(read_materials())
            return
        if path == "/api/expenses":
            self.send_json(read_expenses())
            return
        if path == "/api/suppliers":
            self.send_json(read_suppliers())
            return
        if path == "/api/employees":
            self.send_json(read_employees())
            return
        if path == "/api/progress":
            self.send_json(read_progress())
            return
        if path == "/api/payments":
            self.send_json(build_payment_ledger())
            return
        if path == "/api/reports":
            month = parse_qs(parsed.query).get("month", [date.today().strftime("%Y-%m")])[0]
            try:
                self.send_json(build_reports(month))
            except ValueError as error:
                self.send_json({"error": str(error)}, 400)
            return
        if path in {"/customers", "/customers.html"}:
            self.send_response(302)
            self.send_header("Location", "/projects")
            self.end_headers()
            return
        if path == "/":
            if not self.has_admin_session():
                self.send_response(302)
                self.send_header("Location", "/admin-login")
                self.end_headers()
                return
            self.path = "/index.html"
        elif path == "/admin-login":
            self.path = "/admin-login.html"
        elif path == "/admin-config-status":
            self.path = "/admin-config-status.html"
        elif path == "/admin-setup":
            self.path = "/admin-setup.html"
        elif path == "/customer-portal":
            self.path = "/customer-portal.html"
        elif path == "/customers":
            self.path = "/customers.html"
        elif path == "/projects":
            self.path = "/projects.html"
        elif path == "/billing":
            self.path = "/estimates.html"
        elif path == "/materials":
            self.path = "/materials.html"
        elif path == "/expenses":
            self.path = "/expenses.html"
        elif path == "/suppliers":
            self.path = "/suppliers.html"
        elif path == "/employees":
            self.path = "/employees.html"
        elif path == "/progress":
            self.path = "/progress.html"
        elif path == "/payments":
            self.path = "/payments.html"
        elif path == "/reports":
            self.path = "/reports.html"
        elif path in {"/estimates", "/invoices"}:
            self.send_response(302)
            self.send_header("Location", "/billing#invoices" if path == "/invoices" else "/billing#estimates")
            self.end_headers()
            return
        super().do_GET()

    def do_HEAD(self):
        path = urlparse(self.path).path
        if (
            path in {"/admin-setup", "/admin-setup.html"}
            and get_database_url()
            and admin_accounts_exist()
        ):
            self.send_response(302)
            self.send_header("Location", "/admin-login")
            self.end_headers()
            return
        if path not in {
            "/admin-login", "/admin-login.html",
            "/admin-config-status", "/admin-config-status.html",
            "/admin-setup", "/admin-setup.html",
            "/customer-portal", "/customer-portal.html",
        }:
            if (path == "/" or path.endswith(".html") or path in {
                "/customers", "/projects", "/billing", "/materials", "/expenses",
                "/suppliers", "/employees", "/progress", "/payments", "/reports",
                "/estimates", "/invoices",
            }) and not self.has_admin_session():
                self.send_response(302)
                self.send_header("Location", "/admin-login")
                self.end_headers()
                return
        if path in {"/customers", "/customers.html"}:
            self.send_response(302)
            self.send_header("Location", "/projects")
            self.end_headers()
            return
        if path == "/":
            self.path = "/index.html"
        elif path == "/admin-login":
            self.path = "/admin-login.html"
        elif path == "/admin-config-status":
            self.path = "/admin-config-status.html"
        elif path == "/admin-setup":
            self.path = "/admin-setup.html"
        elif path == "/customer-portal":
            self.path = "/customer-portal.html"
        elif path == "/customers":
            self.path = "/customers.html"
        elif path == "/projects":
            self.path = "/projects.html"
        elif path == "/billing":
            self.path = "/estimates.html"
        elif path == "/materials":
            self.path = "/materials.html"
        elif path == "/expenses":
            self.path = "/expenses.html"
        elif path == "/suppliers":
            self.path = "/suppliers.html"
        elif path == "/employees":
            self.path = "/employees.html"
        elif path == "/progress":
            self.path = "/progress.html"
        elif path == "/payments":
            self.path = "/payments.html"
        elif path == "/reports":
            self.path = "/reports.html"
        elif path in {"/estimates", "/invoices"}:
            self.send_response(302)
            self.send_header("Location", "/billing#invoices" if path == "/invoices" else "/billing#estimates")
            self.end_headers()
            return
        super().do_HEAD()

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/admin/setup":
            self.handle_admin_setup()
            return
        if path == "/api/admin/login":
            self.handle_admin_login()
            return
        if path == "/api/admin/logout":
            self.handle_logout("admin")
            return
        if path == "/api/customer/login":
            self.handle_customer_login()
            return
        if path == "/api/customer/logout":
            self.handle_logout("customer")
            return
        if not self.require_admin_api():
            return
        if path == "/api/customer-projects":
            try:
                payload = parse_json_request(self)
                if not isinstance(payload, dict) or set(payload) != {"customer", "project"}:
                    raise ValueError("Provide customer and project details")
                customer_data = payload["customer"]
                project = payload["project"]
                if not isinstance(customer_data, dict) or set(customer_data) - {"name", "phone", "password"}:
                    raise ValueError("Customer details include unsupported fields")
                customer_data["project_ids"] = []
                validate_customer(customer_data)
                validate_project(project)
                password = customer_data.pop("password", None) or secrets.token_urlsafe(12)
                customer_data.pop("project_ids", None)
                customer_data.update({
                    "id": next_customer_id(),
                    "login_id": "",
                    "password_hash": hash_password(password),
                    "active": True,
                    "created_at": date.today().isoformat(),
                })
                customer_data["login_id"] = customer_data["id"]
                project["id"] = next_project_id()
                records = read_customer_project_records()
                record = new_customer_project_record(
                    records,
                    project=project,
                    customer=customer_data,
                )
                records.append(record)
                write_customer_project_records(records)
                self.send_json({
                    "record": public_customer_project(record),
                    "initial_password": password,
                }, 201)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid customer project details"}, 400)
            return
        customer_reset_match = re.fullmatch(r"/api/customers/(CUS-\d+)/reset-password", path)
        if customer_reset_match:
            customer_id = customer_reset_match.group(1)
            customers = read_customers()
            customer = next((item for item in customers if item.get("id") == customer_id), None)
            if not customer:
                self.send_json({"error": "Customer not found"}, 404)
                return
            password = secrets.token_urlsafe(12)
            customer["password_hash"] = hash_password(password)
            write_customers(customers)
            remove_customer_sessions(customer_id)
            self.send_json({"login_id": customer["login_id"], "initial_password": password})
            return
        if path == "/api/customers":
            try:
                customer = parse_json_request(self)
                allowed_fields = {"name", "phone", "project_ids", "password"}
                if not isinstance(customer, dict) or set(customer) - allowed_fields:
                    raise ValueError("Customer details include unsupported fields")
                validate_customer(customer)
                password = customer.pop("password", None) or secrets.token_urlsafe(12)
                customer_id = next_customer_id()
                customer.update({
                    "id": customer_id,
                    "login_id": customer_id,
                    "password_hash": hash_password(password),
                    "active": True,
                    "created_at": date.today().isoformat(),
                })
                write_customers(read_customers() + [customer])
                self.send_json({
                    "customer": public_customer(customer),
                    "initial_password": password,
                }, 201)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid customer details"}, 400)
            return
        conversion_match = re.fullmatch(r"/api/estimates/(EST-\d+)/convert", path)
        if conversion_match:
            estimate_id = conversion_match.group(1)
            estimates = read_estimates()
            estimate = next((item for item in estimates if item.get("id") == estimate_id), None)
            if not estimate:
                self.send_json({"error": "Estimate not found"}, 404)
                return
            if estimate.get("status") != "Accepted":
                self.send_json({"error": "Only accepted estimates can be converted to invoices."}, 409)
                return
            if estimate.get("converted_invoice_id"):
                self.send_json({"error": f"This estimate was already converted to {estimate['converted_invoice_id']}."}, 409)
                return
            issue_date = date.today()
            invoice_payments, advance_amount, balance = allocate_project_advances(
                estimate["project_id"],
                estimate["total"],
                read_payments(),
                read_invoices(),
            )
            invoice = {
                "id": next_invoice_id(),
                "estimate_id": estimate["id"],
                "project_id": estimate["project_id"],
                "project_name": estimate["project_name"],
                "items": estimate["items"],
                "subtotal": estimate["subtotal"],
                "discount_percent": estimate["discount_percent"],
                "discount_amount": estimate["discount_amount"],
                "gst_percent": estimate["gst_percent"],
                "gst_amount": estimate["gst_amount"],
                "notes": estimate.get("notes", ""),
                "total": estimate["total"],
                "advance_amount": advance_amount,
                "paid_amount": advance_amount,
                "balance": balance,
                "status": "Paid" if balance == 0 else "Partially paid" if advance_amount else "Unpaid",
                "payments": invoice_payments,
                "issue_date": issue_date.isoformat(),
                "due_date": (issue_date + timedelta(days=30)).isoformat(),
            }
            write_invoices(read_invoices() + [invoice])
            estimate["converted_invoice_id"] = invoice["id"]
            write_estimates(estimates)
            self.send_json(invoice, 201)
            return
        if path == "/api/estimates":
            try:
                estimate = parse_json_request(self)
                validate_estimate(estimate)
                estimate["id"] = next_estimate_id()
                estimate["created_at"] = date.today().isoformat()
                write_estimates(read_estimates() + [estimate])
                self.send_json(estimate, 201)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid estimate data"}, 400)
            return
        if path == "/api/suppliers":
            try:
                supplier = parse_json_request(self)
                allowed_fields = {
                    "name", "contact_number", "email", "address", "gst_number",
                    "materials_supplied", "payment_terms_days",
                }
                if not isinstance(supplier, dict) or set(supplier) - allowed_fields:
                    raise ValueError("Supplier details include unsupported fields")
                validate_supplier(supplier)
                supplier.update({
                    "id": next_id(read_suppliers(), "SUP"),
                    "created_at": date.today().isoformat(),
                    "bills": [],
                })
                write_suppliers(read_suppliers() + [supplier])
                self.send_json(supplier, 201)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid supplier details"}, 400)
            return
        supplier_bill_match = re.fullmatch(r"/api/suppliers/(SUP-\d+)/bills", path)
        if supplier_bill_match:
            supplier_id = supplier_bill_match.group(1)
            try:
                bill = parse_json_request(self)
                allowed_fields = {"description", "invoice_number", "date", "due_date", "amount", "project_id"}
                if not isinstance(bill, dict) or set(bill) - allowed_fields:
                    raise ValueError("Supplier bill details include unsupported fields")
                suppliers = read_suppliers()
                supplier = next((item for item in suppliers if item.get("id") == supplier_id), None)
                if not supplier:
                    self.send_json({"error": "Supplier not found"}, 404)
                    return
                validate_supplier_bill(bill)
                bill["id"] = "{}-BILL-{:03d}".format(supplier_id, len(supplier.get("bills", [])) + 1)
                bill["created_at"] = date.today().isoformat()
                supplier.setdefault("bills", []).append(bill)
                write_suppliers(suppliers)
                self.send_json(bill, 201)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid supplier bill"}, 400)
            return
        if path == "/api/employees":
            try:
                employee = parse_json_request(self)
                allowed_fields = {"name", "phone", "role", "joined_on", "daily_wage", "status"}
                if not isinstance(employee, dict) or set(employee) - allowed_fields:
                    raise ValueError("Employee details include unsupported fields")
                validate_employee(employee)
                employee.update({
                    "id": next_id(read_employees(), "EMP"),
                    "created_at": date.today().isoformat(),
                    "attendance": [],
                    "salary_payments": [],
                })
                write_employees(read_employees() + [employee])
                self.send_json(employee, 201)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid employee details"}, 400)
            return
        attendance_match = re.fullmatch(r"/api/employees/(EMP-\d+)/attendance", path)
        if attendance_match:
            employee_id = attendance_match.group(1)
            try:
                entry = parse_json_request(self)
                allowed_fields = {"date", "status", "project_id", "notes"}
                if not isinstance(entry, dict) or set(entry) - allowed_fields:
                    raise ValueError("Attendance details include unsupported fields")
                validate_attendance(entry)
                employees = read_employees()
                employee = next((item for item in employees if item.get("id") == employee_id), None)
                if not employee:
                    self.send_json({"error": "Employee not found"}, 404)
                    return
                if employee.get("status") != "Active":
                    raise ValueError("Attendance cannot be recorded for an inactive employee")
                if any(record.get("date") == entry["date"] for record in employee.get("attendance", [])):
                    self.send_json({"error": "Attendance has already been recorded for this employee and date"}, 409)
                    return
                entry["id"] = next_id(employee.get("attendance", []), "ATT")
                entry["daily_wage"] = employee["daily_wage"]
                employee.setdefault("attendance", []).append(entry)
                write_employees(employees)
                self.send_json(entry, 201)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid attendance details"}, 400)
            return
        if path == "/api/progress":
            try:
                entry = parse_json_request(self)
                allowed_fields = {"project_id", "date", "progress", "summary", "completed_tasks", "pending_tasks", "notes"}
                if not isinstance(entry, dict) or set(entry) - allowed_fields:
                    raise ValueError("Progress update includes unsupported fields")
                validate_progress_entry(entry)
                entry["id"] = next_id(read_progress(), "UPD")
                entry["created_at"] = date.today().isoformat()
                projects = read_projects()
                project_index = next((i for i, project in enumerate(projects) if project.get("id") == entry["project_id"]), None)
                if project_index is None:
                    self.send_json({"error": "Project not found"}, 404)
                    return
                projects[project_index]["progress"] = entry["progress"]
                write_projects(projects)
                write_progress(read_progress() + [entry])
                self.send_json(entry, 201)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid progress update"}, 400)
            return
        if path == "/api/payments":
            try:
                payment = parse_json_request(self)
                if not isinstance(payment, dict):
                    raise ValueError("Payment details must be an object")
                kind = payment.get("kind")
                if kind == "Invoice":
                    allowed_fields = {"kind", "invoice_id", "amount", "method", "date"}
                    if set(payment) != allowed_fields:
                        raise ValueError("Provide valid invoice payment details")
                    invoices = read_invoices()
                    invoice = next((item for item in invoices if item.get("id") == payment["invoice_id"]), None)
                    if not invoice:
                        self.send_json({"error": "Invoice not found"}, 404)
                        return
                    validate_invoice_payment(invoice, payment)
                    write_invoices(invoices)
                    self.send_json({"kind": kind, "reference": invoice["id"], "balance": invoice["balance"]}, 201)
                    return
                if kind == "Supplier":
                    allowed_fields = {"kind", "supplier_id", "bill_id", "amount", "method", "date"}
                    if set(payment) != allowed_fields:
                        raise ValueError("Provide valid supplier payment details")
                    suppliers = read_suppliers()
                    supplier = next((item for item in suppliers if item.get("id") == payment["supplier_id"]), None)
                    if not supplier:
                        self.send_json({"error": "Supplier not found"}, 404)
                        return
                    bill = next((item for item in supplier.get("bills", []) if item.get("id") == payment["bill_id"]), None)
                    if not bill:
                        self.send_json({"error": "Supplier bill not found"}, 404)
                        return
                    record, balance = apply_bill_payment(bill, payment)
                    write_suppliers(suppliers)
                    self.send_json({"kind": kind, "reference": bill.get("invoice_number") or bill["id"], "payment": record, "balance": balance}, 201)
                    return
                if kind == "Salary":
                    allowed_fields = {"kind", "employee_id", "month", "amount", "method", "date"}
                    if set(payment) != allowed_fields:
                        raise ValueError("Provide valid salary payment details")
                    employees = read_employees()
                    employee = next((item for item in employees if item.get("id") == payment["employee_id"]), None)
                    if not employee:
                        self.send_json({"error": "Employee not found"}, 404)
                        return
                    record, balance = apply_salary_payment(employee, payment)
                    write_employees(employees)
                    self.send_json({"kind": kind, "reference": payment["month"], "payment": record, "balance": balance}, 201)
                    return
                if kind == "Advance":
                    allowed_fields = {
                        "kind", "party_name", "project_id", "amount",
                        "method", "date", "reference", "notes",
                    }
                    if set(payment) != allowed_fields:
                        raise ValueError("Provide complete advance payment details")
                    payment.update({"direction": "Incoming", "category": "Advance"})
                    validate_other_payment(payment)
                    if not payment["project_id"]:
                        raise ValueError("Select the project for this advance payment")
                    payment["kind"] = "Advance"
                    payment["id"] = next_id(read_payments(), "PAY")
                    payment["created_at"] = date.today().isoformat()
                    write_payments(read_payments() + [payment])
                    self.send_json(payment, 201)
                    return
                if kind != "Other":
                    raise ValueError("Select a valid payment type")
                allowed_fields = {
                    "kind", "direction", "party_name", "category", "amount",
                    "date", "method", "project_id", "reference", "notes",
                }
                if set(payment) != allowed_fields:
                    raise ValueError("Provide complete payment details")
                validate_other_payment(payment)
                payment["id"] = next_id(read_payments(), "PAY")
                payment["created_at"] = date.today().isoformat()
                write_payments(read_payments() + [payment])
                self.send_json(payment, 201)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid payment details"}, 400)
            return
        material_movement_match = re.fullmatch(r"/api/materials/(MAT-\d+)/movements", path)
        if material_movement_match:
            material_id = material_movement_match.group(1)
            try:
                payload = parse_json_request(self)
                if not isinstance(payload, dict) or set(payload) != {"movement"}:
                    raise ValueError("Provide one stock movement")
                materials = read_materials()
                index = next((i for i, item in enumerate(materials) if item.get("id") == material_id), None)
                if index is None:
                    self.send_json({"error": "Material not found"}, 404)
                    return
                validate_stock_movement(materials[index], payload["movement"])
                write_materials(materials)
                self.send_json(materials[index])
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid stock movement"}, 400)
            return
        if path == "/api/materials":
            try:
                payload = parse_json_request(self)
                validate_material(payload)
                allowed_fields = {"name", "category", "unit", "purchase_price", "minimum_stock", "supplier_name"}
                if set(payload) - allowed_fields:
                    raise ValueError("Material details include unsupported fields")
                material = {
                    **payload,
                    "id": next_material_id(),
                    "quantity": 0,
                    "movements": [],
                }
                materials = read_materials()
                materials.append(material)
                write_materials(materials)
                self.send_json(material, 201)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid material details"}, 400)
            return
        if path == "/api/expenses":
            try:
                expense = parse_json_request(self)
                allowed_fields = {
                    "project_id", "date", "category", "description", "amount",
                    "vendor", "payment_method", "notes",
                }
                if not isinstance(expense, dict) or set(expense) - allowed_fields:
                    raise ValueError("Expense details include unsupported fields")
                validate_expense(expense)
                expense["id"] = next_expense_id()
                expense["created_at"] = date.today().isoformat()
                write_expenses(read_expenses() + [expense])
                self.send_json(expense, 201)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid expense details"}, 400)
            return
        if path == "/api/projects":
            try:
                project = parse_json_request(self)
                validate_project(project)
                project["id"] = next_project_id()
                projects = read_projects()
                projects.append(project)
                write_projects(projects)
                self.send_json(project, 201)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid project data"}, 400)
            return
        self.send_json({"error": "Not found"}, 404)

    def do_PUT(self):
        path = urlparse(self.path).path
        if not self.require_admin_api():
            return
        customer_project_match = re.fullmatch(r"/api/customer-projects/(CPR-\d+)", path)
        if customer_project_match:
            record_id = customer_project_match.group(1)
            try:
                updates = parse_json_request(self)
                if (
                    not isinstance(updates, dict)
                    or set(updates) != {"customer", "project"}
                    or not isinstance(updates["customer"], dict)
                ):
                    raise ValueError("Provide customer and project details")
                customer_updates = updates["customer"]
                if set(customer_updates) - {"name", "phone", "password"}:
                    raise ValueError("Customer details include unsupported fields")
                records = read_customer_project_records()
                record = next((item for item in records if item["id"] == record_id), None)
                if not record:
                    self.send_json({"error": "Customer project not found"}, 404)
                    return

                project = updates["project"]
                validate_project(project)
                old_project = record.get("project")
                old_project_id = old_project.get("id") if isinstance(old_project, dict) else None
                project_id = old_project_id or next_project_id()
                project["id"] = project_id
                if old_project_id:
                    for item in records:
                        existing_project = item.get("project")
                        if isinstance(existing_project, dict) and existing_project.get("id") == old_project_id:
                            item["project"] = project
                record["project"] = project

                old_customer = record.get("customer")
                customer_name = str(customer_updates.get("name", "")).strip()
                if old_customer:
                    if "password" in customer_updates:
                        raise ValueError("Use the reset-password action to change an existing customer password")
                    account_updates = {
                        "name": customer_updates.get("name", old_customer.get("name", "")),
                        "phone": customer_updates.get("phone", old_customer.get("phone", "")),
                        "project_ids": [],
                    }
                    validate_customer(account_updates)
                    updated_customer = {
                        **old_customer,
                        "name": account_updates["name"],
                        "phone": account_updates["phone"],
                    }
                    for item in records:
                        existing_customer = item.get("customer")
                        if existing_customer and existing_customer.get("id") == old_customer["id"]:
                            item["customer"] = updated_customer
                elif customer_name:
                    account_updates = {
                        "name": customer_name,
                        "phone": customer_updates.get("phone", ""),
                        "project_ids": [],
                    }
                    if "password" in customer_updates:
                        account_updates["password"] = customer_updates["password"]
                    validate_customer(account_updates)
                    password = account_updates.pop("password", None) or secrets.token_urlsafe(12)
                    account_updates.pop("project_ids", None)
                    account_updates.update({
                        "id": next_customer_id(),
                        "login_id": "",
                        "password_hash": hash_password(password),
                        "active": True,
                        "created_at": date.today().isoformat(),
                    })
                    account_updates["login_id"] = account_updates["id"]
                    record["customer"] = account_updates
                elif customer_updates.get("password"):
                    raise ValueError("Enter a customer name to create an account")

                write_customer_project_records(records)
                result = {"record": public_customer_project(record)}
                if not old_customer and record.get("customer"):
                    result["initial_password"] = password
                self.send_json(result)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid customer project details"}, 400)
            return
        customer_match = re.fullmatch(r"/api/customers/(CUS-\d+)", path)
        if customer_match:
            customer_id = customer_match.group(1)
            try:
                updates = parse_json_request(self)
                allowed_fields = {"name", "phone", "project_ids", "active"}
                if not isinstance(updates, dict) or not updates or set(updates) - allowed_fields:
                    raise ValueError("Provide valid customer details")
                customers = read_customers()
                index = next((i for i, item in enumerate(customers) if item.get("id") == customer_id), None)
                if index is None:
                    self.send_json({"error": "Customer not found"}, 404)
                    return
                updated = {**customers[index], **updates, "id": customer_id}
                if "active" in updates and not isinstance(updates["active"], bool):
                    raise ValueError("Customer account status must be enabled or disabled")
                validate_customer(updated)
                customers[index] = updated
                write_customers(customers)
                if not updated.get("active", True):
                    remove_customer_sessions(customer_id)
                self.send_json(public_customer(updated))
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid customer details"}, 400)
            return
        invoice_match = re.fullmatch(r"/api/invoices/(INV-\d+)", path)
        if invoice_match:
            invoice_id = invoice_match.group(1)
            try:
                updates = parse_json_request(self)
                if not isinstance(updates, dict) or set(updates) != {"payment"}:
                    raise ValueError("Provide one payment record")
                invoices = read_invoices()
                index = next((i for i, item in enumerate(invoices) if item["id"] == invoice_id), None)
                if index is None:
                    self.send_json({"error": "Invoice not found"}, 404)
                    return
                validate_invoice_payment(invoices[index], updates["payment"])
                write_invoices(invoices)
                self.send_json(invoices[index])
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid payment details"}, 400)
            return
        estimate_match = re.fullmatch(r"/api/estimates/(EST-\d+)", path)
        if estimate_match:
            estimate_id = estimate_match.group(1)
            try:
                updates = parse_json_request(self)
                if not isinstance(updates, dict):
                    raise ValueError("Estimate details must be an object")
                estimates = read_estimates()
                index = next((i for i, item in enumerate(estimates) if item["id"] == estimate_id), None)
                if index is None:
                    self.send_json({"error": "Estimate not found"}, 404)
                    return
                if estimates[index].get("converted_invoice_id"):
                    self.send_json({"error": "This estimate has been converted to an invoice and cannot be changed."}, 409)
                    return
                updated = {**estimates[index], **updates, "id": estimate_id}
                validate_estimate(updated)
                estimates[index] = updated
                write_estimates(estimates)
                self.send_json(updated)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid estimate data"}, 400)
            return
        material_match = re.fullmatch(r"/api/materials/(MAT-\d+)", path)
        if material_match:
            material_id = material_match.group(1)
            try:
                updates = parse_json_request(self)
                allowed_fields = {"name", "category", "unit", "purchase_price", "minimum_stock", "supplier_name"}
                if not isinstance(updates, dict) or not updates or set(updates) - allowed_fields:
                    raise ValueError("Provide valid material details")
                materials = read_materials()
                index = next((i for i, item in enumerate(materials) if item.get("id") == material_id), None)
                if index is None:
                    self.send_json({"error": "Material not found"}, 404)
                    return
                updated = {**materials[index], **updates, "id": material_id}
                validate_material(updated)
                materials[index] = updated
                write_materials(materials)
                self.send_json(updated)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid material details"}, 400)
            return
        supplier_match = re.fullmatch(r"/api/suppliers/(SUP-\d+)", path)
        if supplier_match:
            supplier_id = supplier_match.group(1)
            try:
                updates = parse_json_request(self)
                allowed_fields = {
                    "name", "contact_number", "email", "address", "gst_number",
                    "materials_supplied", "payment_terms_days",
                }
                if not isinstance(updates, dict) or not updates or set(updates) - allowed_fields:
                    raise ValueError("Provide valid supplier details")
                suppliers = read_suppliers()
                index = next((i for i, item in enumerate(suppliers) if item.get("id") == supplier_id), None)
                if index is None:
                    self.send_json({"error": "Supplier not found"}, 404)
                    return
                updated = {**suppliers[index], **updates, "id": supplier_id}
                validate_supplier(updated)
                suppliers[index] = updated
                write_suppliers(suppliers)
                self.send_json(updated)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid supplier details"}, 400)
            return
        attendance_match = re.fullmatch(r"/api/employees/(EMP-\d+)/attendance/(ATT-\d+)", path)
        if attendance_match:
            employee_id, attendance_id = attendance_match.groups()
            try:
                updates = parse_json_request(self)
                allowed_fields = {"date", "status", "project_id", "notes"}
                if not isinstance(updates, dict) or not updates or set(updates) - allowed_fields:
                    raise ValueError("Provide valid attendance details")
                employees = read_employees()
                employee_index = next((i for i, item in enumerate(employees) if item.get("id") == employee_id), None)
                if employee_index is None:
                    self.send_json({"error": "Employee not found"}, 404)
                    return
                employee = employees[employee_index]
                attendance = employee.get("attendance", [])
                attendance_index = next((i for i, item in enumerate(attendance) if item.get("id") == attendance_id), None)
                if attendance_index is None:
                    self.send_json({"error": "Attendance record not found"}, 404)
                    return
                updated = {**attendance[attendance_index], **updates, "id": attendance_id}
                validate_attendance(updated)
                updated.setdefault("daily_wage", employee["daily_wage"])
                if any(
                    item.get("id") != attendance_id and item.get("date") == updated["date"]
                    for item in attendance
                ):
                    raise ValueError("Attendance already exists for this employee and date")
                if any(payment.get("month") == updated["date"][:7] for payment in employee.get("salary_payments", [])):
                    raise ValueError("Attendance cannot be changed after salary has been paid for that month")
                attendance[attendance_index] = updated
                write_employees(employees)
                self.send_json(updated)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid attendance details"}, 400)
            return
        employee_match = re.fullmatch(r"/api/employees/(EMP-\d+)", path)
        if employee_match:
            employee_id = employee_match.group(1)
            try:
                updates = parse_json_request(self)
                allowed_fields = {"name", "phone", "role", "joined_on", "daily_wage", "status"}
                if not isinstance(updates, dict) or not updates or set(updates) - allowed_fields:
                    raise ValueError("Provide valid employee details")
                employees = read_employees()
                index = next((i for i, item in enumerate(employees) if item.get("id") == employee_id), None)
                if index is None:
                    self.send_json({"error": "Employee not found"}, 404)
                    return
                updated = {**employees[index], **updates, "id": employee_id}
                validate_employee(updated)
                employees[index] = updated
                write_employees(employees)
                self.send_json(updated)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid employee details"}, 400)
            return
        expense_match = re.fullmatch(r"/api/expenses/(EXP-\d+)", path)
        if expense_match:
            expense_id = expense_match.group(1)
            try:
                updates = parse_json_request(self)
                allowed_fields = {
                    "project_id", "date", "category", "description", "amount",
                    "vendor", "payment_method", "notes",
                }
                if not isinstance(updates, dict) or not updates or set(updates) - allowed_fields:
                    raise ValueError("Provide valid expense details")
                expenses = read_expenses()
                index = next((i for i, item in enumerate(expenses) if item.get("id") == expense_id), None)
                if index is None:
                    self.send_json({"error": "Expense not found"}, 404)
                    return
                updated = {**expenses[index], **updates, "id": expense_id}
                validate_expense(updated)
                updated["updated_at"] = date.today().isoformat()
                expenses[index] = updated
                write_expenses(expenses)
                self.send_json(updated)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid expense details"}, 400)
            return
        if re.fullmatch(r"/api/projects/PRJ-\d+", path):
            project_id = path.rsplit("/", 1)[-1]
            try:
                updates = parse_json_request(self)
                if not isinstance(updates, dict):
                    raise ValueError("Project details must be an object")
                projects = read_projects()
                index = next((i for i, item in enumerate(projects) if item["id"] == project_id), None)
                if index is None:
                    self.send_json({"error": "Project not found"}, 404)
                    return
                updated = {**projects[index], **updates, "id": project_id}
                validate_project(updated)
                projects[index] = updated
                write_projects(projects)
                self.send_json(updated)
            except (json.JSONDecodeError, ValueError) as error:
                self.send_json({"error": str(error) or "Invalid project data"}, 400)
            return
        self.send_json({"error": "Not found"}, 404)

    def do_DELETE(self):
        path = urlparse(self.path).path
        if not self.require_admin_api():
            return
        customer_project_match = re.fullmatch(r"/api/customer-projects/(CPR-\d+)", path)
        if customer_project_match:
            record_id = customer_project_match.group(1)
            records = read_customer_project_records()
            record = next((item for item in records if item["id"] == record_id), None)
            if not record:
                self.send_json({"error": "Customer project not found"}, 404)
                return
            project = record.get("project")
            customer = record.get("customer")
            project_id = project.get("id") if isinstance(project, dict) else None
            if project_id and project_has_linked_activity(project_id):
                self.send_json({
                    "error": "This project has expenses, invoices, or other linked financial or work history and cannot be deleted."
                }, 409)
                return

            other_customer_records = (
                customer and any(
                    item["id"] != record_id
                    and isinstance(item.get("customer"), dict)
                    and item["customer"].get("id") == customer.get("id")
                    for item in records
                )
            )
            if customer and project_id and not other_customer_records:
                record["project"] = None
            else:
                records.remove(record)
            write_customer_project_records(records)
            if customer and not other_customer_records and not project_id:
                remove_customer_sessions(customer["id"])
            self.send_json({"deleted": record_id})
            return
        estimate_match = re.fullmatch(r"/api/estimates/(EST-\d+)", path)
        if estimate_match:
            estimate_id = estimate_match.group(1)
            estimates = read_estimates()
            if any(item.get("id") == estimate_id and item.get("converted_invoice_id") for item in estimates):
                self.send_json({"error": "This estimate has been converted to an invoice and cannot be deleted."}, 409)
                return
            remaining = [estimate for estimate in estimates if estimate["id"] != estimate_id]
            if len(remaining) == len(estimates):
                self.send_json({"error": "Estimate not found"}, 404)
                return
            write_estimates(remaining)
            self.send_json({"deleted": estimate_id})
            return
        material_match = re.fullmatch(r"/api/materials/(MAT-\d+)", path)
        if material_match:
            material_id = material_match.group(1)
            materials = read_materials()
            material = next((item for item in materials if item.get("id") == material_id), None)
            if not material:
                self.send_json({"error": "Material not found"}, 404)
                return
            if float(material.get("quantity", 0)) != 0 or material.get("movements"):
                self.send_json({"error": "Materials with stock or movement history cannot be deleted."}, 409)
                return
            write_materials([item for item in materials if item.get("id") != material_id])
            self.send_json({"deleted": material_id})
            return
        attendance_match = re.fullmatch(r"/api/employees/(EMP-\d+)/attendance/(ATT-\d+)", path)
        if attendance_match:
            employee_id, attendance_id = attendance_match.groups()
            employees = read_employees()
            employee = next((item for item in employees if item.get("id") == employee_id), None)
            if not employee:
                self.send_json({"error": "Employee not found"}, 404)
                return
            attendance = employee.get("attendance", [])
            record = next((item for item in attendance if item.get("id") == attendance_id), None)
            if not record:
                self.send_json({"error": "Attendance record not found"}, 404)
                return
            if any(payment.get("month") == record.get("date", "")[:7] for payment in employee.get("salary_payments", [])):
                self.send_json({"error": "Attendance cannot be removed after salary has been paid for that month"}, 409)
                return
            employee["attendance"] = [item for item in attendance if item.get("id") != attendance_id]
            write_employees(employees)
            self.send_json({"deleted": attendance_id})
            return
        supplier_match = re.fullmatch(r"/api/suppliers/(SUP-\d+)", path)
        if supplier_match:
            supplier_id = supplier_match.group(1)
            suppliers = read_suppliers()
            supplier = next((item for item in suppliers if item.get("id") == supplier_id), None)
            if not supplier:
                self.send_json({"error": "Supplier not found"}, 404)
                return
            supplier_name = supplier.get("name", "").casefold()
            has_stock_history = any(
                material.get("supplier_name", "").casefold() == supplier_name
                or any(movement.get("supplier_name", "").casefold() == supplier_name for movement in material.get("movements", []))
                for material in read_materials()
            )
            if supplier.get("bills") or has_stock_history:
                self.send_json({"error": "Suppliers with bills or purchase history cannot be deleted."}, 409)
                return
            write_suppliers([item for item in suppliers if item.get("id") != supplier_id])
            self.send_json({"deleted": supplier_id})
            return
        employee_match = re.fullmatch(r"/api/employees/(EMP-\d+)", path)
        if employee_match:
            employee_id = employee_match.group(1)
            employees = read_employees()
            employee = next((item for item in employees if item.get("id") == employee_id), None)
            if not employee:
                self.send_json({"error": "Employee not found"}, 404)
                return
            if employee.get("attendance") or employee.get("salary_payments"):
                self.send_json({"error": "Employees with attendance or salary history cannot be deleted. Mark the employee inactive instead."}, 409)
                return
            write_employees([item for item in employees if item.get("id") != employee_id])
            self.send_json({"deleted": employee_id})
            return
        expense_match = re.fullmatch(r"/api/expenses/(EXP-\d+)", path)
        if expense_match:
            expense_id = expense_match.group(1)
            expenses = read_expenses()
            remaining = [expense for expense in expenses if expense.get("id") != expense_id]
            if len(remaining) == len(expenses):
                self.send_json({"error": "Expense not found"}, 404)
                return
            write_expenses(remaining)
            self.send_json({"deleted": expense_id})
            return
        project_match = re.fullmatch(r"/api/projects/(PRJ-\d+)", path)
        if project_match:
            project_id = project_match.group(1)
            if project_has_linked_activity(project_id):
                self.send_json({"error": "This project has expenses, invoices, or other linked financial or work history and cannot be deleted."}, 409)
                return
            if any(project_id in customer.get("project_ids", []) for customer in read_customers()):
                self.send_json({"error": "This project is assigned to a customer account. Remove that assignment before deleting the project."}, 409)
                return
            projects = read_projects()
            remaining = [project for project in projects if project["id"] != project_id]
            if len(remaining) == len(projects):
                self.send_json({"error": "Project not found"}, 404)
                return
            write_projects(remaining)
            self.send_json({"deleted": project_id})
            return
        self.send_json({"error": "Not found"}, 404)


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    address = (host, port)
    warm_database_pool()
    print(f"Super Construction is running at http://{host}:{port}")
    ThreadingHTTPServer(address, ConstructionHandler).serve_forever()

