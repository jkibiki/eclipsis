# eclipsis

## Run the API

Install the application dependencies, configure `DATABASE_URL`, and start
Uvicorn:

```bash
python -m pip install -r requirements.txt
python -m uvicorn main:app --reload
```

Interactive API documentation is available at
`http://127.0.0.1:8000/docs`. Portfolio holdings can be managed through
`GET/POST /portfolio` and `GET/PUT/DELETE /portfolio/{symbol}`.

## Run the tests

Tests use an isolated in-memory SQLite database and do not require PostgreSQL:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest
```
