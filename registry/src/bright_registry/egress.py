"""The only way out of a session's sandbox: an HTTP proxy on a unix socket, one per
session, which the sandbox reaches at LISTEN. It lets through only what the session's
policy allows, and adds credentials on the way out, so the sandbox never holds them.

- Upstreams: `http://LISTEN/<name>/<path>` goes to the upstream's URL plus <path>, with
  its headers set, e.g. the model gateway or an MCP server on the host. `paths` and
  `models` limit what the sandbox may ask of it.
- Credentials: HTTPS to one of their hosts is intercepted, with a certificate from the
  sandbox's CA, to set their headers.
- Stdio servers: CONNECT `<name>.stdio.bright` runs the server on the host and joins
  the tunnel to its stdin and stdout.
- Allowed hosts (domains, `*.` suffixes, IPs, CIDRs, each with an optional `:port`;
  default 443, or 80 for plain HTTP) are tunneled untouched. A domain that resolves to
  a non-public address is refused unless an IP rule allows it.
"""

import asyncio
import datetime
import fnmatch
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import socket
import ssl
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

import certifi
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

log = logging.getLogger(__name__)

LISTEN_HOST, LISTEN_PORT = "127.0.0.1", 3128
LISTEN = f"{LISTEN_HOST}:{LISTEN_PORT}"
STDIO_SUFFIX = ".stdio.bright"
MAX_HEAD = 64 * 1024
MAX_CHECKED_BODY = 32 * 1024 * 1024
HOP_BY_HOP = {"connection", "proxy-connection", "proxy-authorization", "keep-alive", "te", "upgrade"}
ESTABLISHED = b"HTTP/1.1 200 Connection established\r\n\r\n"

IP = ipaddress.IPv4Address | ipaddress.IPv6Address


@dataclass
class Upstream:
    url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    paths: Sequence[str] = ()
    """Path prefixes on the upstream the sandbox may request; empty allows any."""
    models: Sequence[str] = ()
    """Globs a request body's "model" must match, e.g. claude-*; empty allows any."""

    def refusal(self, path: str) -> str | None:
        segments = unquote(path).split("/")
        if "." in segments or ".." in segments:
            return f"{path} has dot segments"
        if self.paths and not any(_under(path, p) for p in self.paths):
            return f"{path} is not among the upstream's paths"
        return None


def _under(path: str, prefix: str) -> bool:
    prefix = prefix.rstrip("/")
    return path == prefix or path.startswith(prefix + "/") or not prefix


@dataclass
class StdioServer:
    command: str
    args: Sequence[str] = ()
    env: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class _Rule:
    host: str | None
    network: ipaddress.IPv4Network | ipaddress.IPv6Network | None
    port: int | None

    @classmethod
    def parse(cls, rule: str) -> "_Rule":
        rule = rule.lower()
        port = None
        if (m := re.fullmatch(r"(.+):(\d+)", rule)) and not _network(rule):
            rule, port = m.group(1), int(m.group(2))
        rule = rule.strip("[]")
        network = _network(rule)
        return cls(None if network else rule, network, port)

    def matches(self, host: str, port: int, default_port: int) -> bool:
        if port != (self.port or default_port):
            return False
        if ip := _ip(host):
            return self.network is not None and ip in self.network
        if self.host is None:
            return False
        if self.host.startswith("*."):
            return host.endswith(self.host[1:])
        return host == self.host


def _network(rule: str) -> ipaddress.IPv4Network | ipaddress.IPv6Network | None:
    try:
        return ipaddress.ip_network(rule.strip("[]"), strict=False)
    except ValueError:
        return None


def _ip(host: str) -> IP | None:
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None


@dataclass
class Policy:
    allow: Sequence[str] = ()
    upstreams: Mapping[str, Upstream] = field(default_factory=dict)
    credentials: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    """Host → headers set on every HTTPS request to it."""
    stdio: Mapping[str, StdioServer] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._rules = [_Rule.parse(r) for r in self.allow]

    def allows(self, host: str, port: int, default_port: int) -> bool:
        host = host.lower().rstrip(".")
        return any(r.matches(host, port, default_port) for r in self._rules)

    def allows_ip(self, ip: IP) -> bool:
        return any(r.network is not None and ip in r.network for r in self._rules)


