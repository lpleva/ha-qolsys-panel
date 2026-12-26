"""One bad panel message never stops the integration.

Upstream qolsys-controller 1.17.0 (0936006), written our way: A1 a message that
cannot be handled is skipped with one WARNING (topic and exception type, never the
payload) and the next good one is applied; A2 when run_forever ends for good the
controller never keeps reading CONNECTED.
"""

import asyncio
import logging
from unittest.mock import MagicMock

from conftest import PANEL_MAC
from fake_panel import (
    CONNECT_COMMANDS,
    RESPONSE_TOPIC,
    SENSOR_URI,
    STATE_URI,
    FakePanel,
    sensor_update,
)
import pytest

from custom_components.qolsys_panel.entity import QolsysPanelEntity
from custom_components.qolsys_panel.vendor.qolsys_controller.database.db import QolsysDB
from custom_components.qolsys_panel.vendor.qolsys_controller.enum_qolsys import (
    ControllerState,
    QolsysNotification,
)
from custom_components.qolsys_panel.vendor.qolsys_controller.panel import QolsysPanel

SECRET = "4711-secret"
LIBRARY = "custom_components.qolsys_panel.vendor.qolsys_controller"


@pytest.fixture
async def panel(monkeypatch):
    """A connected controller on a scripted panel; nothing but the connect sequence goes out."""
    fake = FakePanel(monkeypatch)
    await fake.connect()
    yield fake
    await fake.stop()
    assert set(fake.sent) <= CONNECT_COMMANDS


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


@pytest.mark.parametrize(
    ("topic", "message", "error"),
    [
        ("iq2meid", [], "AttributeError"),
        ("iq2meid", [SECRET], "AttributeError"),
        ("iq2meid", SECRET, "AttributeError"),
        ("iq2meid", None, "AttributeError"),
        (
            "iq2meid",
            {"eventName": "dbChanged", "dbOperation": "update", "uri": SENSOR_URI, "note": SECRET},
            "AttributeError",
        ),
        (
            "iq2meid",
            {
                "eventName": "dbChanged",
                "dbOperation": "insert",
                "uri": STATE_URI,
                "contentValues": {"_id": "9", "name": [SECRET]},
            },
            "QolsysSqlError",
        ),
        ("ZWAVE_RESPONSE", {"note": SECRET}, "AttributeError"),
        (RESPONSE_TOPIC, [SECRET], "AttributeError"),
    ],
)
async def test_a1_a_bad_message_is_skipped_and_the_next_one_applied(
    panel: FakePanel, caplog, topic: str, message, error: str
) -> None:
    """One WARNING with the topic and the exception type; the listener lives on."""
    caplog.set_level(logging.DEBUG, logger=LIBRARY)
    caplog.clear()

    panel.send(message, topic)
    panel.send(sensor_update("1", "Open"))
    await panel.until(lambda: panel.zone_status("1") == "Open")

    assert panel.controller.controller_state is ControllerState.CONNECTED
    assert len(panel.connections) == 1
    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert topic in warnings[0]
    assert error in warnings[0]
    assert SECRET not in caplog.text


@pytest.mark.parametrize("payload", [b"{" + SECRET.encode(), b"\xff" + SECRET.encode()])
async def test_a1_invalid_json_is_reported_without_the_payload(
    panel: FakePanel, caplog, payload: bytes
) -> None:
    """The warning that was already there names the topic only."""
    caplog.clear()

    panel.send(payload)
    panel.send(sensor_update("1", "Open"))
    await panel.until(lambda: panel.zone_status("1") == "Open")

    assert _warnings(caplog) == ["Invalid JSON payload on topic iq2meid"]
    assert SECRET not in caplog.text


async def test_a1_a_zone_message_with_an_unknown_type_still_reports_the_zone(
    panel: FakePanel, caplog
) -> None:
    """The status in the same message reaches the entities; the known type is kept."""
    zone = panel.controller.state.zone("1")
    assert zone is not None
    seen: list[str] = []
    zone.register(
        QolsysNotification.ZONE_UPDATE, lambda *_: seen.append(zone.sensorstatus.value)
    )
    message = sensor_update("1", "Open")
    message["contentValues"] |= {"sensortype": "Brand New Type", "zone_type": "later"}
    caplog.clear()

    panel.send(message)
    await panel.until(lambda: panel.zone_status("1") == "Open")

    assert seen == ["Open"]
    assert zone.sensortype.value == "Door_Window"
    # A field after the type is applied, and the message counts as read, not skipped
    assert zone.to_dict()["zone_type"] == "later"
    assert _warnings(caplog) == ["Unknown ZoneSensorType: Brand New Type"]


async def test_a1_a_zone_message_that_fails_halfway_still_notifies(
    panel: FakePanel, monkeypatch
) -> None:
    """What was applied before the failure is announced, not held back."""
    zone = panel.controller.state.zone("1")
    assert zone is not None
    seen: list[str] = []
    zone.register(
        QolsysNotification.ZONE_UPDATE, lambda *_: seen.append(zone.sensorstatus.value)
    )
    monkeypatch.setattr(
        type(zone), "sensorgroup", property(lambda _s: "x", MagicMock(side_effect=RuntimeError))
    )
    message = sensor_update("1", "Open")
    message["contentValues"]["sensorgroup"] = "entryexitdelay"

    panel.send(message)
    await panel.settle()

    assert seen == ["Open"]
    assert panel.controller.controller_state is ControllerState.CONNECTED


