import socket
from unittest import mock

from tornado.httpclient import HTTPRequest
from tornado.locks import Event
from tornado.queues import Queue
from tornado.tcpclient import TCPClient
from tornado.tcpserver import TCPServer
from tornado.testing import AsyncHTTPTestCase, bind_unused_port, gen_test
from tornado.web import RequestHandler
from tornado.websocket import WebSocketHandler, websocket_connect

from xspawner.tests.test_validation import _make_config
from xspawner.xspawner import Manager, ProxyHandler, Worker


COOKIES = [
    "session=abc; Path=/; HttpOnly",
    "theme=dark; Expires=Wed, 09 Jun 2032 10:18:14 GMT",
]


class Upstream(RequestHandler):
    def get(self):
        for cookie in COOKIES:
            self.add_header("Set-Cookie", cookie)

    def echo(self):
        self.write(self.request.method.encode() + b":" + self.request.body)

    post = put = patch = echo


class EventStream(RequestHandler):
    async def get(self):
        self.set_header("Content-Type", "text/event-stream")
        self.write(b"data: first\n\n")
        await self.flush()
        await self.settings["continue_stream"].wait()
        self.write(b"data: second\n\n")

    def on_connection_close(self):
        self.settings["stream_closed"].set()
        self.settings["continue_stream"].set()


class Redirect(RequestHandler):
    def get(self):
        self.set_header("Location", "/upstream")
        self.set_status(302)


class EchoSocket(WebSocketHandler):
    def select_subprotocol(self, subprotocols):
        return "echo" if "echo" in subprotocols else None

    def open(self):
        self.write_message(self.request.uri)

    async def on_message(self, message):
        if message == "close":
            self.close(4001, "upstream closed")
        else:
            await self.write_message(message, binary=isinstance(message, bytes))

    def on_close(self):
        self.settings["socket_closed"].put_nowait((self.close_code, self.close_reason))


class ProxyTestWorker(Worker):
    pass


class ProxyTestManager(Manager):
    pass


class DerivedProxyTestManager(ProxyTestManager):
    pass


