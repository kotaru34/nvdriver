"""Loopback HTTP/SSE and Unix lease regression tests (no GPU required)."""
import asyncio
import importlib.util
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from contextlib import asynccontextmanager
from types import SimpleNamespace
from pathlib import Path
from aiohttp import ClientSession, ClientPayloadError, web
from aiohttp.test_utils import TestServer
from transport_upgrade import patch_proxy_transport

ROOT = Path(__file__).parent
spec = importlib.util.spec_from_file_location('proxy', ROOT / 'runtime/power_proxy.py')
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)


class PatchTests(unittest.TestCase):
    def test_canonical_is_idempotent(self):
        src = (ROOT / 'runtime/power_proxy.py').read_text()
        self.assertEqual(patch_proxy_transport(src), src)
        with self.assertRaises(ValueError):
            patch_proxy_transport('unknown source')


class ProxyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.sock = str(Path(self.temp.name) / 'lease.sock')
        self.ack = True
        self.leases = 0
        self.transports = []
        self.acquired = asyncio.Event()
        self.release = asyncio.Event()
        self.delay_ack = False

        async def helper(reader, writer):
            try:
                if await reader.readline() != b'ACQUIRE\n':
                    return
                self.acquired.set()
                if self.delay_ack:
                    await self.release.wait()
                if not self.ack:
                    return
                self.leases += 1
                try:
                    writer.write(b'OK\n')
                    await writer.drain()
                    await reader.read()
                finally:
                    self.leases -= 1
            except OSError:
                pass
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                except OSError:
                    pass

        try:
            self.helper = await asyncio.start_unix_server(helper, self.sock)
        except PermissionError:
            self.skipTest("Unix sockets not permitted by execution environment")
        self.addAsyncCleanup(self.helper.wait_closed)
        self.addCleanup(self.helper.close)
        # Async cleanup runs before synchronous cleanup; close first explicitly.
        async def stop_helper():
            self.release.set()
            self.helper.close()
        self.addAsyncCleanup(stop_helper)

        async def upstream(request):
            self.transports.append(request.transport)
            self.assertGreater(self.leases, 0)
            body = await request.read()
            return web.Response(body=body, content_type='text/event-stream')

        app = web.Application()
        app.router.add_post('/v1/chat/completions', upstream)
        self.upstream = TestServer(app)
        await self.upstream.start_server()
        self.addAsyncCleanup(self.upstream.close)
        self.proxy = TestServer(proxy.make_app(str(self.upstream.make_url('')).rstrip('/'), self.sock))
        # TestServer enables handler cancellation itself.
        await self.proxy.start_server()
        self.addAsyncCleanup(self.proxy.close)
        self.client = ClientSession()
        self.addAsyncCleanup(self.client.close)

    async def test_no_reuse_and_lease_released(self):
        for _ in range(2):
            async with self.client.post(self.proxy.make_url('/v1/chat/completions'), data=b'synthetic') as res:
                self.assertEqual(res.status, 200)
                self.assertEqual(res.headers['Connection'].lower(), 'close')
                self.assertEqual(await res.read(), b'synthetic')
        self.assertIsNot(self.transports[0], self.transports[1])
        for _ in range(100):
            if self.leases == 0:
                break
            await asyncio.sleep(.01)
        self.assertEqual(self.leases, 0)

    async def test_lease_failure_retryable_no_forward(self):
        self.ack = False
        async with self.client.post(self.proxy.make_url('/v1/chat/completions'), data=b'synthetic') as res:
            self.assertEqual(res.status, 503)
            self.assertEqual(res.headers['X-Tethys-Transport-Retryable'], '1')
            self.assertEqual(res.headers['Connection'].lower(), 'close')
        self.assertFalse(self.transports)

    async def test_connect_failure_retryable(self):
        await self.upstream.close()
        async with self.client.post(self.proxy.make_url('/v1/chat/completions'), data=b'synthetic') as res:
            self.assertEqual(res.status, 502)
            self.assertEqual(res.headers['X-Tethys-Transport-Retryable'], '1')

    async def test_cancel_during_lease_does_not_forward(self):
        self.delay_ack = True
        t = asyncio.create_task(self.client.post(self.proxy.make_url('/v1/chat/completions'), data=b'synthetic'))
        await asyncio.wait_for(self.acquired.wait(), 2)
        t.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await t
        await asyncio.sleep(.10)
        self.release.set()
        await asyncio.sleep(.10)
        self.assertEqual(self.leases, 0)
        self.assertFalse(self.transports)


class MockTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_is_not_swallowed(self):
        class Request(dict):
            pass
        request = Request()
        async def fail(request, request_id, started):
            request['tethys_stage'] = 'lease'
            raise asyncio.CancelledError
        with patch.object(proxy, 'forward_with_lease', fail):
            with self.assertRaises(asyncio.CancelledError):
                await proxy.forward(request)

    async def test_lease_503_is_marked_and_closed(self):
        async def fail(*args):
            raise web.HTTPServiceUnavailable(text='unavailable')
        with patch.object(proxy, 'forward_with_lease', fail):
            with self.assertRaises(web.HTTPServiceUnavailable) as ctx:
                await proxy.forward({})
        self.assertEqual(ctx.exception.headers['X-Tethys-Transport-Retryable'], '1')
        self.assertFalse(ctx.exception.keep_alive)

    async def test_other_http_error_not_retryable(self):
        async def fail(*args):
            raise web.HTTPNotImplemented()
        with patch.object(proxy, 'forward_with_lease', fail):
            with self.assertRaises(web.HTTPNotImplemented) as ctx:
                await proxy.forward({})
        self.assertNotIn('X-Tethys-Transport-Retryable', ctx.exception.headers)

    async def test_disconnect_before_headers_is_retryable(self):
        from aiohttp import ServerDisconnectedError
        class Request(dict):
            headers = proxy.CIMultiDict()
            method = 'POST'
            rel_url = proxy.URL('/v1/chat/completions')
            path = '/v1/chat/completions'
            can_read_body = False
        @asynccontextmanager
        async def fail(*args, **kwargs):
            raise ServerDisconnectedError()
            yield
        @asynccontextmanager
        async def fake_lease(*args):
            yield
        r = Request()
        r.app = {'upstream':'http://127.0.0.1:8081', 'socket':'test',
                 'client': SimpleNamespace(request=fail)}
        with patch.object(proxy, 'lease', fake_lease):
            with self.assertRaises(web.HTTPBadGateway) as ctx:
                await proxy.forward(r)
        self.assertEqual(ctx.exception.headers['X-Tethys-Transport-Retryable'], '1')
        self.assertEqual(r['tethys_stage'], 'upstream_headers')


if __name__ == '__main__':
    unittest.main()
