import asyncio
import ssl
import tempfile
from pathlib import Path

import pytest

from bright_registry.egress import CA, Egress, Policy, Upstream

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def sock_dir():
    # unix socket paths are short; pytest's tmp_path can be too long
    with tempfile.TemporaryDirectory(prefix="eg", dir="/tmp") as d:
        yield Path(d)


@pytest.fixture
def ca(tmp_path):
    ca = CA(tmp_path / "ca")
    yield ca
    ca.close()


async def echo_http(reader, writer):
    """Answers with the request it got, head and body."""
    head = await reader.readuntil(b"\r\n\r\n")
    length = next(
        (int(line.split(b":")[1]) for line in head.split(b"\r\n") if line.lower().startswith(b"content-length")),
        0,
    )
    body = await reader.readexactly(length) if length else b""
    payload = head + body
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(payload) + payload)
    await writer.drain()
    writer.close()


async def serve(handler, tls=None):
    server = await asyncio.start_server(handler, "127.0.0.1", 0, ssl=tls)
    return server, server.sockets[0].getsockname()[1]


async def proxy(path, policy, ca, **kwargs) -> Egress:
    egress = Egress(path / "egress.sock", policy, ca, "test", **kwargs)
    await egress.start()
    return egress


async def exchange(path, raw: bytes) -> bytes:
    reader, writer = await asyncio.open_unix_connection(str(path / "egress.sock"))
    writer.write(raw)
    await writer.drain()
    data = await reader.read()
    writer.close()
    return data


async def test_routes_to_an_upstream_with_its_headers(sock_dir, ca):
    server, port = await serve(echo_http)
    upstream = Upstream(f"http://127.0.0.1:{port}/base", {"Authorization": "Bearer real"})
    egress = await proxy(sock_dir, Policy(upstreams={"gateway": upstream}), ca)

    reply = await exchange(
        sock_dir,
        b"POST /gateway/v1/messages?beta=1 HTTP/1.1\r\nHost: 127.0.0.1:3128\r\n"
        b"Authorization: Bearer placeholder\r\nContent-Length: 2\r\n\r\nhi",
    )
    absolute = await exchange(
        sock_dir, b"GET http://127.0.0.1:3128/gateway HTTP/1.1\r\nHost: 127.0.0.1:3128\r\n\r\n"
    )
    await egress.close()
    server.close()

    assert reply.startswith(b"HTTP/1.1 200 OK")
    assert b"POST /base/v1/messages?beta=1 HTTP/1.1" in reply
    assert b"Authorization: Bearer real" in reply
    assert b"placeholder" not in reply
    assert f"Host: 127.0.0.1:{port}".encode() in reply
    assert reply.endswith(b"hi")
    assert b"GET /base HTTP/1.1" in absolute


async def test_refuses_what_the_policy_does_not_allow(sock_dir, ca):
    egress = await proxy(sock_dir, Policy(allow=["localhost", "example.com"]), ca)

    unknown = await exchange(sock_dir, b"GET /nope/x HTTP/1.1\r\n\r\n")
    denied = await exchange(sock_dir, b"CONNECT evil.example:443 HTTP/1.1\r\n\r\n")
    suffix = await exchange(sock_dir, b"CONNECT api.example.com:443 HTTP/1.1\r\n\r\n")
    loopback = await exchange(sock_dir, b"CONNECT localhost:443 HTTP/1.1\r\n\r\n")
    await egress.close()

    assert unknown.startswith(b"HTTP/1.1 404")
    assert denied.startswith(b"HTTP/1.1 403")
    assert suffix.startswith(b"HTTP/1.1 403")
    assert loopback.startswith(b"HTTP/1.1 403") and b"resolves to no address" in loopback


async def test_tunnels_to_an_allowed_address(sock_dir, ca):
    async def upper(reader, writer):
        writer.write((await reader.read(5)).upper())
        await writer.drain()
        writer.close()

    server, port = await serve(upper)
    egress = await proxy(sock_dir, Policy(allow=[f"127.0.0.0/8:{port}"]), ca)

    reply = await exchange(sock_dir, b"CONNECT 127.0.0.1:%d HTTP/1.1\r\n\r\nhello" % port)
    await egress.close()
    server.close()

    assert reply == b"HTTP/1.1 200 Connection established\r\n\r\nHELLO"


async def test_sets_credentials_on_intercepted_https(sock_dir, ca):
    host = "api.example.test"
    server, port = await serve(echo_http, tls=ca.server_context(host))
    trust = ssl.create_default_context(cadata=ca.cert_pem.decode())

    async def resolve(name, p):
        return ["127.0.0.1"]

    policy = Policy(allow=["127.0.0.1"], credentials={host: {"Authorization": "token real"}})
    egress = await proxy(sock_dir, policy, ca, upstream_tls=trust, resolve=resolve)

    reader, writer = await asyncio.open_unix_connection(str(sock_dir / "egress.sock"))
    writer.write(f"CONNECT {host}:{port} HTTP/1.1\r\n\r\n".encode())
    assert await reader.readuntil(b"\r\n\r\n") == b"HTTP/1.1 200 Connection established\r\n\r\n"
    await writer.start_tls(trust, server_hostname=host)
    writer.write(f"GET /repos HTTP/1.1\r\nHost: {host}\r\nAuthorization: token placeholder\r\n\r\n".encode())
    reply = await reader.read()
    writer.close()
    await egress.close()
    server.close()

    assert reply.startswith(b"HTTP/1.1 200 OK")
    assert b"GET /repos HTTP/1.1" in reply
    assert b"Authorization: token real" in reply
    assert b"placeholder" not in reply