class CA:
    """The sandboxes' certificate authority, kept in `directory`, which mints a
    certificate for each intercepted host."""

    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        key_path, cert_path = directory / "ca.key", directory / "ca.pem"
        if not key_path.exists():
            key = ec.generate_private_key(ec.SECP256R1())
            name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Bright Factory sandbox CA")])
            cert = (
                _certificate(name, name, key.public_key(), days=3650)
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                .add_extension(
                    x509.KeyUsage(
                        digital_signature=True, key_cert_sign=True, crl_sign=True,
                        content_commitment=False, key_encipherment=False, data_encipherment=False,
                        key_agreement=False, encipher_only=False, decipher_only=False,
                    ),
                    critical=True,
                )
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                .sign(key, hashes.SHA256())
            )
            _write(key_path, _pem_key(key))
            _write(cert_path, cert.public_bytes(serialization.Encoding.PEM))
        self._key = serialization.load_pem_private_key(key_path.read_bytes(), None)
        self.cert_pem = cert_path.read_bytes()
        self._cert = x509.load_pem_x509_certificate(self.cert_pem)
        self._leaves = tempfile.mkdtemp(prefix="bright-ca-")
        self._contexts: dict[str, ssl.SSLContext] = {}

    def bundle(self) -> bytes:
        """The public CAs plus this one: what the sandbox trusts."""
        return Path(certifi.where()).read_bytes() + b"\n" + self.cert_pem

    def server_context(self, host: str) -> ssl.SSLContext:
        if ctx := self._contexts.get(host):
            return ctx
        key = ec.generate_private_key(ec.SECP256R1())
        ip = _ip(host)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
        cert = (
            _certificate(subject, self._cert.subject, key.public_key(), days=365)
            .add_extension(
                x509.SubjectAlternativeName([x509.IPAddress(ip) if ip else x509.DNSName(host)]),
                critical=False,
            )
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self._cert.public_key()),
                critical=False,
            )
            .sign(self._key, hashes.SHA256())
        )
        path = Path(self._leaves) / f"{secrets.token_hex(8)}.pem"
        _write(path, _pem_key(key) + cert.public_bytes(serialization.Encoding.PEM))
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(path)
        ctx.set_alpn_protocols(["http/1.1"])
        self._contexts[host] = ctx
        return ctx

    def close(self) -> None:
        shutil.rmtree(self._leaves, ignore_errors=True)


def _certificate(subject, issuer, public_key, days: int) -> x509.CertificateBuilder:
    now = datetime.datetime.now(datetime.UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=days))
    )


