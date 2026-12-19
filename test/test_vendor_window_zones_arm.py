"""Window sensors in the panel's chime-only groups arm like any other open zone (Lukas, 2026-12-18).

Lukas, 2026-12-18, after Home Assistant refused to arm because the master bathroom
window was open: "in any case it should override it but then tell us after the fact".
The house's PG9303 window sensors (zones 21-32) sit in the panel's Local Safety
Sensor group (localsafety), which only chimes. The four non-life-safety "safety"
groups (localsafety, safetymotion, reportingsafety, delayedreportingsafety) left
SafetyZoneSensorGroup, so an open zone in one of them no longer stops an arm: a
window or door contact is bypassable and goes out in bypass_zoneid_set (the panel's
Auto Bypass skips it), and anything else goes out as before with the "not ready"
warning. Smoke, CO and water still refuse (audit L1), by group and, as a fork
belt-and-braces addition, by detector type, so a smoke detector filed under one of
the four groups still refuses. Home Assistant tells the phones after the fact
(Leo's automation notify_armed_with_window_open).

Every case is a real QolsysZone from a panel row through the real arm(), with the
MQTT command class patched so nothing can be sent.
"""

import json
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.qolsys_panel.vendor.qolsys_controller.commands.panel import (
    PanelCommands,
)
from custom_components.qolsys_panel.vendor.qolsys_controller.enum_qolsys import (
    PartitionArmingType,
)
from custom_components.qolsys_panel.vendor.qolsys_controller.errors import (
    QolsysZoneBypassError,
)
from custom_components.qolsys_panel.vendor.qolsys_controller.zone import QolsysZone

SEND = "custom_components.qolsys_panel.vendor.qolsys_controller.commands.panel.MQTTCommand_Panel"
PANEL_LOGGER = "custom_components.qolsys_panel.vendor.qolsys_controller.commands.panel"

SOFT_GROUPS = ["localsafety", "safetymotion", "reportingsafety", "delayedreportingsafety"]
MODES = [PartitionArmingType.ARM_STAY, PartitionArmingType.ARM_AWAY, PartitionArmingType.ARM_NIGHT]


def _zone(*, zone_id: str, sensortype: str, sensorgroup: str, status: str) -> QolsysZone:
    return QolsysZone(
        {
            "zoneid": zone_id,
            "sensorname": f"Zone {zone_id}",
            "sensorstatus": status,
            "sensorgroup": sensorgroup,
            "sensortype": sensortype,
            "partition_id": "1",
        },
        MagicMock(),
    )


def _window(status: str = "Open", group: str = "localsafety") -> QolsysZone:
    """Zone 32 as the live panel has it (2026-12-18 diagnostics): Door_Window, localsafety."""
    return _zone(zone_id="32", sensortype="Door_Window", sensorgroup=group, status=status)


@pytest.fixture
def commands() -> PanelCommands:
    controller = MagicMock()
    controller.state.zones = []
    controller.settings.check_user_code_on_arm = False
    controller.settings.random_mac = "00:11:22:33:44:55"
    controller.panel.AUTO_BYPASS = "true"
    return PanelCommands(controller)


def _sent(send: MagicMock) -> dict:
    (request,) = send.return_value.append_ipc_request.call_args.args
    return json.loads(request[0]["dataValue"])


# --- Rule 1': an open window in a chime-only group arms, every mode ------------


@pytest.mark.parametrize("mode", MODES, ids=lambda m: m.name)
async def test_an_open_localsafety_window_arms_and_is_bypassed(
    commands: PanelCommands, mode: PartitionArmingType
) -> None:
    """The live case (master bathroom window, zone 32, open): the arm goes out, the window in the bypass set."""
    commands._controller.state.zones = [_window()]

    with patch(SEND) as send:
        send.return_value.send_command = AsyncMock(return_value={"ok": "true"})
        response = await commands.arm("1", mode)

    assert response == {"ok": "true"}
    sent = _sent(send)
    assert sent["operation_name"] == mode.value
    assert sent["bypass_zoneid_set"] == "[32]"


@pytest.mark.parametrize("group", SOFT_GROUPS)
async def test_an_open_window_in_any_of_the_four_groups_arms(commands: PanelCommands, group: str) -> None:
    """Each of the four non-life-safety groups: not a safety zone, bypassable as a contact, arms."""
    window = _window(group=group)
    assert window.is_safety() is False
    assert window.is_bypassable() is True
    commands._controller.state.zones = [window]

    with patch(SEND) as send:
        send.return_value.send_command = AsyncMock(return_value={"ok": "true"})
        await commands.arm("1", PartitionArmingType.ARM_AWAY)

    assert _sent(send)["bypass_zoneid_set"] == "[32]"


