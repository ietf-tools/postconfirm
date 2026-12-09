import logging
from typing import Optional

import psycopg
from psycopg_pool import ConnectionPool


logger = logging.getLogger(__name__)


pool_cache: dict[str, ConnectionPool] = {}


def get_db_pool(config_fragment: dict, cache_key: Optional[str] = None) -> ConnectionPool:
    global pool_cache

    if not cache_key or cache_key not in pool_cache:
        try:
            pool = ConnectionPool(kwargs={
                    "dbname": config_fragment.get("name", "postconfirm"),
                    "user": config_fragment.get("user", "postconfirm"),
                    "password": config_fragment.get("password", None),
                    "host": config_fragment.get("host", "localhost"),
                    "port": config_fragment.get("port", 5432)
            })
        except psycopg.OperationalError as e:
            print(f"The error '{e}' occurred")
            raise e

        pool.open(wait=True)

        if cache_key:
            pool_cache[cache_key] = pool

        return pool
    else:
        return pool_cache[cache_key]


REQUIRED_COLUMNS = {
    ("stash", "envelope_from"),
    ("stash", "header_from"),
    ("stash_static", "envelope_from"),
    ("stash_static", "header_from"),
}


def check_schema(config_fragment: dict) -> None:
    """
    Raises RuntimeError if the database is missing columns this version
    writes, ie sql/0004.sql has not been applied. Without them every stash
    fails and the mail is lost, so it is better not to start.

    A database that cannot be reached is only logged, as before.
    """
    try:
        with psycopg.connect(
            dbname=config_fragment.get("name", "postconfirm"),
            user=config_fragment.get("user", "postconfirm"),
            password=config_fragment.get("password", None),
            host=config_fragment.get("host", "localhost"),
            port=config_fragment.get("port", 5432),
            connect_timeout=5,
        ) as connection:
            rows = connection.execute(
                """
                SELECT table_name, column_name
                    FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND table_name IN ('stash', 'stash_static')
                """
            ).fetchall()
    except psycopg.OperationalError as e:
        logger.warning("Starting, but could not check the database schema: %(reason)s", {"reason": str(e)})
        return

    missing = REQUIRED_COLUMNS - set(rows)

    if missing:
        raise RuntimeError(
            "The database schema is out of date (missing "
            + ", ".join(sorted(f"{table}.{column}" for (table, column) in missing))
            + "): apply sql/0004.sql"
        )


def close_db_pools() -> None:
    """
    Close every cached pool. Left open, each pool worker thread delays
    interpreter exit by several seconds.
    """
    for pool in pool_cache.values():
        pool.close()

    pool_cache.clear()
