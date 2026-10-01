import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, text


load_dotenv()

database_url = os.getenv("DATABASE_URL")

if not database_url:
    raise RuntimeError("Brak zmiennej DATABASE_URL w pliku .env")

engine = create_engine(database_url)

with engine.connect() as connection:
    database_name = connection.execute(
        text("SELECT current_database()")
    ).scalar_one()

    postgres_version = connection.execute(
        text("SELECT version()")
    ).scalar_one()

print("Połączenie z PostgreSQL działa ✅")
print(f"Baza danych: {database_name}")
print(f"Wersja: {postgres_version}")