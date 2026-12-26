"""An open smoke detector refuses an arm whatever the panel's messages leave out.

The path that matters end to end: a live message or a sync the library can only partly
read, then a resync, then the real arm() with its safety-zone guard (audit L1). Upstream
qolsys-controller 1.18.0 (521b46b) and 1.17.0 (0936006), written our way.
"""

import copy
import logging
from typing import Any

import aiomqtt
from fake_panel import CONNECT_COMMANDS, DATABASE, SENSOR_URI, FakePanel, sensor_update
import pytest

from custom_components.qolsys_panel.vendor.qolsys_controller.enum_qolsys import (
    ControllerState,
    PartitionArmingType,
)
from custom_components.qolsys_panel.vendor.qolsys_controller.errors import (
    QolsysMqttError,
    QolsysZoneBypassError,
)

SMOKE = "9"
SMOKE_ROW = {
    "_id": SMOKE,
    "zoneid": SMOKE,
    "partition_id": "0",
    "sensorname": "Hall Smoke",
    "sensorstatus": "Open",
    "sensortype": "SmokeDetector",
    # Not one of the safety groups: only the type makes this zone a safety zone
    "sensorgroup": "reportingsafety",
}


def _sync(**smoke: Any) -> dict[str, Any]:
    """A sync answer with the two doors and the smoke detector."""
    database = copy.deepcopy(DATABASE)
    for table in database:
        if table["uri"] == SENSOR_URI:
            table["resultSet"].append({**SMOKE_ROW, **smoke})
    return {"fulldbdata": database}


def _without_zones(sensors: list[Any] | None) -> dict[str, Any]:
    """A sync answer whose other tables have rows; sensors None leaves the table out."""
    database = [t for t in copy.deepcopy(DATABASE) if t["uri"] != SENSOR_URI]
    if sensors is not None:
        database.append({"uri": SENSOR_URI, "resultSet": sensors})
    return {"fulldbdata": database}


async def _assert_arm_is_refused(panel: FakePanel) -> None:
    with pytest.raises(QolsysZoneBypassError) as err:
        await panel.controller.commands.panel.arm("0", PartitionArmingType.ARM_AWAY)
    assert err.value.zones == [SMOKE]
    assert set(panel.sent) <= CONNECT_COMMANDS


async def _reconnect(panel: FakePanel, connections: int) -> None:
    panel.fail(aiomqtt.MqttError("dropped"))
    await panel.until(
        lambda: len(panel.connections) == connections
        and panel.controller.controller_state is ControllerState.CONNECTED
    )


async def _resync(panel: FakePanel, how: str) -> None:
    """Make every zone be rebuilt from the stored table, the three ways it happens."""
    if how == "reconnect":
        await _reconnect(panel, 2)
        return
    message: dict[str, Any]
    if how == "insert":
        message = {"contentValues": {"_id": "3", "zoneid": "3", "partition_id": "0"}}
    else:
        message = {"selection": "zoneid=?", "selectionArgs": ["2"]}
    panel.send({"eventName": "dbChanged", "dbOperation": how, "uri": SENSOR_URI, **message})
    await panel.until(lambda: len(panel.controller.state.zones) == (4 if how == "insert" else 2))


@pytest.mark.parametrize("word", ["Brand New Type", "Unknown", ""])
@pytest.mark.parametrize("how", ["insert", "delete", "reconnect"])
@pytest.mark.parametrize("field", ["sensortype", "sensorstatus"])
async def test_an_unreadable_word_never_clears_an_open_smoke_detector(
    monkeypatch, field: str, how: str, word: str
) -> None:
    """The stored row holds the unreadable word; the rebuilt zone must not take it."""
    panel = FakePanel(monkeypatch, [_sync(), _sync(**{field: word})])
    await panel.connect()
    await _assert_arm_is_refused(panel)

    message = sensor_update(SMOKE, "Open")
    message["contentValues"][field] = word
    panel.send(message)
    await panel.settle()
    await _assert_arm_is_refused(panel)

    await _resync(panel, how)

    zone = panel.controller.state.zone(SMOKE)
    assert zone is not None
    assert zone.sensortype.value == "SmokeDetector"
    await _assert_arm_is_refused(panel)
    await panel.stop()


async def test_a_known_type_still_replaces_a_known_type(monkeypatch) -> None:
    panel = FakePanel(monkeypatch, [_sync(sensortype="Unknown")])
    await panel.connect()
    zone = panel.controller.state.zone(SMOKE)
    assert zone is not None
    for word in ("SmokeDetector", "Heat"):
        message = sensor_update(SMOKE, "Open")
        message["contentValues"]["sensortype"] = word
        panel.send(message)
        await panel.settle()
        assert zone.sensortype.value == word
    await panel.stop()


@pytest.mark.parametrize("sensors", [None, [], [{}], [{"zoneid": ""}]])
async def test_a_sync_without_zones_keeps_them_and_reconnects(
    monkeypatch, caplog, sensors: list[Any] | None
) -> None:
    """Other tables have rows, the sensor table does not: the zones are not gone."""
    panel = FakePanel(monkeypatch, [_sync(), _without_zones(sensors), _sync()])
    await panel.connect()
    zone = panel.controller.state.zone(SMOKE)
    caplog.clear()

    await _reconnect(panel, 3)

    assert panel.delays == [1, 2]
    assert panel.controller.state.zone(SMOKE) is zone
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "no zones" in warnings[0]
    await _assert_arm_is_refused(panel)
    await panel.stop()


async def test_a_sync_without_zones_leaves_the_smoke_detector_in_the_arm_guard(monkeypatch) -> None:
    """While the connection is still failing, the stored zone is there and refuses the arm."""
    panel = FakePanel(monkeypatch, [_sync()])
    await panel.connect()
    with pytest.raises(QolsysMqttError):
        await panel.controller.panel.load_database(_without_zones([])["fulldbdata"])
    assert len(panel.controller.panel.db.get_zones()) == 3
    await _assert_arm_is_refused(panel)
    await panel.stop()


async def test_a_house_without_zones_still_connects(monkeypatch) -> None:
    """Nothing stored, nothing in the answer: a first setup with no sensors is fine."""
    panel = FakePanel(monkeypatch, [_without_zones([])])
    await panel.connect()
    assert panel.delays == []
    assert panel.controller.state.zones == []
    await panel.stop()
