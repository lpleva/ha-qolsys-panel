"""The local copy of the panel's tables.

Upstream qolsys-controller 1.18.0 (521b46b), written our way: B1 an insert for a row
that exists updates the received columns, an update never adds a row; B2 rows without
an id are kept, an update with nothing known is skipped, selection arguments follow
the "?", partition ids may have several digits; B4 an inserted QUICK_EXIT_STATE is
read. B3 (the empty sync) is in test_vendor_reconnect.py.
"""

import logging
from typing import Any
from unittest.mock import MagicMock

from fake_panel import ALARMED_URI, SENSOR_URI, STATE_URI
import pytest

from custom_components.qolsys_panel.vendor.qolsys_controller.database.db import QolsysDB
from custom_components.qolsys_panel.vendor.qolsys_controller.enum_qolsys import (
    PartitionAlarmState,
    PartitionQuickExitState,
)
from custom_components.qolsys_panel.vendor.qolsys_controller.panel import QolsysPanel
from custom_components.qolsys_panel.vendor.qolsys_controller.partition import QolsysPartition


@pytest.fixture
def db() -> QolsysDB:
    """A database with one zone."""
    database = QolsysDB()
    database.table_sensor.insert(
        {"_id": "1", "zoneid": "1", "sensorname": "Front Door", "sensorstatus": "Closed"}
    )
    return database


def test_b1_insert_for_an_existing_row_updates_the_received_columns(db: QolsysDB) -> None:
    db.table_sensor.insert({"_id": "1", "zoneid": "1", "sensorstatus": "Open"})

    zones = db.get_zones()
    assert len(zones) == 1
    assert zones[0]["sensorstatus"] == "Open"
    assert zones[0]["sensorname"] == "Front Door"


def test_b1_insert_matches_an_id_sent_as_a_number(db: QolsysDB) -> None:
    db.table_sensor.insert({"_id": 1, "sensorstatus": "Open"})  # type: ignore[dict-item]
    assert [z["sensorstatus"] for z in db.get_zones()] == ["Open"]


def test_b1_insert_with_only_the_id_changes_nothing(db: QolsysDB) -> None:
    before = db.get_zones()
    db.table_sensor.insert({"_id": "1"})
    assert db.get_zones() == before


def test_b1_a_new_row_still_gets_empty_strings_for_what_was_not_sent(db: QolsysDB) -> None:
    db.table_sensor.insert({"_id": "2", "zoneid": "2"})
    assert db.get_zones()[1]["sensorname"] == ""


def test_b1_a_live_insert_reaches_the_zone() -> None:
    """Through the message parser: the zone object shows the inserted status."""
    controller = MagicMock()
    parser = QolsysPanel(controller)
    row = {"_id": "1", "zoneid": "1", "sensorname": "Front Door", "sensorstatus": "Closed"}
    parser.db.table_sensor.insert(row)

    parser.parse_iq2meid_message(
        {
            "eventName": "dbChanged",
            "dbOperation": "insert",
            "uri": SENSOR_URI,
            "contentValues": {"_id": "1", "zoneid": "1", "sensorstatus": "Open"},
        }
    )

    (zones,) = controller.state.sync_zones_data.call_args.args
    assert [(z.sensorname, z.sensorstatus.value) for z in zones] == [("Front Door", "Open")]
    controller.enqueue_mqtt_command.assert_not_called()


def test_b1_an_update_never_adds_a_row(db: QolsysDB) -> None:
    db.table_sensor.update("zoneid=?", ["9"], {"zoneid": "9", "sensorstatus": "Open"})
    assert [z["zoneid"] for z in db.get_zones()] == ["1"]


@pytest.mark.parametrize("missing", [{}, {"_id": ""}, {"_id": None}])
def test_b2_rows_without_an_id_are_all_kept(missing: dict[str, Any]) -> None:
    db = QolsysDB()
    for zone in ("1", "2", "3"):
        db.table_sensor.insert({**missing, "zoneid": zone})
    assert [z["zoneid"] for z in db.get_zones()] == ["1", "2", "3"]


def test_b2_an_id_of_zero_is_an_id() -> None:
    db = QolsysDB()
    for name in ("first", "second"):
        db.table_sensor.insert({"_id": 0, "zoneid": "1", "sensorname": name})  # type: ignore[dict-item]
    assert [z["sensorname"] for z in db.get_zones()] == ["second"]


