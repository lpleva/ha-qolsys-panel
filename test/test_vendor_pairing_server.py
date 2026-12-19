"""Tests for the vendored pairing server (audit H1, L6 item 3)."""

import asyncio
from datetime import UTC, datetime, timedelta
import logging
from pathlib import Path
import ssl
import stat
from unittest.mock import AsyncMock, MagicMock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
import pytest

from custom_components.qolsys_panel.vendor.qolsys_controller.errors import (
    QolsysConfigError,
)
from custom_components.qolsys_panel.vendor.qolsys_controller.pairing_server import (
    QolsysPairingServer,
)
from custom_components.qolsys_panel.vendor.qolsys_controller.pki import QolsysPKI

PKI_ID = "aa:bb:cc:dd:ee:ff"
PANEL_IP = "192.168.1.50"


def _sign(public_key, issuer_name: str, ca_key=None) -> bytes:
    """Sign a certificate for public_key, the way a panel would."""
    if ca_key is None:
        ca_key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_name)])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(public_key)
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC))
        .not_valid_after(datetime.now(UTC) + timedelta(days=1))
        .sign(ca_key, hashes.SHA256())
    )
    return certificate.public_bytes(encoding=serialization.Encoding.PEM)


@pytest.fixture
async def paired(tmp_path: Path) -> tuple[QolsysPairingServer, MagicMock, QolsysPKI]:
    """A pairing server with our own key and CSR already on disk."""
    settings = MagicMock()
    settings.pki_directory = tmp_path / "pki"
    settings.mqtt_bridge_directory = tmp_path / "mqtt_bridge"
    settings.pki_directory.mkdir()
    settings.mqtt_bridge_directory.mkdir()
    settings.panel_ip = ""
    pki = QolsysPKI(settings)
    assert await pki.create(PKI_ID, 1024) is True
    return QolsysPairingServer(settings, pki), settings, pki


def _writer(address: str) -> MagicMock:
    writer = MagicMock()
    writer.get_extra_info.return_value = (address, 51000)
    writer.wait_closed = AsyncMock()
    return writer


async def test_certificate_for_our_key_is_accepted(paired) -> None:
    """A certificate signed for the key in our CSR passes validation."""
    server, _settings, pki = paired
    our_key = serialization.load_pem_private_key(
        pki.key_file_path.read_bytes(), password=None
    )

    await server._validate_client_certificate(_sign(our_key.public_key(), "panel"))


async def test_certificate_for_another_key_is_rejected(paired) -> None:
    """A certificate for someone else's key never becomes our identity."""
    server, _settings, _pki = paired
    other = rsa.generate_private_key(public_exponent=65537, key_size=1024)

    with pytest.raises(QolsysConfigError):
        await server._validate_client_certificate(_sign(other.public_key(), "panel"))


async def test_garbage_certificate_is_rejected(paired) -> None:
    """Bytes that are not a certificate are refused before being written."""
    server, _settings, _pki = paired

    with pytest.raises(QolsysConfigError):
        await server._validate_client_certificate(b"-----BEGIN CERTIFICATE-----\nnope\n")


async def test_garbage_certificate_authority_is_rejected(paired) -> None:
    """The pinned trust anchor must at least parse as X.509."""
    server, _settings, _pki = paired

    with pytest.raises(QolsysConfigError):
        await server._validate_panel_ca(b"not a certificate")


async def test_connection_from_another_address_is_rejected(paired) -> None:
    """With the panel IP known, only the panel may pair (audit H1)."""
    server, settings, _pki = paired
    settings.panel_ip = PANEL_IP
    reader, writer = MagicMock(), _writer("192.168.1.99")

    await server.handle_client(reader, writer)

    reader.readexactly.assert_not_called()
    writer.close.assert_called_once()


async def test_the_expected_panel_is_let_through(paired) -> None:
    """The known-address check refuses others, not the panel itself (review B2)."""
    server, settings, _pki = paired
    settings.panel_ip = PANEL_IP
    reader, writer = MagicMock(), _writer(PANEL_IP)
    # Fail the handshake right after the guards, so nothing is written to disk.
    reader.readexactly = AsyncMock(side_effect=ConnectionResetError)

    await server.handle_client(reader, writer)

    reader.readexactly.assert_awaited_once()
    assert server._peer_address == PANEL_IP


async def test_second_peer_cannot_take_over_the_window(paired) -> None:
    """The first peer owns the pairing window (audit H1)."""
    server, _settings, _pki = paired
    server._peer_address = "192.168.1.50"
    reader, writer = MagicMock(), _writer("192.168.1.99")

    await server.handle_client(reader, writer)

    reader.readexactly.assert_not_called()
    writer.close.assert_called_once()


