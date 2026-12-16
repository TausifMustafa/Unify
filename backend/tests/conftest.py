import os

from sqlalchemy.engine import make_url

# app.main creates tables during import. Guard every test module before collection.
database_url = os.environ.get("DATABASE_URL")
if not database_url:
    raise RuntimeError("DATABASE_URL is required for API tests")

url = make_url(database_url)
if url.database != "unify_auth_pytest" or url.host != "unify-auth-test-db":
    raise RuntimeError("API tests require the isolated pytest database")
