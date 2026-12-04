from tornado.gen import convert_yielded
from tornado.testing import AsyncTestCase, gen_test

from xspawner import store


class StoreContextTests(AsyncTestCase):
    @gen_test
    async def test_database_is_available_to_a_separate_task(self):
        # Worker 在单独的任务中打开数据库，请求任务随后读写。
        await convert_yielded(store.open_database("sqlite://:memory:"))
        try:
            self.assertTrue(await store.StateModel.addValue("test_key", {"ready": True}))
            self.assertEqual(await store.StateModel.getValue("test_key"), {"ready": True})
        finally:
            await store.close_database()