async def test_reaches_an_upstream_on_its_socket_with_the_agents_traceparent(sock_dir, ca):
    server = await asyncio.start_unix_server(echo_http, str(sock_dir / "mcp.sock"))
    movies = Upstream("http://localhost/mcp", {}, ["/mcp"], socket=str(sock_dir / "mcp.sock"), traced=True)
    egress = await proxy(sock_dir, Policy(upstreams={"mcp-movies": movies}), ca)
    request = b"POST /mcp-movies HTTP/1.1\r\ntraceparent: forged\r\nContent-Length: 2\r\n\r\n{}"

    untraced = await exchange(sock_dir, request)
    egress.traceparent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    traced = await exchange(sock_dir, request)
    await egress.close()
    server.close()

    assert untraced.startswith(b"HTTP/1.1 200") and b"POST /mcp HTTP/1.1" in untraced
    assert b"Host: localhost" in untraced and untraced.endswith(b"{}")
    assert b"traceparent: 00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01" in traced
    assert b"forged" not in traced


async def test_a_traced_gateway_upstream_carries_the_agents_traceparent(sock_dir, ca):
    server, port = await serve(echo_http)
    gateway = Upstream(f"http://127.0.0.1:{port}", {}, paths=["/v1/messages"], models=["claude-*"], traced=True)
    egress = await proxy(sock_dir, Policy(upstreams={"gateway": gateway}), ca)
    egress.traceparent = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    body = b'{"model": "claude-s"}'

    reply = await exchange(
        sock_dir,
        b"POST /gateway/v1/messages HTTP/1.1\r\nHost: 127.0.0.1:3128\r\n"
        b"traceparent: forged\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body),
    )
    await egress.close()
    server.close()

    assert reply.startswith(b"HTTP/1.1 200") and reply.endswith(body)
    assert b"traceparent: 00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01" in reply
    assert b"forged" not in reply


def test_ca_persists_and_bundles_the_public_roots(tmp_path):
    first = CA(tmp_path / "ca")
    again = CA(tmp_path / "ca")

    assert first.cert_pem == again.cert_pem
    assert first.bundle().endswith(first.cert_pem)
    assert first.bundle().count(b"BEGIN CERTIFICATE") > 10
    first.close()
    again.close()


async def test_upstreams_keep_to_their_paths_and_models(sock_dir, ca):
    server, port = await serve(echo_http)
    gateway = Upstream(f"http://127.0.0.1:{port}", {}, paths=["/v1/messages"], models=["claude-*"])
    egress = await proxy(sock_dir, Policy(upstreams={"gateway": gateway}), ca)

    def post(path: str, body: bytes) -> bytes:
        return b"POST %s HTTP/1.1\r\nContent-Length: %d\r\n\r\n%s" % (path.encode(), len(body), body)

    allowed = await exchange(sock_dir, post("/gateway/v1/messages?beta=true", b'{"model": "claude-sonnet-5-5"}'))
    count = await exchange(sock_dir, post("/gateway/v1/messages/count_tokens", b'{"model": "claude-haiku"}'))
    admin = await exchange(sock_dir, post("/gateway/key/generate", b"{}"))
    sneaky = await exchange(sock_dir, post("/gateway/v1/messages/../../key/generate", b"{}"))
    billed = await exchange(sock_dir, post("/gateway/v1/messages", b'{"model": "smart"}'))
    chunked = await exchange(
        sock_dir, b"POST /gateway/v1/messages HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n"
    )
    await egress.close()
    server.close()

    assert allowed.startswith(b"HTTP/1.1 200") and allowed.endswith(b'{"model": "claude-sonnet-5-5"}')
    assert count.startswith(b"HTTP/1.1 200")
    assert admin.startswith(b"HTTP/1.1 403")
    assert sneaky.startswith(b"HTTP/1.1 403")
    assert billed.startswith(b"HTTP/1.1 403") and b"'smart'" in billed
    assert chunked.startswith(b"HTTP/1.1 411")


def test_allow_rules_default_to_web_ports():
    policy = Policy(allow=["github.com", "*.example.com", "10.0.0.0/8:5432", "[::1]:22", "fd00::/8"])

    assert policy.allows("github.com", 443, 443)
    assert policy.allows("GitHub.com.", 443, 443)
    assert not policy.allows("github.com", 22, 443)
    assert policy.allows("github.com", 80, 80)
    assert policy.allows("api.example.com", 443, 443)
    assert not policy.allows("example.com", 443, 443)
    assert policy.allows("10.1.2.3", 5432, 443)
    assert not policy.allows("10.1.2.3", 443, 443)
    assert policy.allows("::1", 22, 443)
    assert policy.allows("fd00::1", 443, 443)


async def test_tries_each_address(sock_dir, ca):
    async def upper(reader, writer):
        writer.write((await reader.read(5)).upper())
        await writer.drain()
        writer.close()

    server, port = await serve(upper)

    async def resolve(name, p):
        return ["127.0.0.2", "127.0.0.1"]

    policy = Policy(allow=[f"svc.test:{port}", "127.0.0.0/8"])
    egress = await proxy(sock_dir, policy, ca, resolve=resolve)

    reply = await exchange(sock_dir, b"CONNECT svc.test:%d HTTP/1.1\r\n\r\nhello" % port)
    await egress.close()
    server.close()

    assert reply.endswith(b"HELLO")