async def test_a1_cancellation_still_ends_the_listener(monkeypatch) -> None:
    """A cancel that lands inside a handler is not mistaken for a bad message.

    The listener runs on its own here: under run_forever, one that swallowed the cancel
    would hang the test instead of failing it.
    """
    fake = FakePanel(monkeypatch)
    connection = await fake._open()
    entered = asyncio.Event()

    async def handler(_response) -> None:
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(fake.controller.mqtt_command_queue, "handle_response", handler)
    connection.deliver(RESPONSE_TOPIC, b'{"requestID": "x"}')
    task = asyncio.create_task(fake.controller.mqtt_listen_task(connection))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        await asyncio.wait({task}, timeout=1)
        assert task.done()
        assert task.cancelled()
    finally:
        # A listener that swallowed the first cancel is now waiting for a message
        task.cancel()
        await asyncio.wait({task}, timeout=1)


async def test_a2_a_cancelled_run_reads_stopped(panel: FakePanel) -> None:
    assert panel.task is not None
    panel.task.cancel()
    done, _pending = await asyncio.wait({panel.task}, timeout=2)

    assert panel.task in done
    assert panel.controller.controller_state is ControllerState.STOPPED


def test_a1_a_user_row_the_library_does_not_handle_stays_out_of_the_log(caplog) -> None:
    """The catch-all debug lines name the fields; a user row carries the PIN."""
    controller = MagicMock()
    parser = QolsysPanel(controller)
    caplog.set_level(logging.DEBUG)
    user_uri = parser.db.table_user.uri

    for data in (
        {"eventName": "dbChanged", "dbOperation": "update", "uri": user_uri},
        {"eventName": "dbChanged", "dbOperation": "delete", "uri": "content://new"},
        {"eventName": "dbChanged", "dbOperation": "insert", "uri": "content://new"},
        {"eventName": "dbChanged", "dbOperation": "replace", "uri": user_uri},
        {"eventName": "somethingNew"},
        {"eventName": "chime"},
        {"eventName": "eventNameDoorBell"},
    ):
        parser.parse_iq2meid_message({**data, "contentValues": {"userPin": SECRET}})

    assert SECRET not in caplog.text


def test_a1_database_errors_and_unread_tables_never_log_values(caplog) -> None:
    """A failed query and a table without a reader name the columns only."""
    caplog.set_level(logging.DEBUG)
    db = QolsysDB()

    db.table_user.update(f"nosuchcolumn='{SECRET}'", None, {"userPin": SECRET})
    db.table_user.update("userid=?", [SECRET, SECRET], {"userPin": SECRET})
    db.table_user.delete("nosuchcolumn=?", [SECRET])
    db.table_shades.insert({"_id": "1", "name": SECRET})

    assert "userPin" in caplog.text
    assert SECRET not in caplog.text


async def test_a2_a_fatal_end_reads_stopped_and_unavailable(panel: FakePanel) -> None:
    """The entities go unavailable instead of keeping the last value."""
    entity = QolsysPanelEntity(panel.controller, PANEL_MAC)
    writes: list[bool] = []
    entity.async_write_ha_state = lambda: writes.append(entity.available)
    await entity.async_added_to_hass()
    assert entity.available is True

    panel.fail(RuntimeError("fatal"))
    assert panel.task is not None
    with pytest.raises(RuntimeError, match="fatal"):
        await asyncio.wait_for(asyncio.shield(panel.task), 2)

    assert panel.controller.controller_state is ControllerState.STOPPED
    assert entity.available is False
    assert writes[-1] is False


async def test_a2_a_failing_pairing_server_cannot_hold_the_state(panel: FakePanel) -> None:
    """STOPPED is set even when closing the pairing server raises."""
    server = MagicMock()
    server.stop = MagicMock(side_effect=OSError("close"))
    panel.controller._pairing_server = server

    panel.fail(RuntimeError("fatal"))
    assert panel.task is not None
    await asyncio.wait({panel.task}, timeout=2)

    assert isinstance(panel.task.exception(), OSError)
    assert panel.controller.controller_state is ControllerState.STOPPED
    assert panel.controller._shutdown_complete.is_set()


@pytest.mark.parametrize(
    "state",
    [
        ControllerState.CONFIGURING,
        ControllerState.CONNECTING,
        ControllerState.RECONNECTING,
    ],
)
async def test_a2_ends_stopped_from_every_state(monkeypatch, state: ControllerState) -> None:
    """Whatever the controller was doing, a fatal end leaves it STOPPED."""
    controller = FakePanel(monkeypatch).controller

    async def supervised(**_kwargs) -> None:
        if state is ControllerState.RECONNECTING:
            await controller.set_controller_state(ControllerState.CONNECTING)
        await controller.set_controller_state(state)
        raise RuntimeError("fatal")

    monkeypatch.setattr(controller, "run_supervised", supervised)
    with pytest.raises(RuntimeError):
        await controller.run_forever()

    assert controller.controller_state is ControllerState.STOPPED
