#!/usr/bin/env python3
"""Streaming HTTP reverse proxy. Acquire a GPU lease before forwarding work."""
import asyncio
import logging
from contextlib import asynccontextmanager
from aiohttp import web, ClientSession, ClientTimeout, ClientError, TCPConnector, DummyCookieJar
from multidict import CIMultiDict
from yarl import URL

LOG = logging.getLogger('power-proxy')
UPSTREAM = 'http://127.0.0.1:8081'
SOCKET = '/run/ninfer-power/clock.sock'
HOP = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
       'te', 'trailer', 'transfer-encoding', 'upgrade', 'proxy-connection', 'expect'}
READ_ONLY = {'/', '/health', '/dashboard', '/metrics', '/slots', '/props', '/v1/models', '/v1/load', '/favicon.ico'}


def needs_gpu(request):
    if request.method == 'OPTIONS':
        return False
    return not (request.method in ('GET', 'HEAD') and (
        request.path in READ_ONLY or request.path.startswith('/v1/models/') or
        request.path.startswith('/v1/responses/')))


def headers_for(headers):
    drop = HOP | {x.strip().lower() for line in headers.getall('Connection', []) for x in line.split(',')}
    return CIMultiDict((k, v) for k, v in headers.items() if k.lower() not in drop)


@asynccontextmanager
async def lease(socket):
    writer = None
    try:
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(socket), 3)
            writer.write(b'ACQUIRE\n')
            await asyncio.wait_for(writer.drain(), 3)
            if await asyncio.wait_for(reader.readline(), 15) != b'OK\n':
                raise OSError('clock helper did not acknowledge')
        except (OSError, asyncio.TimeoutError) as exc:
            LOG.error('Cannot acquire GPU lease: %s', exc)
            raise web.HTTPServiceUnavailable(text='GPU clock controller unavailable') from exc
        yield
    finally:
        if writer:
            writer.close()  # synchronous close even if this task was cancelled
            try:
                await writer.wait_closed()
            except OSError:
                pass


@asynccontextmanager
async def no_lease():
    yield


# Tethys transport reliability v1
async def forward(request):
    import uuid
    request_id = uuid.uuid4().hex[:12]
    stage = 'lease'
    started = asyncio.get_running_loop().time()
    try:
        return await forward_with_lease(request, request_id, started)
    except asyncio.CancelledError:
        # Browser/proxy disconnect during clock activation is not a GPU fault.
        stage = request.get('tethys_stage', stage)
        LOG.warning('Proxy request cancelled id=%s stage=%s elapsed_ms=%.0f',
                    request_id, stage, (asyncio.get_running_loop().time() - started) * 1000)
        raise
    except web.HTTPException as exc:
        # Do not keep a socket alive after an admission/transport failure.
        exc.force_close()
        if exc.status == 503 and request.get('tethys_stage', 'lease') == 'lease':
            exc.headers['X-Tethys-Transport-Retryable'] = '1'
        raise


async def forward_with_lease(request, request_id, started):
    if request.headers.get('Upgrade'):
        raise web.HTTPNotImplemented(text='HTTP/SSE only')
    # The original Host, Origin and Sec-Fetch-* stay intact for NInfer's security checks.
    url = URL(request.app['upstream'] + request.rel_url.raw_path_qs, encoded=True)
    response = None
    async with (lease(request.app['socket']) if needs_gpu(request) else no_lease()):
        request['tethys_stage'] = 'upstream_headers'
        try:
            async with request.app['client'].request(
                request.method, url, headers=headers_for(request.headers),
                data=request.content.iter_chunked(65536) if request.can_read_body else None,
                allow_redirects=False,
            ) as upstream:
                response = web.StreamResponse(status=upstream.status, reason=upstream.reason,
                                              headers=headers_for(upstream.headers))
                response.force_close()  # Avoid stale keep-alive on the client leg.
                request['tethys_stage'] = 'stream'
                await response.prepare(request)
                async for chunk in upstream.content.iter_any():
                    await response.write(chunk)
                await response.write_eof()
                return response
        except (ClientError, asyncio.TimeoutError, OSError) as exc:
            LOG.warning('Proxy transport failure id=%s stage=%s elapsed_ms=%.0f kind=%s',
                        request_id, request.get('tethys_stage'),
                        (asyncio.get_running_loop().time() - started) * 1000, type(exc).__name__)
            if response is not None and response.prepared:
                if request.transport:
                    request.transport.close()  # do not append an error to a partial SSE stream
                return response
            # A fresh inference request is safe only before any response headers.
            raise web.HTTPBadGateway(text='NInfer upstream unavailable',
                                     headers={'X-Tethys-Transport-Retryable': '1'}) from exc


async def client_context(app):
    # Do not decompress or buffer the upstream response. No short read timeout for long prefills.
    async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=5, sock_read=None),
                             auto_decompress=False, connector=TCPConnector(limit=64, force_close=True), cookie_jar=DummyCookieJar(),
                             skip_auto_headers={'Accept-Encoding', 'User-Agent', 'Content-Type'}) as client:
        app['client'] = client
        yield


def make_app(upstream=UPSTREAM, socket=SOCKET):
    app = web.Application(handler_args={'auto_decompress': False})
    app['upstream'], app['socket'] = upstream, socket
    app.cleanup_ctx.append(client_context)
    app.router.add_route('*', '/{path:.*}', forward)
    return app


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
    web.run_app(make_app(), host='0.0.0.0', port=8080, handler_cancellation=True,
                access_log=None, shutdown_timeout=10)
