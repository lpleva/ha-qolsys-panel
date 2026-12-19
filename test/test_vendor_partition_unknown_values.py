"""Unknown partition values from the panel, and a partition built while in alarm.

Upstream qolsys-controller 1.13.4 (4c966d2) and 1.14.0 (2198cd2), written our way:
R1 a partition whose data already carries alarm types (the panel is in alarm when
Home Assistant connects or reconnects) builds and sends one update; R2 an unknown
SYSTEM_STATUS or ALARM_STATE in the update and insert paths falls back to
UNKNOWN; R3 unknown values in the partition load fall back (alarm type to EMPTY,
alarm state and quick exit state to UNKNOWN). R4: none of it sends anything to
the panel.
"""

import logging
from unittest.mock import MagicMock, patch

import pytest

from custom_components.qolsys_panel.vendor.qolsys_controller.enum_qolsys import (
    PartitionAlarmState,
    PartitionAlarmType,
    PartitionQuickExitState,
    PartitionSystemStatus,
    QolsysNotification,
)
from custom_components.qolsys_panel.vendor.qolsys_controller.panel import QolsysPanel
from custom_components.qolsys_panel.vendor.qolsys_controller.partition import QolsysPartition

PANEL_LOGGER = "custom_components.qolsys_panel.vendor.qolsys_controller.panel"
PARTITION_LOGGER = "custom_components.qolsys_panel.vendor.qolsys_controller.partition"

STATE_URI = "content://com.qolsys.qolsysprovider.QolsysProvider/state"
SETTINGS_URI = "content://com.qolsys.qolsysprovider.QolsysProvider/qolsyssettings"
ALARMED_URI = "content://com.qolsys.qolsysprovider.AlarmedSensorProvider/alarmedsensor"

PARTITION = {"partition_id": "0", "name": "partition1", "devices": ""}
SETTINGS = {
    "SYSTEM_STATUS": "ARM-AWAY",
    "SYSTEM_STATUS_CHANGED_TIME": "1766000000000",
    "EXIT_SOUNDS": "ON",
    "ENTRY_DELAYS": "ON",
}


def _assert_nothing_sent(controller: MagicMock) -> None:
    """R4: handling panel input never sends a command to the panel."""
    assert controller.commands.mock_calls == []
    controller.enqueue_mqtt_command.assert_not_called()


def _partition(controller: MagicMock, **overrides) -> QolsysPartition:
    args = {
        "alarm_state": PartitionAlarmState.NONE,
        "alarm_type_array": [],
        "quick_exit_state": PartitionQuickExitState.NONE,
    }
    args.update(overrides)
    return QolsysPartition(controller, dict(PARTITION), dict(SETTINGS), **args)


def _panel(partition: QolsysPartition | None = None) -> tuple[QolsysPanel, MagicMock]:
    controller = MagicMock()
    controller.state.partition.return_value = partition
    panel = QolsysPanel(controller)
    db = MagicMock()
    db.table_state.uri = STATE_URI
    db.table_qolsyssettings.uri = SETTINGS_URI
    db.table_alarmedsensor.uri = ALARMED_URI
    panel._db = db
    return panel, controller


def _message(operation: str, uri: str, name: str, value: str) -> dict:
    values = {"partition_id": "0", "name": name, "value": value}
    return {"eventName": "dbChanged", "dbOperation": operation, "uri": uri, "contentValues": values}


def _errors(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


# R1 -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "alarm_types",
    [
        [PartitionAlarmType.POLICE_EMERGENCY],
        [PartitionAlarmType.SMOKE_HEAT, PartitionAlarmType.ENTRY_EXIT_NORMAL_DELAY],
        [PartitionAlarmType.EMPTY],
    ],
)
def test_partition_built_in_alarm_sends_one_update(alarm_types) -> None:
    """A partition already in alarm when HA connects builds without raising, one update."""
    controller = MagicMock()
    sent: list = []
    with patch.object(QolsysPartition, "notify", lambda self, event: sent.append(event)):
        partition = _partition(
            controller, alarm_state=PartitionAlarmState.ALARM, alarm_type_array=alarm_types
        )

    assert len(sent) == 1
    assert sent[0].type == QolsysNotification.PARTITION_UPDATE
    assert sent[0].data["state"]["alarm_array"] == [t.name.lower() for t in partition.alarm_type_array]
    assert sent[0].data["state"]["quick_exit_state"] == "None"
    assert partition.alarm_type_array
    _assert_nothing_sent(controller)


def test_partition_built_without_alarm_sends_nothing() -> None:
    """No alarm types, no update at construction (unchanged)."""
    sent: list = []
    with patch.object(QolsysPartition, "notify", lambda self, event: sent.append(event)):
        _partition(MagicMock())
    assert sent == []


# R2 -------------------------------------------------------------------------


