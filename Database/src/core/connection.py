"""Connection to the Supabase Postgres database, and the pipeline's settings.

Settings come from the environment (GitHub Actions secrets) or, for runs on your
machine, from AlgoTrading/.env (git-ignored; see .env.example):

    SUPABASE_PROJECT_ID    project ref, the <ref> in https://<ref>.supabase.co
    SUPABASE_DB_PASSWORD   database password (Project Settings -> Database)
    SUPABASE_POOLER_HOST   optional, the IPv4 session pooler (default below)
    SUPABASE_DB_URL        optional, a full postgresql:// URL instead of the three above,
                           e.g. postgresql://postgres:postgres@127.0.0.1:54322/postgres (local stack)
    DEMO_CLIENT_EMAIL      the Demo account's email: it owns the AlgoTrading trades

This connects as the database owner, which bypasses Row Level Security: the
password stays in secrets or .env, never in the website.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import psycopg2
import psycopg2.extensions

ENV_FILE = Path(__file__).resolve().parents[3] / ".env"   # AlgoTrading/.env
DEFAULT_POOLER_HOST = "aws-1-eu-west-2.pooler.supabase.com"   # same as the site's supabase.yml

# numeric columns come back as float rather than Decimal, which pandas and numpy expect
_NUMERIC_AS_FLOAT = psycopg2.extensions.new_type(
    psycopg2.extensions.DECIMAL.values, "NUMERIC_AS_FLOAT",
    lambda value, cur: float(value) if value is not None else None,
)


def setting(name: str, default: str | None = None) -> str | None:
    """A setting from the environment, else from AlgoTrading/.env, else `default`."""
    value = os.environ.get(name)
    if not value and ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            key, sep, raw = line.strip().partition("=")
            if sep and key.strip() == name:
                value = raw.strip().strip("'\"")
    return value or default


def demo_client() -> str:
    email = setting("DEMO_CLIENT_EMAIL")
    if not email:
        raise RuntimeError(f"DEMO_CLIENT_EMAIL is not set: add it to {ENV_FILE} (see .env.example), "
                           "the environment, or pass --client.")
    return email


def connection_params() -> dict:
    url = setting("SUPABASE_DB_URL")
    if url:
        return {"dsn": url}
    project, password = setting("SUPABASE_PROJECT_ID"), setting("SUPABASE_DB_PASSWORD")
    if not (project and password):
        raise RuntimeError("Set SUPABASE_PROJECT_ID and SUPABASE_DB_PASSWORD (GitHub secrets, the environment "
                           f"or {ENV_FILE}; see .env.example), or SUPABASE_DB_URL.")
    return {"host": setting("SUPABASE_POOLER_HOST", DEFAULT_POOLER_HOST), "port": 5432, "dbname": "postgres",
            "user": f"postgres.{project}", "password": password, "sslmode": "require"}


@contextmanager
def connect() -> Iterator[psycopg2.extensions.connection]:
    """Open a connection; commit when the block succeeds, roll back if it raises."""
    conn = psycopg2.connect(**connection_params(), connect_timeout=15, application_name="AlgoTrading")
    psycopg2.extensions.register_type(_NUMERIC_AS_FLOAT, conn)
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
