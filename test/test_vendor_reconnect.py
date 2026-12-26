"""Lost connections and empty syncs go through the normal reconnect.

Upstream qolsys-controller 1.18.0 (521b46b), written our way: B3 an empty database
sync keeps the stored zones and counts as a failed connection; C1 a QolsysMqttError
reaching the supervisor is a disconnect, never the end; C2 the panel's
"primaryDisconnect" is logged and changes nothing.
"""

import asyncio
import logging
from typing import Any

import aiomqtt
from fake_panel import CONNECT_COMMANDS, DATABASE, SENSOR_URI, FakePanel, sensor_update
import pytest

from custom_components.qolsys_panel.vendor.qolsys_controller.enum_qolsys import (
    ControllerState,
    QolsysNotification,
)
from custom_components.qolsys_panel.vendor.qolsys_controller.errors import QolsysMqttError

GOOD = {"fulldbdata": DATABASE}
EMPTY_SYNCS: list[dict[str, Any]] = [
    {},
    {"fulldbdata": None},
    {"fulldbdata": []},
    {"fulldbdata": [{"uri": SENSOR_URI, "resultSet": []}, {"uri": SENSOR_URI}]},
]


def _states(panel: FakePanel) -> list[ControllerState]:
    """Every state the entities are told about from here on."""
    seen: list[ControllerState] = []
    panel.controller.state.register(
        QolsysNotification.PANEL_STATUS_UPDATE,
        lambda *_: seen.append(panel.controller.controller_state),
    )
    return seen


async def _reconnected(panel: FakePanel, connections: int) -> None:
    await panel.until(
        lambda: len(panel.connections) == connections
        and panel.controller.controller_state is ControllerState.CONNECTED
    )


@pytest.mark.parametrize("empty", EMPTY_SYNCS)
async def test_b3_an_empty_sync_keeps_the_zones_and_reconnects(
    monkeypatch, caplog, empty: dict[str, Any]
) -> None:
    panel = FakePanel(monkeypatch, [GOOD, empty, empty, GOOD])
    await panel.connect()
    deleted: list[object] = []
    panel.controller.state.register(
        QolsysNotification.ZONE_DELETE, lambda *_: deleted.append(1)
    )
    zone = panel.controller.state.zone("1")
    seen = _states(panel)

    panel.fail(aiomqtt.MqttError("dropped"))
    await _reconnected(panel, 4)

    # The two empty answers never read as connected, and each waits longer.
    assert seen == [
        ControllerState.RECONNECTING,
        ControllerState.CONNECTING,
        ControllerState.RECONNECTING,
        ControllerState.CONNECTING,
        ControllerState.RECONNECTING,
        ControllerState.CONNECTING,
        ControllerState.CONNECTED,
    ]
    assert panel.delays == [1, 2, 4]
    assert deleted == []
    assert panel.controller.state.zone("1") is zone
    assert len(panel.controller.panel.db.get_zones()) == 2
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2
    assert all("came back empty" in w for w in warnings)
    await panel.stop()
    assert set(panel.sent) <= CONNECT_COMMANDS


async def test_b3_an_empty_sync_leaves_the_stored_rows_alone(monkeypatch) -> None:
    """The tables themselves are not cleared either."""
    panel = FakePanel(monkeypatch)
    await panel.connect()

    for empty in EMPTY_SYNCS:
        with pytest.raises(QolsysMqttError):
            await panel.controller.panel.load_database(empty.get("fulldbdata"))
        assert len(panel.controller.panel.db.get_zones()) == 2
    panel.controller.panel.db.load_db(None)
    assert len(panel.controller.panel.db.get_zones()) == 2
    await panel.stop()


async def test_b3_an_empty_first_sync_fails_a_run_without_reconnect(monkeypatch) -> None:
    """The config flow (reconnect=False) gets the connection error it already handles."""
    panel = FakePanel(monkeypatch, [{}])
    with pytest.raises(QolsysMqttError):
        await panel.controller.run_forever(reconnect=False, run_once=True)
    assert panel.controller.controller_state is ControllerState.STOPPED


async def test_a_sync_that_cannot_be_read_reconnects(monkeypatch, caplog) -> None:
    """The sync answer is a panel message too: a broken one is not the end."""
    broken = {"fulldbdata": [{"uri": SENSOR_URI, "resultSet": ["4711-secret"]}]}
    panel = FakePanel(monkeypatch, [GOOD, broken, GOOD])
    await panel.connect()

    panel.fail(aiomqtt.MqttError("dropped"))
    await _reconnected(panel, 3)

    assert panel.zone_status("1") == "Closed"
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "AttributeError" in warnings[0]
    assert "4711-secret" not in caplog.text
    await panel.stop()


async def test_c1_a_library_mqtt_error_reconnects(monkeypatch) -> None:
    panel = FakePanel(monkeypatch)
    await panel.connect()
    seen = _states(panel)

    panel.fail(QolsysMqttError("Failed to publish MQTT command"))
    await _reconnected(panel, 2)

    assert seen[0] is ControllerState.RECONNECTING
    assert panel.delays == [1]
    panel.send(sensor_update("2", "Open"))
    await panel.until(lambda: panel.zone_status("2") == "Open")
    await panel.stop()
    assert set(panel.sent) <= CONNECT_COMMANDS


async def test_c1_a_publish_failure_with_a_waiting_command_reconnects(monkeypatch) -> None:
    """The real way there: the publish fails and hands the waiting command its error."""
    panel = FakePanel(monkeypatch)

    def fail_first_pair_request(event: str) -> None:
        if event == "pair_status_request" and len(panel.connections) == 1:
            raise aiomqtt.MqttError("publish failed")

    panel.on_publish = fail_first_pair_request
    await panel.start()
    await _reconnected(panel, 2)

    assert panel.delays == [1]
    await panel.stop()


async def test_c1_without_reconnect_the_error_is_raised(monkeypatch) -> None:
    panel = FakePanel(monkeypatch)
    await panel.start(reconnect=False)
    await panel.until(
        lambda: panel.controller.controller_state is ControllerState.CONNECTED
    )
    panel.fail(QolsysMqttError("gone"))
    assert panel.task is not None
    with pytest.raises(QolsysMqttError):
        await asyncio.wait_for(panel.task, 2)


async def test_c2_primary_disconnect_is_logged_and_changes_nothing(monkeypatch, caplog) -> None:
    panel = FakePanel(monkeypatch)
    await panel.connect()
    seen = _states(panel)
    caplog.clear()

    panel.send({"eventName": "primaryDisconnect"})
    panel.send(sensor_update("1", "Open"))
    await panel.until(lambda: panel.zone_status("1") == "Open")

    assert seen == []
    assert panel.controller.controller_state is ControllerState.CONNECTED
    assert len(panel.connections) == 1
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "announced a disconnect" in warnings[0]
    await panel.stop()
