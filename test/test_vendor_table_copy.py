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


def _message(parser: QolsysPanel, operation: str, uri: str, **fields: Any) -> None:
    parser.parse_iq2meid_message(
        {"eventName": "dbChanged", "dbOperation": operation, "uri": uri, **fields}
    )


def test_n2_rows_without_an_id_are_bounded_to_the_newest_500() -> None:
    db = QolsysDB()
    db.table_history.insert({"_id": "1", "opr": "kept"})
    for number in range(520):
        db.table_history.insert({"opr": str(number)})
    rows = db.cursor.execute("SELECT _id, opr FROM history ORDER BY rowid").fetchall()
    assert rows[0] == ("1", "kept")
    assert [opr for _id, opr in rows[1:]] == [str(n) for n in range(20, 520)]


@pytest.mark.parametrize("missing", [{}, {"_id": ""}])
def test_n2_weather_without_an_id_shows_what_it_did_before(missing: dict[str, str]) -> None:
    """The forecast keeps one row without an id, the first, as in every earlier release."""
    parser = QolsysPanel(MagicMock())
    weather = parser.db.table_weather
    weather.insert({"_id": "1", "day_of_week": "Mon"})
    weather.insert({**missing, "day_of_week": "Tue"})
    weather.insert({**missing, "day_of_week": "Wed"})
    assert [f.day_of_week for f in parser.get_weather_from_db().forecasts] == ["Tue", "Mon"]


@pytest.mark.parametrize("new_id", [{}, {"_id": "8"}, {"_id": "2"}])
def test_n3_the_newest_insert_for_a_zone_wins(new_id: dict[str, str]) -> None:
    """Without the row's id, or with another one, the same zone takes the newer status."""
    controller = MagicMock()
    parser = QolsysPanel(controller)
    smoke = {
        "zoneid": "1",
        "sensorstatus": "Closed",
        "sensortype": "SmokeDetector",
        "sensorgroup": "reportingsafety",
    }
    parser.db.table_sensor.insert({"_id": "1", **smoke})
    # A duplicate the panel itself sent in the sync
    parser.db.cursor.execute(
        "INSERT INTO sensor (_id, zoneid, sensorstatus) VALUES ('2', '1', 'Closed')"
    )

    _message(
        parser,
        "insert",
        SENSOR_URI,
        contentValues={**new_id, "zoneid": "1", "sensorstatus": "Open"},
    )

    (zones,) = controller.state.sync_zones_data.call_args.args
    assert {z.sensorstatus.value for z in zones} == {"Open"}
    assert zones[0].is_safety()


def test_n3_a_row_that_gets_a_new_id_answers_to_it(db: QolsysDB) -> None:
    """A later update or delete by the new id finds the row."""
    db.table_sensor.insert({"_id": "8", "zoneid": "1", "sensorstatus": "Open"})
    db.table_sensor.update("_id=?", ["8"], {"sensorstatus": "Closed"})
    assert [(z["_id"], z["sensorstatus"]) for z in db.get_zones()] == [("8", "Closed")]


def test_n3_a_cleared_alarm_stays_cleared_after_a_resync() -> None:
    controller = MagicMock()
    parser = QolsysPanel(controller)
    parser.db.table_partition.insert({"_id": "1", "partition_id": "0", "name": "House"})
    for value in ("Alarm", "None"):
        _message(
            parser,
            "insert",
            STATE_URI,
            contentValues={"partition_id": "0", "name": "ALARM_STATE", "value": value},
        )

    _message(parser, "delete", ALARMED_URI, selection="_id=?", selectionArgs=["1"])

    (partitions,) = controller.state.sync_partitions_data.call_args.args
    assert [p.alarm_state for p in partitions] == [PartitionAlarmState.NONE]


@pytest.mark.parametrize("name", ["ALARM_STATE", "OTHER"])
def test_n3_the_same_name_on_another_partition_is_another_row(name: str) -> None:
    db = QolsysDB()
    for partition in ("0", "1"):
        db.table_state.insert({"partition_id": partition, "name": name, "value": partition})
    assert [db.get_state_partition(name, p) for p in ("0", "1")] == ["0", "1"]


def test_n4_an_unreadable_sync_leaves_every_table_as_it_was(db: QolsysDB) -> None:
    db.table_state.insert({"_id": "1", "partition_id": "0", "name": "X", "value": "old"})
    before = db.get_zones()
    with pytest.raises(AttributeError):
        db.load_db(
            [
                {"uri": SENSOR_URI, "resultSet": [{"_id": "5", "zoneid": "5"}]},
                {"uri": STATE_URI, "resultSet": ["not a row"]},
            ]
        )
    assert db.get_zones() == before
    assert db.get_state_partition("X", "0") == "old"
    # The database still takes changes afterwards
    db.table_sensor.update("zoneid=?", ["1"], {"sensorstatus": "Open"})
    assert db.get_zones()[0]["sensorstatus"] == "Open"


def test_n4_a_table_sent_as_null_loads_as_empty(db: QolsysDB) -> None:
    db.load_db([{"uri": STATE_URI, "resultSet": None}, {"uri": SENSOR_URI, "resultSet": [{"zoneid": "2"}]}])
    assert [z["zoneid"] for z in db.get_zones()] == ["2"]


def test_n5_a_failed_insert_names_the_columns_never_the_values(db: QolsysDB, caplog) -> None:
    db.table_sensor.insert({"zoneid": "4711", "sensorname": ["4711-secret"]})  # type: ignore[dict-item]
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "columns received: ['zoneid', 'sensorname']" in errors[0]
    assert "4711" not in caplog.text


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


@pytest.mark.parametrize("operation", ["insert", "merge", "update", "delete"])
def test_a_failed_write_leaves_no_transaction_open(db: QolsysDB, operation: str) -> None:
    """An open one would hold up whatever touches the database next."""
    before = db.get_zones()
    nested: Any = ["nested"]
    if operation == "insert":
        db.table_sensor.insert({"_id": "5", "zoneid": "5", "sensorname": nested})
    elif operation == "merge":
        db.table_sensor.insert({"zoneid": "1", "sensorname": nested})
    elif operation == "update":
        db.table_sensor.update("zoneid=?", ["1", "2"], {"sensorstatus": "Open"})
    else:
        db.table_sensor.delete("zoneid=?", ["1", "2"])
    assert not db.db.in_transaction
    assert db.get_zones() == before
