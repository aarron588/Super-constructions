# Super-constructions

## Neon PostgreSQL

The app uses local JSON files by default. To use Neon, install the dependencies
and set `DATABASE_URL` in the local `.env` file to the connection string from
your Neon project. The `.env` file is excluded from Git; `.env.example` is a
safe template. Use the SSL-enabled connection string provided by Neon.

```powershell
python -m pip install -r requirements.txt
# Edit .env and add your Neon connection string.
python app.py
```

## Admin and customer access

Admin accounts are stored in Neon in the `admin_users` table with salted,
PBKDF2-SHA256 password hashes. With `DATABASE_URL` configured, open
`/admin-setup` to create the first admin account, then sign in at `/admin-login`.
The one-time setup is closed after the first account is created; until then,
the first visitor to complete setup can claim the account. Check setup status
at `/admin-config-status`. Use a long, unique admin password.
Set `COOKIE_SECURE=true` when serving the app over HTTPS behind a reverse proxy.

Admins can open **Customers & projects** in the workspace to manage a customer
and their construction project as one record. Each customer account receives a
generated customer ID used as its login ID. Admins can choose a password during
creation or leave it blank for a generated password; the login ID and password
are shown once after creation. Share these details directly with the customer.
Resetting a password generates a new password and signs out that customer's
active sessions. Customers sign in at `/customer-portal` and
can only see the projects and work updates assigned to their account.

On first access, existing customer accounts and projects are copied into the
combined customer-project collection without changing their IDs, password
hashes, or assignments. A customer assigned to multiple projects remains
assigned to each project; legacy project-only and customer-only records are
preserved.

Admins can record a customer advance from **Payments** by selecting **Advance**
and assigning it to a project. When an accepted estimate for that project is
converted to an invoice, available advances are applied automatically; any
unused amount remains available for a later invoice. The invoice shows the
advance, other payments, and remaining amount due, and includes the company
logo when printed or saved as a PDF.

Sessions are held in memory and expire after 12 hours; customers and admins
will need to sign in again after the app restarts.

When `DATABASE_URL` is set, the app creates an `app_data` table in Neon and
stores each existing JSON collection as a JSONB value. On first access, a
collection is copied from its matching file in `data/` only if that collection
does not already exist in Neon. Further reads and writes use Neon; remove
`DATABASE_URL` from `.env` to continue using local JSON files.

## Render

The repository includes a Render blueprint. Create a Render service from the
repository and set `DATABASE_URL` to your Neon PostgreSQL connection string
when prompted. Render runs `python app.py`; the server binds to `0.0.0.0` and
uses the `PORT` provided by Render.
