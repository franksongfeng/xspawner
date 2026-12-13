import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from tornado.gen import convert_yielded
from tornado.testing import AsyncTestCase, gen_test

from xspawner import store
from xspawner.tests.test_validation import _make_config
from xspawner.xspawner import Manager


class PortLookupManager(Manager):
    pass


class StoreContextTests(AsyncTestCase):
    @gen_test
    async def test_database_url_options_are_not_part_of_backup_path(self):
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "cluster.db"
            conn = f"sqlite://{db_path.as_posix()}?journal_size_limit=8192"
            await store.open_database(conn)
            try:
                self.assertTrue(db_path.is_file())
                self.assertEqual(await store.select_value("PRAGMA journal_size_limit"), 8192)
                with mock.patch.object(store, "_backup_sqlite_database") as backup:
                    store.backup_database(conn)
                backup.assert_called_once_with(db_path.as_posix(), None)
            finally:
                await store.close_database()

    @gen_test
    async def test_non_sqlite_scheme_is_rejected_before_initializing_orm(self):
        with mock.patch.object(store.Tortoise, "init") as initialize:
            for scheme in ("postgres", "postgresql", "asyncpg", "psycopg"):
                with self.subTest(scheme=scheme), self.assertRaisesRegex(ValueError, "sqlite://"):
                    await store.open_database(f"{scheme}://localhost/db")
        initialize.assert_not_called()

    @gen_test
    async def test_database_is_available_to_a_separate_task(self):
        # Worker 在单独的任务中打开数据库，请求任务随后读写。
        await convert_yielded(store.open_database("sqlite://:memory:"))
        try:
            self.assertTrue(await store.Store.addValue("test_key", {"ready": True}))
            self.assertEqual(await store.Store.getValue("test_key"), {"ready": True})
            await store.execute_script(
                "CREATE TABLE script_test (value TEXT);"
                "INSERT INTO script_test VALUES ('a;b');"
            )
            self.assertEqual(await store.select_value("SELECT value FROM script_test"), "a;b")
        finally:
            await store.close_database()

    @gen_test
    async def test_port_lookup_traverses_descendants_and_refreshes_cache(self):
        with TemporaryDirectory() as directory, \
                mock.patch.object(store.Store._meta, "db_table", "t_admin"), \
                mock.patch("xspawner.xspawner.Log"), \
                mock.patch("xspawner.xspawner.set_store_logger"), \
                mock.patch("xspawner.xspawner.tornado.httpserver.HTTPServer"):
            db_path = Path(directory) / "cluster.db"
            await store.open_database(f"sqlite://{db_path.as_posix()}")
            try:
                manager = PortLookupManager(config=_make_config())
                branch = _make_config(id="branch-a", parent="admin", port=8101)._asdict()
                middle = _make_config(id="middle.b", parent="branch-a", port=8102)._asdict()
                leaf = _make_config(id="leaf", parent="middle.b", port=8103)._asdict()
                cycle = dict(branch, id="admin", parent="middle.b")
                self.assertTrue(await manager.addValue("branch", branch, "Children"))
                with closing(sqlite3.connect(db_path)) as other, other:
                    for table, values in (("t_branch-a", [middle]), ("t_middle.b", [leaf, cycle])):
                        other.execute(f'CREATE TABLE "{table}" (id TEXT, agg TEXT, value TEXT)')
                        other.executemany(f'INSERT INTO "{table}" VALUES (?, ?, ?)', [
                            (value["id"], "Children", json.dumps(value)) for value in values
                        ])

                self.assertEqual(await manager.getPort("branch-a"), 8101)
                self.assertIsNone(await manager.getPort("missing"))
                self.assertIsNone(await manager.getPort("admin"))
                with mock.patch.object(manager, "_find_child_port",
                                       wraps=manager._find_child_port) as find_port:
                    self.assertEqual(await manager.getPort("leaf"), 8103)
                    self.assertEqual(await manager.getPort("leaf"), 8103)
                    self.assertEqual(find_port.await_count, 1)
                    with closing(sqlite3.connect(db_path)) as other, other:
                        other.execute(
                            'UPDATE "t_middle.b" SET value = ? WHERE id = ?',
                            (json.dumps(dict(leaf, port=8104)), "leaf"),
                        )
                    self.assertEqual(await manager.getPort("leaf"), 8104)
                    self.assertEqual(find_port.await_count, 2)

                    await store.execute_sql(
                        'UPDATE "t_middle.b" SET value = ? WHERE id = ?',
                        [json.dumps(dict(leaf, port=8105)), "leaf"],
                    )
                    self.assertEqual(await manager.getPort("leaf"), 8105)
                    self.assertEqual(find_port.await_count, 3)

                self.assertTrue(await manager.delValue("branch"))
                self.assertIsNone(await manager.getPort("leaf"))
            finally:
                await store.close_database()