class ProxyTests(AsyncHTTPTestCase):
    manager_config = _make_config()

    def get_app(self):
        self.continue_stream = Event()
        self.stream_closed = Event()
        self.socket_closed = Queue()
        with mock.patch("xspawner.xspawner.Log"), \
                mock.patch("xspawner.xspawner.set_store_logger"), \
                mock.patch("xspawner.xspawner.tornado.httpserver.HTTPServer") as server:
            self.manager = DerivedProxyTestManager(config=self.manager_config)
        app = server.call_args.args[0]
        app.add_handlers(r".*", [
            (r"/upstream", Upstream),
            (r"/redirect", Redirect),
            (r"/events", EventStream),
            (r"/socket/.*", EchoSocket),
        ])
        app.settings.update(continue_stream=self.continue_stream, stream_closed=self.stream_closed,
                            socket_closed=self.socket_closed)
        return app

    def setUp(self):
        super().setUp()
        config = _make_config(id="child", parent=self.manager_config.id, port=self.get_http_port())
        self.child_config = config._asdict()
        self.manager.getValues = mock.AsyncMock(return_value={
            "57a809ad-e3ff-4ec2-95c8-c79c18156043": self.child_config,
        })

    def test_empty_request_bodies(self):
        for method in ("POST", "PUT", "PATCH"):
            with self.subTest(method=method):
                response = self.fetch("/proxy/child/upstream", method=method, body=b"")
                self.assertEqual(response.code, 200)
                self.assertEqual(response.body, method.encode() + b":")

    def test_multiple_set_cookie_headers(self):
        response = self.fetch("/proxy/child/upstream")
        self.assertEqual(response.code, 200)
        self.assertEqual(response.headers.get_list("Set-Cookie"), COOKIES)

    def test_proxy_always_uses_http_upstream(self):
        self.child_config.update(ssl=True, certfile="root.crt", keyfile="root.key")
        response = self.fetch("/proxy/child/upstream")
        self.assertEqual(response.code, 200)

    def test_child_home_redirect_preserves_query(self):
        response = self.fetch("/proxy/child?tag=a%26b", follow_redirects=False)
        self.assertEqual(response.code, 302)
        self.assertEqual(response.headers["Location"], "child/?tag=a%26b")

    def test_redirect_is_forwarded_without_following_it(self):
        response = self.fetch("/proxy/child/redirect", follow_redirects=False)
        self.assertEqual(response.code, 302)
        self.assertEqual(response.headers["Location"], "/upstream")

    def test_unreachable_upstream_returns_bad_gateway(self):
        with socket.socket() as upstream:
            upstream.bind(("127.0.0.1", 0))
            self.child_config["port"] = upstream.getsockname()[1]
            response = self.fetch("/proxy/child/upstream")
        self.assertEqual(response.code, 502)

    @gen_test
    async def test_sse_arrives_before_upstream_finishes(self):
        first_event = Event()
        received = bytearray()

        def on_chunk(chunk):
            received.extend(chunk)
            if b"data: first\n\n" in received:
                first_event.set()

        response = self.http_client.fetch(HTTPRequest(
            self.get_url("/proxy/child/events"), streaming_callback=on_chunk,
        ))
        try:
            await first_event.wait()
            self.assertFalse(response.done())
            self.assertEqual(received, b"data: first\n\n")
        finally:
            self.continue_stream.set()
        self.assertEqual((await response).headers["Content-Type"], "text/event-stream")
        self.assertEqual(received, b"data: first\n\ndata: second\n\n")

    @gen_test
    async def test_sse_disconnect_closes_upstream(self):
        client = TCPClient()
        stream = await client.connect("127.0.0.1", self.get_http_port())
        try:
            await stream.write(
                b"GET /proxy/child/events HTTP/1.1\r\nHost: localhost\r\n\r\n"
            )
            await stream.read_until(b"data: first\n\n")
        finally:
            stream.close()
            client.close()
        await self.stream_closed.wait()

    @gen_test
    async def test_close_delimited_sse_also_streams(self):
        continue_stream = Event()

        class CloseDelimitedUpstream(TCPServer):
            async def handle_stream(self, stream, address):
                try:
                    await stream.read_until(b"\r\n\r\n")
                    await stream.write(
                        b"HTTP/1.0 200 OK\r\nContent-Type: text/event-stream\r\n\r\n"
                        b"data: first\n\n"
                    )
                    await continue_stream.wait()
                finally:
                    stream.close()

        upstream = CloseDelimitedUpstream()
        sock, port = bind_unused_port()
        upstream.add_socket(sock)
        self.child_config["port"] = port
        received = Queue()
        response = self.http_client.fetch(HTTPRequest(
            self.get_url("/proxy/child/events"), streaming_callback=received.put_nowait,
        ))
        try:
            body = bytearray()
            while b"\n\n" not in body:
                body.extend(await received.get())
            self.assertEqual(body, b"data: first\n\n")
            self.assertFalse(response.done())
            continue_stream.set()
            self.assertEqual((await response).code, 200)
        finally:
            continue_stream.set()
            upstream.stop()

    async def connect_echo_socket(self):
        url = self.get_url("/proxy/child/socket/a%2Fb?key=x%26y")
        request = HTTPRequest(url.replace("http:", "ws:", 1), headers={
            "Origin": self.get_url("").rstrip("/"),
        })
        return await websocket_connect(request, subprotocols=["unsupported", "echo"])

    def test_websocket_origin_rejected_by_upstream(self):
        response = self.fetch("/proxy/child/socket/rejected", headers={
            "Upgrade": "websocket",
            "Connection": "Upgrade",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
            "Sec-WebSocket-Version": "13",
            "Origin": "https://other.example",
        })
        self.assertEqual(response.code, 403)

    @gen_test
    async def test_websocket_relays_messages_subprotocol_and_upstream_close(self):
        conn = await self.connect_echo_socket()
        try:
            self.assertEqual(conn.selected_subprotocol, "echo")
            self.assertEqual(await conn.read_message(), "/socket/a%2Fb?key=x%26y")
            for message in ("hello", b"\x00\xff"):
                await conn.write_message(message, binary=isinstance(message, bytes))
                self.assertEqual(await conn.read_message(), message)
            await conn.write_message("close")
            self.assertIsNone(await conn.read_message())
            self.assertEqual((conn.close_code, conn.close_reason), (4001, "upstream closed"))
        finally:
            conn.close()

    @gen_test
    async def test_websocket_downstream_close_reaches_upstream(self):
        conn = await self.connect_echo_socket()
        conn.close(4002, "client closed")
        self.assertEqual(await self.socket_closed.get(), (4002, "client closed"))


class WorkerProxyTests(AsyncHTTPTestCase):
    service_class = ProxyTestWorker
    config = _make_config()

    def get_app(self):
        with mock.patch("xspawner.xspawner.Log"), \
                mock.patch("xspawner.xspawner.set_store_logger"), \
                mock.patch("xspawner.xspawner.tornado.httpserver.HTTPServer") as server:
            service = self.service_class(config=self.config)
        app = server.call_args.args[0]
        app.settings["proxy_manager"] = service
        app.add_handlers(r".*", [
            (r"/custom-proxy/([^/]+)/(.*)", ProxyHandler),
        ])
        return app

    def test_serves_local_endpoints_without_registering_a_proxy(self):
        self.assertEqual(self.fetch("/ping").body, b"pong")
        self.assertEqual(self.fetch("/proxy/job/ping").code, 404)

    def test_direct_handler_registration_cannot_proxy(self):
        self.assertEqual(self.fetch("/custom-proxy/job/ping").code, 404)


class ChildManagerProxyTests(ProxyTests):
    manager_config = _make_config(id="manager", parent="admin")
