"""Exercise HTTPS trust and isolation without changing the host's certificate store."""

import asyncio
import json
import ssl
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Address
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from solin.core import tls
from solin.core.hub.http import HubError, HubTransport
from solin.core.hub.hub_access import CERT_OVERRIDE, KEY_ENV
from solin.core.hub.settings import HubServer
from solin.core.updates import github
from solin.platform import https_runtime


def _loopback_identity(directory: Path) -> tuple[ssl.SSLContext, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Loopback")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(IPv4Address("127.0.0.1"))]), False)
        .sign(key, hashes.SHA256())
    )
    cert, private = directory / "server.pem", directory / "key.pem"
    cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, private)
    return context, cert


def test_development_authority_is_isolated_from_public_clients(tmp_path: Path, monkeypatch):
    context, certificate = _loopback_identity(tmp_path)
    monkeypatch.setenv(KEY_ENV, "local-test")
    monkeypatch.setenv(CERT_OVERRIDE, str(certificate))

    async def reply(request: web.Request):
        return web.json_response({"ok": True} if request.method == "POST" else [])

    def read(url: str):
        with build_opener(ProxyHandler({}), tls.https_handler()).open(url, timeout=5) as response:
            return response.status

    async def exercise():
        app = web.Application()
        app.router.add_route("*", "/", reply)
        server = TestServer(app)
        await server.start_server(ssl=context)
        async with server:
            url = str(server.make_url("/"))
            hub = HubTransport(HubServer(f"127.0.0.1:{server.port}"))
            assert await asyncio.to_thread(hub.post, "/", {}) == {"ok": True}
            with pytest.raises(URLError) as rejected:
                await asyncio.to_thread(read, url)
            assert isinstance(rejected.value.reason, ssl.SSLCertVerificationError)
            monkeypatch.setattr(github, "_API", url)
            releases = github.GitHubReleases(tmp_path)
            with pytest.raises(aiohttp.ClientConnectorCertificateError):
                await releases.history(False)
            monkeypatch.delenv(CERT_OVERRIDE)
            with pytest.raises(HubError) as failure:
                await asyncio.to_thread(hub.post, "/", {})
            assert isinstance(failure.value.__cause__, ssl.SSLCertVerificationError)

            # A controlled trust source must reach both the catalog and update adapters.
            trusted = ssl.create_default_context(cafile=certificate)
            monkeypatch.setattr(tls, "client_context", lambda: trusted)
            assert await asyncio.to_thread(read, url) == 200
            assert not (await releases.history(False)).items
            async with aiohttp.ClientSession(connector=tls.https_connector()) as session:
                with pytest.raises(aiohttp.ClientConnectorCertificateError):
                    await session.get(url, server_hostname="wrong.invalid")

    asyncio.run(exercise())


def test_https_probe_reports_malformed_response_without_echoing_server_data(tmp_path, monkeypatch, capsys):
    context, certificate = _loopback_identity(tmp_path)
    trusted = ssl.create_default_context(cafile=certificate)
    monkeypatch.setattr(tls, "client_context", lambda: trusted)

    async def malformed(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"private server data\r\n\r\n")
            await writer.drain()
        finally:
            writer.close()

    async def exercise():
        async with await asyncio.start_server(malformed, "127.0.0.1", 0, ssl=context) as server:
            port = server.sockets[0].getsockname()[1]
            monkeypatch.setattr(https_runtime, "_URL", f"https://127.0.0.1:{port}/")
            return await asyncio.to_thread(https_runtime.main, ["--verify-https-runtime"])

    assert asyncio.run(exercise()) == 1
    output = capsys.readouterr()
    assert json.loads(output.out)["error"] == "BadStatusLine"
    assert "private server data" not in output.out + output.err
