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
from xspawner.xspawner import Worker


class PortLookupWorker(Worker):
    pass


class StoreContextTests(AsyncTestCase):
    @gen_test
    async def test_database_is_available_to_a_separate_task(self):
        # Worker 在单独的任务中打开数据库，请求任务随后读写。
        await convert_yielded(store.open_database("sqlite://:memory:"))
        try:
            self.assertTrue(await store.Store.addValue("test_key", {"ready": True}))
            self.assertEqual(await store.Store.getValue("test_key"), {"ready": True})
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
                worker = PortLookupWorker(_make_config())
                branch = _make_config(id="branch-a", parent="admin", port=8101)._asdict()
                middle = _make_config(id="middle.b", parent="branch-a", port=8102)._asdict()
                leaf = _make_config(id="leaf", parent="middle.b", port=8103)._asdict()
                cycle = dict(branch, id="admin", parent="middle.b")
                self.assertTrue(await worker.addValue("branch", branch, "Children"))
                with closing(sqlite3.connect(db_path)) as other, other:
                    for table, values in (("t_branch-a", [middle]), ("t_middle.b", [leaf, cycle])):
                        other.execute(f'CREATE TABLE "{table}" (id TEXT, agg TEXT, value TEXT)')
                        other.executemany(f'INSERT INTO "{table}" VALUES (?, ?, ?)', [
                            (value["id"], "Children", json.dumps(value)) for value in values
                        ])

                self.assertEqual(await worker.getPort("branch-a"), 8101)
                self.assertIsNone(await worker.getPort("missing"))
                self.assertIsNone(await worker.getPort("admin"))
                with mock.patch.object(worker, "_find_child_port",
                                       wraps=worker._find_child_port) as find_port:
                    self.assertEqual(await worker.getPort("leaf"), 8103)
                    self.assertEqual(await worker.getPort("leaf"), 8103)
                    self.assertEqual(find_port.await_count, 1)
                    with closing(sqlite3.connect(db_path)) as other, other:
                        other.execute(
                            'UPDATE "t_middle.b" SET value = ? WHERE id = ?',
                            (json.dumps(dict(leaf, port=8104)), "leaf"),
                        )
                    self.assertEqual(await worker.getPort("leaf"), 8104)
                    self.assertEqual(find_port.await_count, 2)

                    await store.execute_sql(
                        'UPDATE "t_middle.b" SET value = ? WHERE id = ?',
                        [json.dumps(dict(leaf, port=8105)), "leaf"],
                    )
                    self.assertEqual(await worker.getPort("leaf"), 8105)
                    self.assertEqual(find_port.await_count, 3)

                self.assertTrue(await worker.delValue("branch"))
                self.assertIsNone(await worker.getPort("leaf"))
            finally:
                await store.close_database()