@pytest.mark.parametrize("operation", ["update", "insert"])
def test_unknown_system_status_falls_back_to_unknown(operation, caplog) -> None:
    controller = MagicMock()
    partition = _partition(controller)
    panel, panel_controller = _panel(partition)

    with caplog.at_level(logging.DEBUG):
        panel.parse_iq2meid_message(_message(operation, SETTINGS_URI, "SYSTEM_STATUS", "ARM-SOMETHING-NEW"))

    assert partition.system_status == PartitionSystemStatus.UNKNOWN
    errors = _errors(caplog)
    assert len(errors) == 1
    assert "ARM-SOMETHING-NEW" in errors[0]
    assert errors[0].startswith("Partition0 - unknown SYSTEM_STATUS")
    _assert_nothing_sent(controller)
    _assert_nothing_sent(panel_controller)


@pytest.mark.parametrize("operation", ["update", "insert"])
def test_unknown_alarm_state_falls_back_to_unknown(operation, caplog) -> None:
    controller = MagicMock()
    partition = _partition(controller)
    panel, panel_controller = _panel(partition)

    with caplog.at_level(logging.DEBUG):
        panel.parse_iq2meid_message(_message(operation, STATE_URI, "ALARM_STATE", "Panicking"))

    assert partition.alarm_state == PartitionAlarmState.UNKNOWN
    errors = _errors(caplog)
    assert len(errors) == 1
    assert "Panicking" in errors[0]
    assert errors[0].startswith("Partition0 - unknown ALARM_STATE")
    _assert_nothing_sent(controller)
    _assert_nothing_sent(panel_controller)


@pytest.mark.parametrize("operation", ["update", "insert"])
def test_known_values_still_apply(operation, caplog) -> None:
    """The fallback leaves a known value alone."""
    partition = _partition(MagicMock())
    panel, _controller = _panel(partition)

    with caplog.at_level(logging.DEBUG):
        panel.parse_iq2meid_message(_message(operation, SETTINGS_URI, "SYSTEM_STATUS", "ARM-STAY"))
        panel.parse_iq2meid_message(_message(operation, STATE_URI, "ALARM_STATE", "Alarm"))

    assert partition.system_status == PartitionSystemStatus.ARM_STAY
    assert partition.alarm_state == PartitionAlarmState.ALARM
    assert _errors(caplog) == []


# R3 -------------------------------------------------------------------------


def _loading_panel(alarm_types: list[str], alarm_state: str, quick_exit: str, status: str = "ARM-AWAY"):
    panel, controller = _panel()
    db = panel._db
    db.get_partitions.return_value = [dict(PARTITION)]
    settings = dict(SETTINGS, SYSTEM_STATUS=status)
    db.get_setting_partition.side_effect = lambda name, _pid: settings.get(name)
    db.get_alarm_type.return_value = alarm_types
    states = {"ALARM_STATE": alarm_state, "QUICK_EXIT_STATE": quick_exit}
    db.get_state_partition.side_effect = lambda name, _pid: states.get(name)
    return panel, controller


def test_load_falls_back_on_unknown_values(caplog) -> None:
    panel, controller = _loading_panel(["brandnewgroup"], "Panicking", "Halfway")

    with caplog.at_level(logging.DEBUG):
        partitions = panel.get_partitions_from_db()

    assert len(partitions) == 1
    partition = partitions[0]
    # EMPTY is mapped to Police Emergency by append_alarm_type, as on the insert path.
    assert partition.alarm_type_array == [PartitionAlarmType.POLICE_EMERGENCY]
    assert partition.alarm_state == PartitionAlarmState.UNKNOWN
    assert partition.quick_exit_state == PartitionQuickExitState.UNKNOWN
    errors = _errors(caplog)
    assert len(errors) == 3
    assert any("brandnewgroup" in e for e in errors)
    assert any("Panicking" in e for e in errors)
    assert any("Halfway" in e for e in errors)
    assert all(e.startswith("Partition0 - unknown ") for e in errors)
    _assert_nothing_sent(controller)


def test_load_unknown_system_status_falls_back(caplog) -> None:
    """The partition's own constructor no longer raises on an unknown SYSTEM_STATUS."""
    panel, controller = _loading_panel([], "None", "None", status="ARM-SOMETHING-NEW")

    with caplog.at_level(logging.DEBUG):
        partitions = panel.get_partitions_from_db()

    assert partitions[0].system_status == PartitionSystemStatus.UNKNOWN
    errors = _errors(caplog)
    assert len(errors) == 1
    assert "ARM-SOMETHING-NEW" in errors[0]
    assert errors[0].startswith("Partition0 - unknown SYSTEM_STATUS")
    _assert_nothing_sent(controller)


def test_load_in_alarm_with_known_values(caplog) -> None:
    """R1 through the load: a panel in alarm at connect gives a partition in alarm."""
    panel, controller = _loading_panel(["smoke_heat"], "Alarm", "None")

    with caplog.at_level(logging.DEBUG):
        partitions = panel.get_partitions_from_db()

    partition = partitions[0]
    assert partition.alarm_type_array == [PartitionAlarmType.FIRE_EMERGENCY]
    assert partition.alarm_state == PartitionAlarmState.ALARM
    assert partition.quick_exit_state == PartitionQuickExitState.NONE
    assert _errors(caplog) == []
    _assert_nothing_sent(controller)