def _pem_key(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def _write(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


@dataclass
class _Request:
    method: str
    target: str
    headers: list[tuple[str, str]]

    def header(self, name: str) -> str | None:
        return next((v for k, v in self.headers if k.lower() == name), None)


class Egress:
    """One session's proxy, listening on `path` until closed. The socket is open to
    all: what guards it is a directory only the sandbox knows the name of."""

    def __init__(
        self,
        path: Path,
        policy: Policy,
        ca: CA,
        name: str = "",
        upstream_tls: ssl.SSLContext | None = None,
        resolve: Callable[[str, int], "asyncio.Future[list[str]]"] | None = None,
    ):
        self.path = path
        self.policy = policy
        self.ca = ca
        self.name = name
        self.upstream_tls = upstream_tls or ssl.create_default_context(cafile=certifi.where())
        self._resolve = resolve or _resolve
        self._server: asyncio.Server | None = None
        self._handlers: set[asyncio.Task] = set()

    async def start(self) -> None:
        self.path.unlink(missing_ok=True)
        self._server = await asyncio.start_unix_server(self._serve, path=str(self.path), limit=MAX_HEAD)
        os.chmod(self.path, 0o666)

    async def close(self) -> None:
        if self._server:
            self._server.close()
        for task in list(self._handlers):
            task.cancel()
        await asyncio.gather(*self._handlers, return_exceptions=True)
        self.path.unlink(missing_ok=True)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self._handlers.add(task)
        try:
            await self._handle(reader, writer)
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ssl.SSLError) as e:
            log.debug("egress %s: %s", self.name, e)
        except _Refused as e:
            log.info("egress %s refused: %s", self.name, e.reason)
            await _respond(writer, e.status, e.reason)
        finally:
            self._handlers.discard(task)
            writer.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request = await _read_request(reader)
        if request.method == "CONNECT":
            host, port = _host_port(request.target, 443)
            if host.endswith(STDIO_SUFFIX):
                return await self._stdio(host.removesuffix(STDIO_SUFFIX), reader, writer)
            if host in self.policy.credentials:
                return await self._intercept(host, port, reader, writer)
            upstream = await self._connect_allowed(host, port, 443)
            writer.write(ESTABLISHED)
            await _splice(reader, writer, *upstream)
            return
        if request.target.startswith("/"):
            return await self._route(request, request.target, reader, writer)
        url = urlsplit(request.target)
        if url.netloc == LISTEN:
            return await self._route(request, _origin(url), reader, writer)
        if url.scheme != "http" or not url.hostname:
            raise _Refused(400, f"unsupported request target {request.target}")
        upstream = await self._connect_allowed(url.hostname, url.port or 80, 80)
        await _forward(request, _origin(url), url.netloc, {}, reader, writer, upstream)

    async def _route(self, request: _Request, path: str, reader, writer) -> None:
        url = urlsplit(path)
        name, _, rest = url.path.lstrip("/").partition("/")
        upstream = self.policy.upstreams.get(name)
        if upstream is None:
            raise _Refused(404, f"no upstream {name!r}")
        base = urlsplit(upstream.url)
        target = base.path.rstrip("/") + "/" + rest if rest else (base.path or "/")
        if reason := upstream.refusal(target):
            raise _Refused(403, f"{name}: {reason}")
        body = await _checked_body(request, reader, upstream.models, name)
        if url.query:
            target += f"?{url.query}"
        tls = self.upstream_tls if base.scheme == "https" else None
        connection = await _open([base.hostname], base.port or (443 if tls else 80), tls)
        await _forward(request, target, base.netloc, upstream.headers, reader, writer, connection, body)

    async def _intercept(self, host: str, port: int, reader, writer) -> None:
        writer.write(ESTABLISHED)
        await writer.drain()
        await writer.start_tls(self.ca.server_context(host))
        request = await _read_request(reader)
        target = request.target if request.target.startswith("/") else _origin(urlsplit(request.target))
        upstream = await self._connect(host, port, self.upstream_tls)
        netloc = host if port == 443 else f"{host}:{port}"
        await _forward(request, target, netloc, self.policy.credentials[host], reader, writer, upstream)

    async def _connect_allowed(self, host: str, port: int, default_port: int):
        if not self.policy.allows(host, port, default_port):
            raise _Refused(403, f"{host}:{port} is not allowed")
        return await self._connect(host, port, None)

    async def _connect(self, host: str, port: int, tls: ssl.SSLContext | None):
        if ip := _ip(host):
            addresses = [str(ip)]
        else:
            addresses = [
                a for a in await self._resolve(host, port)
                if _ip(a).is_global or self.policy.allows_ip(_ip(a))
            ]
            if not addresses:
                raise _Refused(403, f"{host} resolves to no address allowed from the sandbox")
        return await _open(addresses, port, tls, host)

    async def _stdio(self, name: str, reader, writer) -> None:
        server = self.policy.stdio.get(name)
        if server is None:
            raise _Refused(404, f"no stdio server {name!r}")
        proc = await asyncio.create_subprocess_exec(
            server.command,
            *server.args,
            env={**os.environ, **server.env},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        writer.write(ESTABLISHED)
        try:
            await _splice(reader, writer, proc.stdout, proc.stdin)
        finally:
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), 5)
                except TimeoutError:
                    proc.kill()


class _Refused(Exception):
    def __init__(self, status: int, reason: str):
        self.status, self.reason = status, reason


async def _resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


