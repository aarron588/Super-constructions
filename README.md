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