async def test_connection_after_pairing_is_rejected(paired) -> None:
    """Once pairing is done the server pairs with nobody else."""
    server, _settings, _pki = paired
    server._pairing_done.set()
    reader, writer = MagicMock(), _writer(PANEL_IP)

    await server.handle_client(reader, writer)

    reader.readexactly.assert_not_called()
    writer.close.assert_called_once()


async def test_timeout_closes_the_listening_socket(paired) -> None:
    """The listener is bound for the pairing window only (audit H1)."""
    server, settings, _pki = paired
    settings.pairing_timeout = 0.01

    # Stand in for asyncio.Server: the test harness forbids real sockets.
    listening = MagicMock()
    listening.is_serving.return_value = True
    server._server = listening

    with pytest.raises(QolsysConfigError):
        await server.wait_until_paired()

    listening.close.assert_called_once()


async def test_a_complete_pairing_exchange_succeeds(paired) -> None:
    """The whole handshake still works with the H1 guards in place.

    The other cases here exercise the guards; this one walks the exchange a real
    panel performs, so a mitigation that quietly broke pairing would fail a test
    rather than a house (review, test-review section).
    """
    server, settings, pki = paired
    settings.panel_ip = ""
    settings.random_mac = "aa:bb:cc:dd:ee:01"

    our_key = serialization.load_pem_private_key(
        pki.key_file_path.read_bytes(), password=None
    )
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    client_pem = _sign(our_key.public_key(), "panel", ca_key)
    ca_pem = _sign(ca_key.public_key(), "panel", ca_key)

    panel_mac = b"AA:BB:CC:DD:EE:FF"
    reader = asyncio.StreamReader()
    reader.feed_data(len(panel_mac).to_bytes(2, "big") + panel_mac)
    reader.feed_data(client_pem)
    reader.feed_data(ca_pem)
    reader.feed_eof()

    writer = _writer(PANEL_IP)
    writer.drain = AsyncMock()

    await server.handle_client(reader, writer)

    assert server._pairing_done.is_set()
    assert server._pairing_error is None
    assert settings.panel_mac == "AA:BB:CC:DD:EE:FF"
    assert settings.panel_ip == PANEL_IP
    assert pki.secure_file_path.read_bytes() == client_pem
    assert pki.qolsys_cer_file_path.read_bytes() == ca_pem
    # Audit H2: both files land owner-only.
    assert stat.S_IMODE(pki.secure_file_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(pki.qolsys_cer_file_path.stat().st_mode) == 0o600
    # The panel is sent our MAC and our CSR.
    sent = b"".join(call.args[0] for call in writer.write.call_args_list)
    assert b"aa:bb:cc:dd:ee:01" in sent
    assert pki.csr_file_path.read_bytes() in sent


async def test_a_certificate_for_another_key_never_reaches_disk(paired) -> None:
    """A failed exchange leaves no half-written trust material (audit H1)."""
    server, settings, pki = paired
    settings.panel_ip = ""
    settings.random_mac = "aa:bb:cc:dd:ee:01"
    attacker = rsa.generate_private_key(public_exponent=65537, key_size=1024)

    panel_mac = b"AA:BB:CC:DD:EE:FF"
    reader = asyncio.StreamReader()
    reader.feed_data(len(panel_mac).to_bytes(2, "big") + panel_mac)
    reader.feed_data(_sign(attacker.public_key(), "attacker"))
    reader.feed_eof()

    writer = _writer(PANEL_IP)
    writer.drain = AsyncMock()

    await server.handle_client(reader, writer)

    assert isinstance(server._pairing_error, QolsysConfigError)
    assert not pki.secure_file_path.exists()
    assert not pki.qolsys_cer_file_path.exists()


# Upstream 1.14.0 (2198cd2), written our way: a panel that connects and goes
# silent mid-pairing no longer makes stop() hang (R5), and the connection stop()
# closes is logged at DEBUG, not as a pairing failure (R6).


@pytest.fixture
async def tls_paired(tmp_path: Path) -> tuple[QolsysPairingServer, MagicMock, QolsysPKI]:
    """Like paired, with a key OpenSSL will serve TLS with (2048 bits)."""
    settings = MagicMock()
    settings.pki_directory = tmp_path / "pki"
    settings.mqtt_bridge_directory = tmp_path / "mqtt_bridge"
    settings.pki_directory.mkdir()
    settings.mqtt_bridge_directory.mkdir()
    pki = QolsysPKI(settings)
    assert await pki.create(PKI_ID, 2048) is True
    return QolsysPairingServer(settings, pki), settings, pki


async def _silent_panel(paired):
    """Start the real TLS listener on loopback and connect a client that says nothing.

    The tests that use it take socket_enabled: this is a real listener on 127.0.0.1,
    the only way to reproduce asyncio.Server waiting on an open connection.
    """
    server, settings, _pki = paired
    settings.plugin_ip = "127.0.0.1"
    settings.panel_ip = ""
    settings.pairing_timeout = 60
    server._pairing_port = 0
    await server._start_server()
    port = server._server.sockets[0].getsockname()[1]

    client_context = ssl.create_default_context()
    client_context.check_hostname = False
    client_context.verify_mode = ssl.CERT_NONE
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    # The TLS handshake by hand over the plain stream, so that afterwards the
    # client reads nothing at all: a panel gone silent never answers the TLS
    # close_notify that a graceful close() sends and then waits on (Python 3.14
    # closes a server's clients that way when serve_forever is cancelled).
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    tls = client_context.wrap_bio(incoming, outgoing)
    async with asyncio.timeout(5):
        while True:
            try:
                tls.do_handshake()
                break
            except ssl.SSLWantReadError:
                writer.write(outgoing.read())
                await writer.drain()
                incoming.write(await reader.read(65536))
        writer.write(outgoing.read())
        await writer.drain()

    async with asyncio.timeout(5):
        while not server._client_active:
            await asyncio.sleep(0.01)
    return server, reader, writer


async def _stop_within(server: QolsysPairingServer, writer, seconds: float) -> bool:
    """Run stop(); True when it returned within seconds.

    stop() swallows a cancellation, so a timeout cannot interrupt it. If it is
    still waiting after seconds, the client drops the connection, which lets it
    finish, and the answer is False.
    """
    stopping = asyncio.create_task(server.stop())
    done, _pending = await asyncio.wait({stopping}, timeout=seconds)
    writer.transport.abort()
    await stopping
    return bool(done)


async def test_stop_returns_with_a_silent_panel_connected(tls_paired, socket_enabled, monkeypatch) -> None:
    """A panel that connects and then says nothing cannot hold stop() (R5).

    asyncio.Server.wait_closed() waits for every open connection to drop. Python
    3.14 closes a server's clients itself when serve_forever is cancelled; older
    Pythons do not, and then stop() waited on the panel forever. close_clients is
    stubbed out so this test proves stop() drops the connection on its own,
    whatever the Python version does.
    """
    monkeypatch.setattr(asyncio.Server, "close_clients", lambda self: None)
    server, _reader, writer = await _silent_panel(tls_paired)

    assert await _stop_within(server, writer, 5), "stop() waited on a silent panel"
    assert server._server is None
    assert server._client_writer is None
    assert server._client_active is False


async def test_stop_closing_the_connection_is_not_a_pairing_failure(tls_paired, socket_enabled, caplog) -> None:
    """The connection stop() closes logs at DEBUG, never as an exception (R6)."""
    server, _reader, writer = await _silent_panel(tls_paired)
    logger = "custom_components.qolsys_panel.vendor.qolsys_controller.pairing_server"
    with caplog.at_level(logging.DEBUG, logger=logger):
        assert await _stop_within(server, writer, 5)
        await asyncio.sleep(0.05)

    records = [r for r in caplog.records if r.name == logger]
    assert [r for r in records if r.levelno >= logging.ERROR] == []
    assert [r for r in records if r.exc_info] == []
    assert any("closed by stop" in r.getMessage() for r in records if r.levelno == logging.DEBUG)


async def test_stop_keeps_the_timeout_error(tls_paired, socket_enabled) -> None:
    """The pairing timeout's error survives the connection stop() then drops."""
    server, _reader, writer = await _silent_panel(tls_paired)
    server._on_pairing_timeout()
    timeout_error = server._pairing_error
    assert isinstance(timeout_error, QolsysConfigError)

    assert await _stop_within(server, writer, 5)
    await asyncio.sleep(0.05)

    assert server._pairing_error is timeout_error
    with pytest.raises(QolsysConfigError, match="timed out"):
        await server.wait_until_paired()


async def test_stop_without_an_error_is_not_read_as_paired(tls_paired, socket_enabled) -> None:
    """With no error recorded, the dropped connection still records one."""
    server, _reader, writer = await _silent_panel(tls_paired)

    assert await _stop_within(server, writer, 5)
    await asyncio.sleep(0.05)

    assert server._pairing_done.is_set()
    with pytest.raises(QolsysConfigError, match="stopped before"):
        await server.wait_until_paired()


async def test_a_handler_forgets_its_writer_when_it_ends(paired) -> None:
    """handle_client clears the writer it remembered, whatever ended the exchange (R5)."""
    server, settings, _pki = paired
    settings.panel_ip = ""
    reader, writer = MagicMock(), _writer(PANEL_IP)
    seen = []

    async def fail(_n):
        seen.append(server._client_writer)
        raise ConnectionResetError

    reader.readexactly = fail

    await server.handle_client(reader, writer)

    assert seen == [writer]
    assert server._client_writer is None