async def test_two_open_windows_both_go_in_the_bypass_set(commands: PanelCommands) -> None:
    commands._controller.state.zones = [
        _window(),
        _zone(zone_id="28", sensortype="Door_Window", sensorgroup="localsafety", status="Open"),
        _zone(zone_id="21", sensortype="Door_Window", sensorgroup="localsafety", status="Closed"),
    ]

    with patch(SEND) as send:
        send.return_value.send_command = AsyncMock(return_value={"ok": "true"})
        await commands.arm("1", PartitionArmingType.ARM_STAY)

    assert _sent(send)["bypass_zoneid_set"] == "[32,28]"


async def test_an_open_safetymotion_sensor_arms_with_the_not_ready_warning(
    commands: PanelCommands, caplog: pytest.LogCaptureFixture
) -> None:
    """A motion sensor in safetymotion is not bypassable: it goes out like any other not-ready zone, logged."""
    motion = _zone(zone_id="9", sensortype="Motion", sensorgroup="safetymotion", status="Open")
    commands._controller.state.zones = [motion]

    with patch(SEND) as send, caplog.at_level(logging.WARNING, logger=PANEL_LOGGER):
        send.return_value.send_command = AsyncMock(return_value={"ok": "true"})
        await commands.arm("1", PartitionArmingType.ARM_AWAY)

    assert _sent(send)["bypass_zoneid_set"] == "[]"
    assert [r.getMessage() for r in caplog.records] == [
        "MQTT Panel Client - Arming with zones not ready that cannot be bypassed: ['9']"
    ]


async def test_an_open_window_with_auto_bypass_off_is_refused_as_any_open_door_is(
    commands: PanelCommands,
) -> None:
    """Unchanged rule for bypassable zones: Auto Bypass off refuses, nothing sent (the house has it on)."""
    commands._controller.panel.AUTO_BYPASS = "false"
    commands._controller.state.zones = [_window()]

    with patch(SEND) as send, pytest.raises(QolsysZoneBypassError) as err:
        await commands.arm("1", PartitionArmingType.ARM_AWAY)

    send.assert_not_called()
    assert err.value.zones == ["32"]


# --- Rule 2: smoke, CO and water still refuse --------------------------------


@pytest.mark.parametrize(
    ("zone_id", "sensortype", "sensorgroup"),
    [
        ("17", "SmokeDetector", "smoke_heat"),
        ("12", "CODetector", "co"),
        ("13", "Water", "WaterSensor"),
        ("14", "Water", "Water_Non_Reporting"),
        ("15", "High Temperature", "High_Temp_Non_Reporting"),
    ],
)
async def test_a_hard_zone_open_with_a_window_open_refuses_naming_only_the_hard_zone(
    commands: PanelCommands, zone_id: str, sensortype: str, sensorgroup: str
) -> None:
    """Smoke (or CO, water, high temperature) plus an open window: refused, nothing sent, and the
    refusal is about the life-safety zone only (the window would have been bypassed)."""
    commands._controller.state.zones = [
        _window(),
        _zone(zone_id=zone_id, sensortype=sensortype, sensorgroup=sensorgroup, status="Open"),
    ]

    with patch(SEND) as send, pytest.raises(QolsysZoneBypassError) as err:
        await commands.arm("1", PartitionArmingType.ARM_STAY)

    send.assert_not_called()
    assert err.value.zones == [zone_id]


@pytest.mark.parametrize("group", SOFT_GROUPS)
@pytest.mark.parametrize("sensortype", ["Smoke_M", "SmokeDetector", "Heat", "CODetector", "Water", "High Temperature"])
async def test_a_life_safety_detector_filed_in_a_chime_group_still_refuses(
    commands: PanelCommands, group: str, sensortype: str
) -> None:
    """A smoke, heat, CO, water or high-temperature detector counts as safety by its type, whatever
    group an installer put it in, so dropping the four groups cannot let a tripped one through."""
    detector = _zone(zone_id="7", sensortype=sensortype, sensorgroup=group, status="Open")
    assert detector.is_safety() is True
    assert detector.is_bypassable() is False
    commands._controller.state.zones = [detector]

    with patch(SEND) as send, pytest.raises(QolsysZoneBypassError) as err:
        await commands.arm("1", PartitionArmingType.ARM_AWAY)

    send.assert_not_called()
    assert err.value.zones == ["7"]