async def _open(addresses: Sequence[str], port: int, tls: ssl.SSLContext | None, server_hostname: str | None = None):
    """Connects to the first address that answers."""
    error: OSError | None = None
    for address in addresses:
        try:
            return await asyncio.open_connection(
                address, port, ssl=tls, server_hostname=(server_hostname or address) if tls else None,
                limit=MAX_HEAD,
            )
        except OSError as e:
            error = e
    raise _Refused(502, f"cannot reach {server_hostname or addresses[0]}:{port}: {error}")


async def _read_request(reader: asyncio.StreamReader) -> _Request:
    raw = await reader.readuntil(b"\r\n\r\n")
    lines = raw.decode("latin-1").split("\r\n")
    try:
        method, target, _version = lines[0].split(" ", 2)
    except ValueError:
        raise _Refused(400, "malformed request line") from None
    headers = []
    for line in lines[1:]:
        if line:
            name, _, value = line.partition(":")
            headers.append((name.strip(), value.strip()))
    return _Request(method, target, headers)


async def _checked_body(request: _Request, reader, models: Sequence[str], name: str) -> bytes:
    """Reads the body when its model must be checked; b"" otherwise, leaving it to stream."""
    if not models:
        return b""
    if request.header("transfer-encoding"):
        raise _Refused(411, f"{name}: a request whose model is checked needs a Content-Length")
    length = int(request.header("content-length") or 0)
    if not length:
        return b""
    if length > MAX_CHECKED_BODY:
        raise _Refused(413, f"{name}: request body too large to check")
    body = await reader.readexactly(length)
    try:
        model = json.loads(body).get("model")
    except (ValueError, AttributeError):
        raise _Refused(400, f"{name}: request body is not a JSON object") from None
    if not isinstance(model, str) or not any(fnmatch.fnmatchcase(model, m) for m in models):
        raise _Refused(403, f"{name}: model {model!r} is not allowed")
    return body


def _host_port(target: str, default: int) -> tuple[str, int]:
    host, sep, port = target.rpartition(":")
    if not sep or "]" in port:
        return target.strip("[]").lower(), default
    return host.strip("[]").lower(), int(port)


def _origin(url) -> str:
    return (url.path or "/") + (f"?{url.query}" if url.query else "")


async def _forward(request, target, netloc, inject, reader, writer, upstream, body=b"") -> None:
    """Sends one request on, with `inject` set, and relays the response. The upstream
    closes after it: the client opens a new connection for its next request."""
    up_reader, up_writer = upstream
    replaced = {k.lower() for k in inject} | HOP_BY_HOP | {"host"}
    kept = [(k, v) for k, v in request.headers if k.lower() not in replaced]
    lines = [f"{request.method} {target} HTTP/1.1", f"Host: {netloc}"]
    lines += [f"{k}: {v}" for k, v in [*kept, *inject.items()]]
    lines += ["Connection: close", "", ""]
    up_writer.write("\r\n".join(lines).encode("latin-1") + body)
    await up_writer.drain()
    rest = asyncio.create_task(_copy(reader, up_writer))
    try:
        await _copy(up_reader, writer)
    finally:
        rest.cancel()
        await asyncio.gather(rest, return_exceptions=True)
        up_writer.close()


async def _splice(a_reader, a_writer, b_reader, b_writer) -> None:
    async def one_way(r, w):
        try:
            await _copy(r, w)
        finally:
            if w.can_write_eof() and not w.is_closing():
                try:
                    w.write_eof()
                except (OSError, RuntimeError):
                    w.close()
            else:
                w.close()

    try:
        await asyncio.gather(one_way(a_reader, b_writer), one_way(b_reader, a_writer))
    finally:
        b_writer.close()


async def _copy(reader, writer) -> None:
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()


async def _respond(writer: asyncio.StreamWriter, status: int, reason: str) -> None:
    body = reason.encode()
    head = (
        f"HTTP/1.1 {status} {_REASONS.get(status, 'Error')}\r\n"
        f"Content-Type: text/plain\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    )
    try:
        writer.write(head.encode() + body)
        await writer.drain()
    except (ConnectionError, RuntimeError):
        pass


_REASONS = {
    400: "Bad Request", 403: "Forbidden", 404: "Not Found", 411: "Length Required",
    413: "Content Too Large", 502: "Bad Gateway",
}
