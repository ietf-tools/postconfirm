import socket

from src.db import check_schema, close_db_pools
from src.db import db as db_module


class FakePool:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class TestCloseDbPools:
    def test_closes_and_forgets_every_pool(self):
        pools = {"db": FakePool(), "lists": FakePool()}
        db_module.pool_cache.update(pools)

        close_db_pools()

        assert all(pool.closed for pool in pools.values())
        assert db_module.pool_cache == {}


class TestCheckSchema:
    def test_unreachable_database_does_not_stop_startup(self, caplog):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]

        check_schema({"host": "127.0.0.1", "port": port})

        assert "could not check the database schema" in caplog.text