def test_b2_a_zone_without_an_id_reads_an_empty_id() -> None:
    parser = QolsysPanel(MagicMock())
    parser.db.table_sensor.insert({"zoneid": "1", "sensorstatus": "Closed"})
    assert parser.get_zones_from_db()[0].id == ""


@pytest.mark.parametrize("values", [{}, None, {"brand_new_column": "x"}])
def test_b2_an_update_with_no_known_column_is_skipped(db: QolsysDB, caplog, values) -> None:
    before = db.get_zones()
    db.table_sensor.update("zoneid=?", ["1"], values)
    assert db.get_zones() == before
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


@pytest.mark.parametrize("arguments", [["1"], "[1]", [], None])
def test_b2_arguments_without_a_placeholder_are_ignored(db: QolsysDB, caplog, arguments) -> None:
    db.table_sensor.update("zoneid='1'", arguments, {"sensorstatus": "Open"})
    assert db.get_zones()[0]["sensorstatus"] == "Open"

    db.table_sensor.delete("zoneid='1'", arguments)
    assert db.get_zones() == []
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


@pytest.mark.parametrize("arguments", [["1"], "[1]"])
def test_b2_arguments_with_a_placeholder_are_used(db: QolsysDB, arguments) -> None:
    """Both firmware spellings still work."""
    db.table_sensor.insert({"_id": "2", "zoneid": "2", "sensorstatus": "Closed"})
    db.table_sensor.update("zoneid=?", arguments, {"sensorstatus": "Open"})
    assert [z["sensorstatus"] for z in db.get_zones()] == ["Open", "Closed"]


@pytest.mark.parametrize("partition_id", ["0", "10", "123"])
def test_b2_partition_ids_of_any_length_read_their_alarms(partition_id: str) -> None:
    db = QolsysDB()
    db.table_alarmedsensor.insert({"_id": "1", "partition_id": partition_id, "sgroup": "fire"})
    db.table_alarmedsensor.insert({"_id": "2", "partition_id": "7", "sgroup": "police"})
    assert db.get_alarm_type(partition_id) == ["fire"]


def test_b2_the_alarm_table_uri_is_the_one_the_panel_sends() -> None:
    table = QolsysDB().get_table(ALARMED_URI)
    assert table is not None and table.table == "alarmedsensor"


def _quick_exit(operation: str, value: str, extra: str) -> tuple[QolsysPartition, MagicMock]:
    controller = MagicMock()
    parser = QolsysPanel(controller)
    partition = QolsysPartition(
        controller,
        {"partition_id": "0", "name": "House", "devices": ""},
        {"SYSTEM_STATUS": "ARM-STAY"},
        PartitionAlarmState.NONE,
        [],
        PartitionQuickExitState.NONE,
    )
    controller.state.partition.return_value = partition
    parser.parse_iq2meid_message(
        {
            "eventName": "dbChanged",
            "dbOperation": operation,
            "uri": STATE_URI,
            "selection": "name=?",
            "selectionArgs": ["QUICK_EXIT_STATE"],
            "contentValues": {
                "_id": "5",
                "partition_id": "0",
                "name": "QUICK_EXIT_STATE",
                "value": value,
                "extraparams": extra,
            },
        }
    )
    controller.enqueue_mqtt_command.assert_not_called()
    return partition, controller


@pytest.mark.parametrize("operation", ["update", "insert"])
def test_b4_quick_exit_reads_the_same_inserted_or_updated(operation: str) -> None:
    partition, _ = _quick_exit(
        operation, "Started", '{"delayPageTime": "120", "stateChangeTime": 1766000000000}'
    )
    assert partition.quick_exit_state is PartitionQuickExitState.STARTED
    assert partition.quick_exit_delay == 120
    assert partition.quick_exit_start_time == 1766000000000


@pytest.mark.parametrize("operation", ["update", "insert"])
def test_b4_an_unknown_quick_exit_state_logs_and_changes_nothing(operation: str, caplog) -> None:
    partition, _ = _quick_exit(operation, "Paused", "not json")
    assert partition.quick_exit_state is PartitionQuickExitState.NONE
    assert "Invalid quick_exit_state: Paused" in caplog.text
