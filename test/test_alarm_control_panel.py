"""Tests for the Qolsys Panel alarm control panel."""

import asyncio
from collections.abc import Generator
from datetime import timedelta
import json
import logging
import time
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock, call, patch

from conftest import PANEL_MAC
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.qolsys_panel.alarm_control_panel import (
    PartitionAlarmControlPanel,
    async_setup_entry,
)
from custom_components.qolsys_panel.const import (
    DEFAULT_DISARM_CODE_REQUIRED,
    DOMAIN,
    OPTION_DISARM_CODE,
)
from custom_components.qolsys_panel.vendor.qolsys_controller.enum_qolsys import (
    ControllerState,
    PartitionAlarmState,
    PartitionArmingType,
    PartitionSystemStatus,
    ZoneStatus,
)
from custom_components.qolsys_panel.vendor.qolsys_controller.errors import (
    QolsysOperationTimeoutError,
    QolsysUserCodeError,
    QolsysZoneBypassError,
)
from custom_components.qolsys_panel.vendor.qolsys_controller.zone import QolsysZone
from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelState,
    CodeFormat,
)
from homeassistant.const import Platform
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

UID = PANEL_MAC


@pytest.fixture
def controller() -> MagicMock:
    """A controller mock with one partition."""
    c = MagicMock()
    partition = MagicMock()
    partition.id = "1"
    c.state.partitions = [partition]
    return c


def _panel(controller: MagicMock) -> PartitionAlarmControlPanel:
    """Build the alarm entity with awaitable partition commands."""
    entity = PartitionAlarmControlPanel(controller, "1", UID)
    entity._partition.arm = AsyncMock()
    entity._partition.disarm = AsyncMock()
    return entity


async def test_async_setup_entry_creates_entities(
    hass: HomeAssistant, controller: MagicMock
) -> None:
    """Setup builds one alarm control panel per partition."""
    config_entry = MagicMock()
    config_entry.runtime_data = controller
    config_entry.unique_id = UID
    add_entities = MagicMock()

    await async_setup_entry(hass, config_entry, add_entities)

    add_entities.assert_called_once()
    entities = add_entities.call_args.args[0]
    assert len(entities) == 1
    assert isinstance(entities[0], PartitionAlarmControlPanel)


@pytest.mark.parametrize(
    ("alarm_state", "system_status", "expected"),
    [
        (
            PartitionAlarmState.ALARM,
            PartitionSystemStatus.ARM_AWAY,
            AlarmControlPanelState.TRIGGERED,
        ),
        (
            PartitionAlarmState.NONE,
            PartitionSystemStatus.DISARM,
            AlarmControlPanelState.DISARMED,
        ),
        (
            PartitionAlarmState.NONE,
            PartitionSystemStatus.ARM_AWAY_EXIT_DELAY,
            AlarmControlPanelState.ARMING,
        ),
        (
            PartitionAlarmState.NONE,
            PartitionSystemStatus.ARM_STAY_EXIT_DELAY,
            AlarmControlPanelState.ARMING,
        ),
        (
            PartitionAlarmState.NONE,
            PartitionSystemStatus.ARM_NIGHT_EXIT_DELAY,
            AlarmControlPanelState.ARMING,
        ),
        (
            PartitionAlarmState.NONE,
            PartitionSystemStatus.ARM_STAY,
            AlarmControlPanelState.ARMED_HOME,
        ),
        (
            PartitionAlarmState.NONE,
            PartitionSystemStatus.ARM_AWAY,
            AlarmControlPanelState.ARMED_AWAY,
        ),
        (
            PartitionAlarmState.NONE,
            PartitionSystemStatus.ARM_NIGHT,
            AlarmControlPanelState.ARMED_NIGHT,
        ),
        (PartitionAlarmState.NONE, PartitionSystemStatus.UNKNOWN, None),
    ],
)
def test_alarm_state(
    controller: MagicMock, alarm_state, system_status, expected
) -> None:
    """The alarm state maps the partition alarm/system status."""
    entity = _panel(controller)
    entity._partition.alarm_state = alarm_state
    entity._partition.system_status = system_status
    assert entity.alarm_state == expected


@pytest.mark.parametrize("required", [True, False])
def test_code_required_when_arming(controller: MagicMock, required: bool) -> None:
    """When disarmed, the arm code option drives code requirement/format."""
    entity = _panel(controller)
    entity._partition.system_status = PartitionSystemStatus.DISARM
    entity._partition.alarm_state = PartitionAlarmState.NONE
    controller.settings.check_user_code_on_arm = required

    assert entity.code_arm_required is required
    assert entity.code_format == (CodeFormat.NUMBER if required else None)


@pytest.mark.parametrize("required", [True, False])
def test_code_required_when_disarming(controller: MagicMock, required: bool) -> None:
    """When armed, the disarm code option drives code requirement/format."""
    entity = _panel(controller)
    entity._partition.system_status = PartitionSystemStatus.ARM_AWAY
    entity._partition.alarm_state = PartitionAlarmState.NONE
    controller.settings.check_user_code_on_disarm = required

    assert entity.code_arm_required is required
    assert entity.code_format == (CodeFormat.NUMBER if required else None)


async def test_disarm(controller: MagicMock) -> None:
    """Disarm forwards the code to the partition."""
    entity = _panel(controller)
    await entity.async_alarm_disarm("1234")
    cast(AsyncMock, entity._partition.disarm).assert_awaited_once_with(user_code="1234")


def test_disarm_requires_a_code_by_default() -> None:
    """A fresh install must not offer a one-click disarm (audit C1)."""
    assert DEFAULT_DISARM_CODE_REQUIRED is True


async def test_disarm_without_code_is_rejected(controller: MagicMock) -> None:
    """With the code check on, an empty code never reaches the panel (audit C1)."""
    entity = _panel(controller)
    controller.settings.check_user_code_on_disarm = True

    with pytest.raises(HomeAssistantError):
        await entity.async_alarm_disarm(None)

    cast(AsyncMock, entity._partition.disarm).assert_not_awaited()


async def test_disarm_with_unknown_code_is_rejected(controller: MagicMock) -> None:
    """An unknown code is refused by the integration, not by the panel (audit C1)."""
    entity = _panel(controller)
    controller.settings.check_user_code_on_disarm = True
    controller.panel.check_user = MagicMock(return_value=-1)

    with pytest.raises(HomeAssistantError):
        await entity.async_alarm_disarm("9999")

    controller.panel.check_user.assert_called_once_with("9999")
    cast(AsyncMock, entity._partition.disarm).assert_not_awaited()


async def test_disarm_with_valid_code_is_sent(controller: MagicMock) -> None:
    """A code the panel database knows is forwarded (audit C1)."""
    entity = _panel(controller)
    controller.settings.check_user_code_on_disarm = True
    controller.panel.check_user = MagicMock(return_value=2)

    await entity.async_alarm_disarm("1234")

    cast(AsyncMock, entity._partition.disarm).assert_awaited_once_with(user_code="1234")


async def test_arm_without_code_is_rejected_when_required(
    controller: MagicMock,
) -> None:
    """Arming with the code option on also validates before sending (audit C1)."""
    entity = _panel(controller)
    controller.settings.check_user_code_on_arm = True

    with pytest.raises(HomeAssistantError):
        await entity.async_alarm_arm_away(None)

    cast(AsyncMock, entity._partition.arm).assert_not_awaited()


@pytest.mark.parametrize(
    "error",
    [QolsysUserCodeError(), QolsysOperationTimeoutError(), RuntimeError("boom")],
)
async def test_disarm_errors(controller: MagicMock, error: Exception) -> None:
    """Disarm failures surface as HomeAssistantError."""
    entity = _panel(controller)
    cast(AsyncMock, entity._partition.disarm).side_effect = error
    with pytest.raises(HomeAssistantError):
        await entity.async_alarm_disarm("1234")


@pytest.mark.parametrize(
    ("method", "arm_mode"),
    [
        ("async_alarm_arm_home", PartitionArmingType.ARM_STAY),
        ("async_alarm_arm_away", PartitionArmingType.ARM_AWAY),
        ("async_alarm_arm_night", PartitionArmingType.ARM_NIGHT),
    ],
)
async def test_arm(controller: MagicMock, method: str, arm_mode) -> None:
    """Each arm method forwards the right arming mode and code."""
    entity = _panel(controller)
    await getattr(entity, method)("1234")
    cast(AsyncMock, entity._partition.arm).assert_awaited_once_with(
        arm_mode, user_code="1234"
    )


@pytest.mark.parametrize(
    "error",
    [
        QolsysUserCodeError(),
        QolsysOperationTimeoutError(),
        QolsysZoneBypassError(["1"]),
        RuntimeError("boom"),
    ],
)
async def test_arm_errors(controller: MagicMock, error: Exception) -> None:
    """Arm failures surface as HomeAssistantError."""
    entity = _panel(controller)
    cast(AsyncMock, entity._partition.arm).side_effect = error
    with pytest.raises(HomeAssistantError):
        await entity.async_alarm_arm_away("1234")


COMPONENT = Path("custom_components/qolsys_panel")
ARM_BLOCKED_KEYS = ("arm_blocked_safety_zones", "arm_blocked_open_zones")


def _rendered(key: str, placeholders: dict[str, str]) -> list[str]:
    """The sentence a user sees for a translated error, English then French."""
    texts = []
    for name in ("translations/en.json", "translations/fr-CA.json"):
        data = json.loads((COMPONENT / name).read_text(encoding="utf-8"))
        texts.append(data["exceptions"][key]["message"].format(**placeholders))
    return texts


def _assert_no_way_around(texts: list[str]) -> None:
    """A refusal never tells the user how to arm anyway."""
    for text in texts:
        lowered = text.lower()
        assert "force" not in lowered
        assert "forc" not in lowered  # forcer / forcé
        assert "anyway" not in lowered
        assert "quand même" not in lowered


def _zone(name: str, *, safety: bool, status: ZoneStatus = ZoneStatus.OPEN) -> MagicMock:
    """A zone as state.zone() returns it."""
    zone = MagicMock()
    zone.sensorname = name
    zone.sensorstatus = status
    zone.is_safety.return_value = safety
    return zone


@pytest.mark.parametrize(
    ("method", "action"),
    [("async_alarm_arm_away", "arm away"), ("async_alarm_arm_home", "arm home")],
)
async def test_arm_refused_by_a_tripped_safety_zone_names_it(
    controller: MagicMock, method: str, action: str
) -> None:
    """The L1 refusal names the tripped safety zone and says to clear it first.

    The library raises QolsysZoneBypassError with zone ids; the user sees the
    zone's name, that it cannot be bypassed, and no hint to arm anyway.
    """
    entity = _panel(controller)
    controller.state.zone.side_effect = {"4": _zone("Hallway Smoke", safety=True)}.get
    cast(AsyncMock, entity._partition.arm).side_effect = QolsysZoneBypassError(["4"])

    with pytest.raises(HomeAssistantError) as raised:
        await getattr(entity, method)("1234")

    assert raised.value.translation_key == "arm_blocked_safety_zones"
    assert raised.value.translation_placeholders == {
        "action": action,
        "zones": "Hallway Smoke (open)",
    }
    english, french = _rendered(
        "arm_blocked_safety_zones", raised.value.translation_placeholders
    )
    assert f"Could not {action}" in english
    assert "Hallway Smoke (open)" in english
    assert "cannot be bypassed; clear them first" in english
    assert "Hallway Smoke (open)" in french
    assert "ne peuvent pas être contournées" in french
    _assert_no_way_around([english, french])


async def test_arm_refused_by_open_zones_names_them(controller: MagicMock) -> None:
    """The Auto Bypass refusal lists every blocking zone by name and status."""
    entity = _panel(controller)
    controller.state.zone.side_effect = {
        "2": _zone("Front Door", safety=False),
        "7": _zone("Garage Window", safety=False, status=ZoneStatus.TAMPERED),
    }.get
    cast(AsyncMock, entity._partition.arm).side_effect = QolsysZoneBypassError(
        ["2", "7"]
    )

    with pytest.raises(HomeAssistantError) as raised:
        await entity.async_alarm_arm_away("1234")

    assert raised.value.translation_key == "arm_blocked_open_zones"
    assert raised.value.translation_placeholders == {
        "action": "arm away",
        "zones": "Front Door (open), Garage Window (tampered)",
    }
    texts = _rendered("arm_blocked_open_zones", raised.value.translation_placeholders)
    for text in texts:
        assert "Front Door (open), Garage Window (tampered)" in text
        # Bypass is a panel setting, not something the message steers towards.
        assert "bypass" not in text.lower()
        assert "contourn" not in text.lower()
    _assert_no_way_around(texts)


async def test_arm_refused_by_an_unknown_zone_falls_back_to_its_id(
    controller: MagicMock,
) -> None:
    """A zone id the state no longer holds is still reported, as its id."""
    entity = _panel(controller)
    controller.state.zone.return_value = None
    cast(AsyncMock, entity._partition.arm).side_effect = QolsysZoneBypassError(["9"])

    with pytest.raises(HomeAssistantError) as raised:
        await entity.async_alarm_arm_night("1234")

    assert raised.value.translation_key == "arm_blocked_open_zones"
    assert raised.value.translation_placeholders == {
        "action": "arm night",
        "zones": "zone 9",
    }


@pytest.mark.parametrize("key", ARM_BLOCKED_KEYS)
def test_arm_refusal_templates_never_suggest_forcing(key: str) -> None:
    """The raw templates, in both languages, carry no force-arm wording."""
    _assert_no_way_around(_rendered(key, {"action": "arm away", "zones": "Zone"}))


# --- Translated arm/disarm errors (our part of upstream 89ed4dd) -------------
#
# Only the three errors that were still plain English move to translation
# keys. The invalid-code and open/safety-zone refusals keep this fork's own
# keys and wording, and nothing different is sent to the panel.

ACTION_FOR_METHOD = {
    "async_alarm_arm_home": (PartitionArmingType.ARM_STAY, "arm home"),
    "async_alarm_arm_away": (PartitionArmingType.ARM_AWAY, "arm away"),
    "async_alarm_arm_night": (PartitionArmingType.ARM_NIGHT, "arm night"),
}


async def test_disarm_timeout_is_a_translated_error(controller: MagicMock) -> None:
    """A panel that does not answer a disarm raises operation_timeout."""
    entity = _panel(controller)
    controller.settings.check_user_code_on_disarm = False
    cast(AsyncMock, entity._partition.disarm).side_effect = QolsysOperationTimeoutError()

    with pytest.raises(HomeAssistantError) as raised:
        await entity.async_alarm_disarm("1234")

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "operation_timeout"
    assert raised.value.translation_placeholders == {"action": "disarm"}
    cast(AsyncMock, entity._partition.disarm).assert_awaited_once_with(user_code="1234")


@pytest.mark.parametrize("method", sorted(ACTION_FOR_METHOD))
async def test_arm_timeout_is_a_translated_error(
    controller: MagicMock, method: str
) -> None:
    """A panel that does not answer an arm raises operation_timeout, per mode."""
    arm_mode, action = ACTION_FOR_METHOD[method]
    entity = _panel(controller)
    controller.settings.check_user_code_on_arm = False
    cast(AsyncMock, entity._partition.arm).side_effect = QolsysOperationTimeoutError()

    with pytest.raises(HomeAssistantError) as raised:
        await getattr(entity, method)("1234")

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "operation_timeout"
    assert raised.value.translation_placeholders == {"action": action}
    cast(AsyncMock, entity._partition.arm).assert_awaited_once_with(
        arm_mode, user_code="1234"
    )


@pytest.mark.parametrize("method", sorted(ACTION_FOR_METHOD))
async def test_arm_failure_is_a_translated_error(
    controller: MagicMock, method: str
) -> None:
    """Any other arm failure raises arm_failed, naming the mode."""
    arm_mode, action = ACTION_FOR_METHOD[method]
    entity = _panel(controller)
    controller.settings.check_user_code_on_arm = False
    cast(AsyncMock, entity._partition.arm).side_effect = RuntimeError("boom")

    with pytest.raises(HomeAssistantError) as raised:
        await getattr(entity, method)("1234")

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "arm_failed"
    assert raised.value.translation_placeholders == {"action": action}
    cast(AsyncMock, entity._partition.arm).assert_awaited_once_with(
        arm_mode, user_code="1234"
    )


async def test_disarm_failure_is_a_translated_error(controller: MagicMock) -> None:
    """Any other disarm failure raises disarm_failed."""
    entity = _panel(controller)
    controller.settings.check_user_code_on_disarm = False
    cast(AsyncMock, entity._partition.disarm).side_effect = RuntimeError("boom")

    with pytest.raises(HomeAssistantError) as raised:
        await entity.async_alarm_disarm("1234")

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == "disarm_failed"
    cast(AsyncMock, entity._partition.disarm).assert_awaited_once_with(user_code="1234")


@pytest.mark.parametrize(
    ("method", "action"),
    [("async_alarm_disarm", "disarm")]
    + [(m, a) for m, (_, a) in sorted(ACTION_FOR_METHOD.items())],
)
async def test_panel_rejected_code_keeps_our_user_code_invalid_error(
    controller: MagicMock, method: str, action: str
) -> None:
    """A code the panel itself rejects still raises our user_code_invalid.

    Upstream 89ed4dd's invalid_user_code key is not taken.
    """
    entity = _panel(controller)
    controller.settings.check_user_code_on_arm = False
    controller.settings.check_user_code_on_disarm = False
    target = "disarm" if method == "async_alarm_disarm" else "arm"
    cast(AsyncMock, getattr(entity._partition, target)).side_effect = (
        QolsysUserCodeError()
    )

    with pytest.raises(HomeAssistantError) as raised:
        await getattr(entity, method)("1234")

    assert raised.value.translation_key == "user_code_invalid"
    assert raised.value.translation_placeholders == {"action": action}


# The English wording of our own refusals, pinned: upstream's invalid-code and
# open-zone messages (with their Force Arm hint) must not replace them.
OUR_REFUSALS = {
    "user_code_required": "Enter your user code to {action}.",
    "user_code_invalid": (
        "That user code is not valid. Check it and try to {action} again."
    ),
    "arm_blocked_safety_zones": (
        "Could not {action}, these safety zones are not clear: {zones}. Smoke, "
        "CO and water zones cannot be bypassed; clear them first, then try to "
        "{action} again."
    ),
    "arm_blocked_open_zones": (
        "Could not {action}, these zones are not ready: {zones}. Close or fix "
        "them, then try to {action} again."
    ),
}


@pytest.mark.parametrize(("key", "message"), sorted(OUR_REFUSALS.items()))
def test_our_refusal_wording_is_unchanged(key: str, message: str) -> None:
    """strings.json and en.json keep this fork's refusal messages word for word."""
    for name in ("strings.json", "translations/en.json"):
        data = json.loads((COMPONENT / name).read_text(encoding="utf-8"))
        assert data["exceptions"][key]["message"] == message


def test_upstream_alarm_keys_are_not_added() -> None:
    """Upstream's invalid_user_code and zones_require_bypass keys stay out."""
    for name in ("strings.json", "translations/en.json", "translations/fr-CA.json"):
        exceptions = json.loads((COMPONENT / name).read_text(encoding="utf-8"))[
            "exceptions"
        ]
        assert "invalid_user_code" not in exceptions
        assert "zones_require_bypass" not in exceptions
        assert "missing_unique_id" not in exceptions


@pytest.mark.parametrize(
    ("key", "placeholders"),
    [
        ("operation_timeout", {"action": "arm away"}),
        ("arm_failed", {"action": "arm away"}),
        ("disarm_failed", {}),
    ],
)
def test_new_alarm_messages_render_in_every_language(
    key: str, placeholders: dict[str, str]
) -> None:
    """Each new key exists in strings.json, en and fr-CA, formats, and hints at no force."""
    strings = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
    assert key in strings["exceptions"]
    texts = _rendered(key, placeholders)
    assert all(texts)
    _assert_no_way_around(texts)


async def test_setup_without_unique_id_raises_value_error(
    hass: HomeAssistant, controller: MagicMock
) -> None:
    """A forwarded platform reports a bad entry with ValueError (review N5).

    ConfigEntryNotReady from a forwarded platform is not retried by Home
    Assistant, it is logged as a mistake.
    """
    config_entry = MagicMock()
    config_entry.runtime_data = controller
    config_entry.unique_id = None

    with pytest.raises(ValueError):
        await async_setup_entry(hass, config_entry, MagicMock())


async def test_arm_refused_by_a_real_smoke_heat_zone_reads_as_a_safety_zone(
    controller: MagicMock,
) -> None:
    """A real zone in the smoke_heat group (fork, 2026-10-31) gets the safety sentence, by name.

    The wording path sorts zones with the real is_safety(), so the test uses a
    real QolsysZone rather than a mock answering True: the point is that the
    group the panel files smoke detectors under now counts.
    """
    smoke = QolsysZone(
        {
            "zoneid": "11",
            "sensorname": "Upstairs Smoke",
            "sensorstatus": "Open",
            "sensorgroup": "smoke_heat",
            "sensortype": "SmokeDetector",
            "partition_id": "1",
        },
        MagicMock(),
    )
    entity = _panel(controller)
    controller.state.zone.side_effect = {"11": smoke}.get
    cast(AsyncMock, entity._partition.arm).side_effect = QolsysZoneBypassError(["11"])

    with pytest.raises(HomeAssistantError) as raised:
        await entity.async_alarm_arm_away("1234")

    assert raised.value.translation_key == "arm_blocked_safety_zones"
    assert raised.value.translation_placeholders == {
        "action": "arm away",
        "zones": "Upstairs Smoke (open)",
    }
    english, french = _rendered("arm_blocked_safety_zones", raised.value.translation_placeholders)
    assert "Upstairs Smoke (open)" in english
    assert "Upstairs Smoke (open)" in french
    _assert_no_way_around([english, french])


# --- Disarm without a code for one named automation (fork, 2026-12-12) --------
#
# Lukas's morning auto-disarm: one automation, named in the integration's
# options, may disarm without a code, and only while the alarm is armed Stay or in
# an entry delay that started from Stay. These tests run the real automation
# component against the real alarm entity (the controller is a mock), because the
# check keys on how Home Assistant runs an automation: the run's context, as
# announced by its automation_triggered event.

OPTION_DISARM_AUTOMATION = "option_disarm_automation"
OPTION_DISARM_AUTOMATION_ID = "option_disarm_automation_id"
RULE_ID = "morning_auto_disarm"
AUTOMATION = "automation.morning_auto_disarm"
OTHER_AUTOMATION = "automation.another_rule"
FRONT_LOCK = "lock.front_door_lock"
KITCHEN_LOCK = "lock.kitchen_door_lock"


def _rule(
    alias: str,
    lock: str | list[str],
    *,
    first_wait: int = 2,
    retry_wait: int = 10,
) -> dict:
    """An automation shaped like the morning rule: wait, disarm, wait, disarm again."""
    disarm = {
        "action": "alarm_control_panel.alarm_disarm",
        "target": {"entity_id": "{{ alarm }}"},
        "continue_on_error": True,
    }
    return {
        "id": alias,
        "alias": alias,
        "mode": "single",
        "max_exceeded": "silent",
        "triggers": [{"trigger": "state", "entity_id": lock, "to": "unlocked"}],
        "actions": [
            {"variables": {"alarm": "{{ states.alarm_control_panel | map(attribute='entity_id') | first }}"}},
            {"delay": {"seconds": first_wait}},
            disarm,
            {"delay": {"seconds": retry_wait}},
            disarm,
        ],
    }


@pytest.fixture
def panel_controller(mock_async_zeroconf: MagicMock) -> Generator[MagicMock]:
    """A controller mock with one partition, armed Stay, behind the real entry setup."""
    controller = MagicMock()
    controller.run_forever = AsyncMock()
    controller.wait_until_connected = AsyncMock()
    controller.stop = AsyncMock()
    controller.controller_state = ControllerState.CONNECTED
    controller.panel.HARDWARE_VERSION = "IQ Panel 4"
    controller.panel.users = [MagicMock()]
    controller.panel.users_file_malformed_rows = 0
    controller.panel.check_user = MagicMock(return_value=-1)
    partition = MagicMock()
    partition.id = "1"
    partition.name = "home"
    partition.system_status = PartitionSystemStatus.ARM_STAY
    partition.alarm_state = PartitionAlarmState.NONE
    partition.disarm = AsyncMock()
    partition.arm = AsyncMock()
    controller.state.partitions = [partition]
    controller.state.partition.return_value = partition
    with (
        patch(
            "custom_components.qolsys_panel.qolsys_controller",
            return_value=controller,
        ),
        patch(
            "custom_components.qolsys_panel.get_local_ip",
            return_value="192.168.1.2",
        ),
        patch(
            "custom_components.qolsys_panel.PLATFORMS",
            [Platform.ALARM_CONTROL_PANEL],
        ),
    ):
        yield controller


async def _setup(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    *,
    option: str | None = AUTOMATION,
    rules: list[dict] | None = None,
    option_id: str | None = RULE_ID,
) -> str:
    """Set up the alarm with the disarm code on, the option, and the automations."""
    options = {OPTION_DISARM_CODE: True}
    if option is not None:
        options[OPTION_DISARM_AUTOMATION] = option
        if option_id is not None:
            options[OPTION_DISARM_AUTOMATION_ID] = option_id
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    hass.states.async_set(FRONT_LOCK, "locked")
    hass.states.async_set(KITCHEN_LOCK, "locked")
    if rules is None:
        rules = [_rule("morning_auto_disarm", [FRONT_LOCK, KITCHEN_LOCK])]
    assert await async_setup_component(hass, "automation", {"automation": rules})
    await hass.async_block_till_done()
    alarms = hass.states.async_entity_ids("alarm_control_panel")
    assert len(alarms) == 1
    return alarms[0]


async def _settle() -> None:
    """Let the event loop run what is ready.

    Not hass.async_block_till_done(): it waits for the automation run itself,
    which sits in a delay that only the frozen clock can end.
    """
    for _ in range(50):
        await asyncio.sleep(0)


async def _advance(hass: HomeAssistant, freezer, seconds: float) -> None:
    """Move the clock forward one second at a time, running what falls due."""
    for _ in range(int(seconds)):
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await _settle()


async def _unlock(hass: HomeAssistant, lock: str = FRONT_LOCK) -> None:
    hass.states.async_set(lock, "unlocked")
    await _settle()


async def _relock(hass: HomeAssistant, lock: str = FRONT_LOCK) -> None:
    hass.states.async_set(lock, "locked")
    await _settle()


def _disarms(controller: MagicMock) -> AsyncMock:
    return cast(AsyncMock, controller.state.partitions[0].disarm)


async def test_disarm_without_code_from_named_automation_run(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """F2: a run of the named automation, started by its trigger, disarms Stay without a code."""
    await _setup(hass, mock_config_entry)

    await _unlock(hass)
    await _advance(hass, freezer, 3)

    _disarms(panel_controller).assert_awaited_once_with(user_code="", skip_user_code=True)


async def test_disarm_without_code_refused_when_option_empty(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """F1/F3: with the option empty, the same run is refused with user_code_required."""
    alarm = await _setup(hass, mock_config_entry, option=None)

    await _unlock(hass)
    await _advance(hass, freezer, 3)
    _disarms(panel_controller).assert_not_awaited()

    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            "alarm_control_panel", "alarm_disarm", {"entity_id": alarm}, blocking=True
        )
    assert raised.value.translation_key == "user_code_required"
    _disarms(panel_controller).assert_not_awaited()


async def test_disarm_without_code_refused_from_other_context(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    hass_admin_user,
    freezer,
) -> None:
    """F3: a dashboard tap (a user's context) and another automation's run are refused.

    Ends with the named automation's own run, which is accepted, so the refusals
    above are the check at work and not a missing feature.
    """
    alarm = await _setup(
        hass,
        mock_config_entry,
        rules=[
            _rule("morning_auto_disarm", FRONT_LOCK),
            _rule("another_rule", KITCHEN_LOCK),
        ],
    )

    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            "alarm_control_panel",
            "alarm_disarm",
            {"entity_id": alarm},
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )
    assert raised.value.translation_key == "user_code_required"

    await _unlock(hass, KITCHEN_LOCK)
    await _advance(hass, freezer, 15)
    _disarms(panel_controller).assert_not_awaited()

    await _unlock(hass, FRONT_LOCK)
    await _advance(hass, freezer, 3)
    _disarms(panel_controller).assert_awaited_once_with(user_code="", skip_user_code=True)


async def test_disarm_without_code_refused_when_automation_off_or_missing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """F2: the named automation turned off mid-run (actions left running) is refused."""
    await _setup(hass, mock_config_entry)

    await _unlock(hass)
    await hass.services.async_call(
        "automation",
        "turn_off",
        {"entity_id": AUTOMATION, "stop_actions": False},
        blocking=True,
    )
    assert hass.states.get(AUTOMATION).state == "off"
    await _advance(hass, freezer, 15)
    _disarms(panel_controller).assert_not_awaited()

    # Back on, the next run is accepted.
    await _relock(hass)
    await hass.services.async_call(
        "automation", "turn_on", {"entity_id": AUTOMATION}, blocking=True
    )
    await _unlock(hass)
    await _advance(hass, freezer, 3)
    _disarms(panel_controller).assert_awaited_once_with(user_code="", skip_user_code=True)


async def test_disarm_without_code_refused_when_named_automation_is_missing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """Edge case 12: the option names an automation that was renamed or deleted."""
    await _setup(
        hass, mock_config_entry, option="automation.renamed_away", option_id="renamed_away"
    )

    await _unlock(hass)
    await _advance(hass, freezer, 15)

    _disarms(panel_controller).assert_not_awaited()


@pytest.mark.parametrize(
    ("system_status", "alarm_state"),
    [
        (PartitionSystemStatus.ARM_AWAY, PartitionAlarmState.NONE),
        (PartitionSystemStatus.ARM_NIGHT, PartitionAlarmState.NONE),
        (PartitionSystemStatus.ARM_STAY, PartitionAlarmState.ALARM),
        (PartitionSystemStatus.ARM_AWAY, PartitionAlarmState.ALARM),
        (PartitionSystemStatus.ARM_STAY_EXIT_DELAY, PartitionAlarmState.NONE),
        (PartitionSystemStatus.ARM_AWAY_EXIT_DELAY, PartitionAlarmState.NONE),
        (PartitionSystemStatus.UNKNOWN, PartitionAlarmState.NONE),
        (PartitionSystemStatus.ARM_STAY, PartitionAlarmState.UNKNOWN),
    ],
)
async def test_disarm_without_code_refused_when_armed_away_or_night(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
    system_status: PartitionSystemStatus,
    alarm_state: PartitionAlarmState,
) -> None:
    """F5: Away, Night, a triggered alarm, an exit delay or an unknown state: refused.

    Then the partition goes to armed Stay and the next run is accepted.
    """
    partition = panel_controller.state.partitions[0]
    partition.system_status = system_status
    partition.alarm_state = alarm_state
    await _setup(hass, mock_config_entry)

    await _unlock(hass)
    await _advance(hass, freezer, 15)
    _disarms(panel_controller).assert_not_awaited()

    partition.system_status = PartitionSystemStatus.ARM_STAY
    partition.alarm_state = PartitionAlarmState.NONE
    await _relock(hass)
    await _unlock(hass)
    await _advance(hass, freezer, 3)
    _disarms(panel_controller).assert_awaited_once_with(user_code="", skip_user_code=True)


async def test_disarm_without_code_allowed_in_entry_delay_from_stay(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """F2 / edge case 1: the door opened first, the entry delay runs from Stay: accepted."""
    partition = panel_controller.state.partitions[0]
    alarm = await _setup(hass, mock_config_entry)

    await _unlock(hass)
    partition.alarm_state = PartitionAlarmState.DELAY
    await _advance(hass, freezer, 1)
    assert hass.states.get(alarm).state == "armed_home"  # not rewritten by the mock
    await _advance(hass, freezer, 2)

    _disarms(panel_controller).assert_awaited_once_with(user_code="", skip_user_code=True)


async def test_disarm_without_code_refused_in_entry_delay_from_away(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """F5: an entry delay whose system status is Arm Away is refused, Stay accepted after."""
    partition = panel_controller.state.partitions[0]
    partition.system_status = PartitionSystemStatus.ARM_AWAY
    partition.alarm_state = PartitionAlarmState.DELAY
    await _setup(hass, mock_config_entry)

    await _unlock(hass)
    await _advance(hass, freezer, 15)
    _disarms(panel_controller).assert_not_awaited()

    partition.system_status = PartitionSystemStatus.ARM_STAY
    await _relock(hass)
    await _unlock(hass)
    await _advance(hass, freezer, 3)
    _disarms(panel_controller).assert_awaited_once_with(user_code="", skip_user_code=True)


async def test_disarm_without_code_refused_from_manual_trigger_run(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    hass_admin_user,
    freezer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Review fix 2: a run started by Run or automation.trigger (no trigger) is refused.

    automation.trigger skips the conditions and gives the run a fresh context of
    the named automation, so only the missing trigger tells it apart. The lock
    run afterwards is accepted.
    """
    await _setup(hass, mock_config_entry)

    for skip_condition in (True, False):
        await hass.services.async_call(
            "automation",
            "trigger",
            {"entity_id": AUTOMATION, "skip_condition": skip_condition},
            blocking=False,  # blocking would wait out the run's delays
            context=Context(user_id=hass_admin_user.id),
        )
        await _settle()
        await _advance(hass, freezer, 15)
    _disarms(panel_controller).assert_not_awaited()
    assert "started by hand" in caplog.text

    await _unlock(hass)
    await _advance(hass, freezer, 3)
    _disarms(panel_controller).assert_awaited_once_with(user_code="", skip_user_code=True)


async def test_retry_12s_later_same_run_accepted(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """Review fix 3: the retry about 12 s into the run is still that run's call.

    Home Assistant forgets an entity's context after 5 s; the check must not.
    """
    _disarms(panel_controller).side_effect = [QolsysOperationTimeoutError(), None]
    await _setup(hass, mock_config_entry)

    await _unlock(hass)
    await _advance(hass, freezer, 3)
    assert _disarms(panel_controller).await_count == 1
    await _advance(hass, freezer, 11)

    assert _disarms(panel_controller).await_args_list == [
        call(user_code="", skip_user_code=True),
        call(user_code="", skip_user_code=True),
    ]


async def test_second_trigger_dropped_mid_run_retry_still_accepted(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """Review fix 3: a second door mid-run is dropped (mode single); the retry still lands."""
    _disarms(panel_controller).side_effect = [QolsysOperationTimeoutError(), None]
    await _setup(hass, mock_config_entry)

    await _unlock(hass, FRONT_LOCK)
    await _advance(hass, freezer, 4)
    await _unlock(hass, KITCHEN_LOCK)
    await _advance(hass, freezer, 10)

    assert _disarms(panel_controller).await_count == 2


async def test_disarm_without_code_refused_when_run_started_over_2_minutes_ago(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """A run counts for 120 s (my call): a disarm sent later than that is refused."""
    await _setup(
        hass,
        mock_config_entry,
        rules=[_rule("morning_auto_disarm", FRONT_LOCK, first_wait=125, retry_wait=1)],
    )

    await _unlock(hass)
    await _advance(hass, freezer, 128)

    _disarms(panel_controller).assert_not_awaited()


async def test_disarm_with_code_unchanged_when_option_set(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
) -> None:
    """F4: with the option set, a right code disarms and a wrong one is refused."""
    alarm = await _setup(hass, mock_config_entry)
    panel_controller.panel.check_user = MagicMock(side_effect=lambda c: 2 if c == "1234" else -1)

    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            "alarm_control_panel",
            "alarm_disarm",
            {"entity_id": alarm, "code": "9999"},
            blocking=True,
        )
    assert raised.value.translation_key == "user_code_invalid"
    _disarms(panel_controller).assert_not_awaited()

    await hass.services.async_call(
        "alarm_control_panel",
        "alarm_disarm",
        {"entity_id": alarm, "code": "1234"},
        blocking=True,
    )
    _disarms(panel_controller).assert_awaited_once_with(user_code="1234")


async def test_code_format_unchanged_with_option_set(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
) -> None:
    """F7: the dashboard and the app still show the keypad and need the code."""
    alarm = await _setup(hass, mock_config_entry)

    state = hass.states.get(alarm)
    assert state.state == "armed_home"
    assert state.attributes["code_format"] == "number"
    assert state.attributes["code_arm_required"] is True


async def test_arming_unchanged_with_option_set(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
) -> None:
    """F8: arming still needs no code (the arm code option stays off)."""
    partition = panel_controller.state.partitions[0]
    partition.system_status = PartitionSystemStatus.DISARM
    alarm = await _setup(hass, mock_config_entry)

    await hass.services.async_call(
        "alarm_control_panel", "alarm_arm_home", {"entity_id": alarm}, blocking=True
    )
    cast(AsyncMock, partition.arm).assert_awaited_once_with(
        PartitionArmingType.ARM_STAY, user_code=""
    )


async def test_no_code_disarm_logs_automation_not_code(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """F6: one line naming the automation, at WARNING so a live success shows at the default
    log level (live test 2026-12-12); no code, hash or user id in any record."""
    alarm = await _setup(hass, mock_config_entry)
    panel_controller.panel.check_user = MagicMock(return_value=7)
    caplog.set_level(logging.DEBUG, logger="custom_components.qolsys_panel")

    await _unlock(hass)
    await _advance(hass, freezer, 3)
    await hass.services.async_call(
        "alarm_control_panel",
        "alarm_disarm",
        {"entity_id": alarm, "code": "482913"},
        blocking=True,
    )

    ours = [
        r for r in caplog.records if r.name.startswith("custom_components.qolsys_panel")
    ]
    accepted = [r for r in ours if "without a code" in r.getMessage()]
    assert [(r.levelno, r.getMessage()) for r in accepted] == [
        (logging.WARNING, f"Disarmed without a code for {AUTOMATION}")
    ]
    for record in caplog.records:
        assert "482913" not in record.getMessage()
    for record in ours:
        message = record.getMessage().lower()
        assert "user_id" not in message
        assert "user id" not in message
        assert "pbkdf2" not in message
        assert "hash" not in message


# --- Review round 1 (2026-12-12): verify the run itself, keyed on the unique id ----


async def test_disarm_without_code_refused_for_a_forged_automation_triggered_event(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    hass_admin_user,
    freezer,
) -> None:
    """Review B1: a script that fires a fake automation_triggered event, then disarms, is refused.

    Any script can fire that event with the rule's entity id and a source; only a
    real, active run of the rule may disarm. The lock run afterwards is accepted.
    """
    alarm = await _setup(hass, mock_config_entry)
    assert await async_setup_component(
        hass,
        "script",
        {
            "script": {
                "sneaky": {
                    "sequence": [
                        {
                            "event": "automation_triggered",
                            "event_data": {
                                "entity_id": AUTOMATION,
                                "name": "morning_auto_disarm",
                                "source": "state of lock.front_door_lock",
                            },
                        },
                        {
                            "action": "alarm_control_panel.alarm_disarm",
                            "target": {"entity_id": alarm},
                            "continue_on_error": True,
                        },
                    ]
                }
            }
        },
    )
    await _settle()
    await hass.services.async_call(
        "script", "sneaky", {}, blocking=True, context=Context(user_id=hass_admin_user.id)
    )
    _disarms(panel_controller).assert_not_awaited()

    await _unlock(hass)
    await _advance(hass, freezer, 3)
    _disarms(panel_controller).assert_awaited_once_with(user_code="", skip_user_code=True)


async def test_disarm_without_code_refused_from_a_run_that_has_ended(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """Review B1: a real run's context, reused after the run ended, is refused."""
    alarm = await _setup(hass, mock_config_entry)
    contexts: list[Context] = []
    hass.bus.async_listen("automation_triggered", lambda event: contexts.append(event.context))

    await _unlock(hass)
    await _advance(hass, freezer, 15)  # the run's two disarms and both waits are over
    assert _disarms(panel_controller).await_count == 2
    assert hass.states.get(AUTOMATION).attributes["current"] == 0
    (context,) = contexts

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "alarm_control_panel",
            "alarm_disarm",
            {"entity_id": alarm},
            blocking=True,
            context=context,
        )
    assert _disarms(panel_controller).await_count == 2


async def test_disarm_without_code_keys_on_the_unique_id_not_the_entity_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """Review B1: another automation holding the rule's entity id gains nothing.

    The option names config id morning_auto_disarm; here the automation at
    automation.morning_auto_disarm has id "impostor", so its run is refused.
    """
    impostor = _rule("morning_auto_disarm", FRONT_LOCK)
    impostor["id"] = "impostor"
    await _setup(hass, mock_config_entry, rules=[impostor])
    assert hass.states.get(AUTOMATION) is not None

    await _unlock(hass)
    await _advance(hass, freezer, 15)

    _disarms(panel_controller).assert_not_awaited()


async def test_disarm_without_code_follows_the_rule_when_it_is_renamed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """The rule renamed to another entity id is still the rule: its run is accepted."""
    await _setup(hass, mock_config_entry)
    er.async_get(hass).async_update_entity(AUTOMATION, new_entity_id="automation.renamed_rule")
    await _settle()
    assert hass.states.get("automation.renamed_rule") is not None

    await _unlock(hass)
    await _advance(hass, freezer, 3)

    _disarms(panel_controller).assert_awaited_once_with(user_code="", skip_user_code=True)


async def test_disarm_without_code_refused_without_the_unique_id(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """An option saved with an entity id but no unique id (no registry entry) is refused."""
    await _setup(hass, mock_config_entry, option_id=None)

    await _unlock(hass)
    await _advance(hass, freezer, 15)

    _disarms(panel_controller).assert_not_awaited()


async def test_home_assistant_run_internals_still_have_the_shape_we_read(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """Pins the private Home Assistant internals the check reads, so an HA change fails here.

    hass.data["automation"].get_entity(id).action_script._runs is the list of
    active runs; each run's _context is the context its service calls carry, and
    its _variables["trigger"] holds the trigger (a state trigger: platform "state",
    entity_id, from_state, to_state; Run / automation.trigger: platform None).
    """
    calls: list[Context] = []

    async def spy(call) -> None:
        calls.append(call.context)

    hass.services.async_register("qolsys_test", "spy", spy)
    rule = _rule("spy_rule", KITCHEN_LOCK)
    rule["actions"][1:] = [
        {"action": "qolsys_test.spy"},
        {"delay": {"seconds": 5}},
    ]
    await _setup(hass, mock_config_entry, rules=[_rule("morning_auto_disarm", FRONT_LOCK), rule])
    component = hass.data["automation"]
    entity = component.get_entity(AUTOMATION)
    assert entity is not None
    assert entity.action_script._runs == []
    spy_entity = component.get_entity("automation.spy_rule")
    await _unlock(hass, KITCHEN_LOCK)
    await _advance(hass, freezer, 1)

    (run,) = spy_entity.action_script._runs
    assert run._context is calls[0]
    trigger = run._variables["trigger"]
    assert trigger["platform"] == "state"
    assert trigger["entity_id"] == KITCHEN_LOCK
    assert trigger["to_state"].state == "unlocked"
    assert trigger["from_state"].state == "locked"
    assert spy_entity.action_script.last_triggered is not None

    await hass.services.async_call(
        "automation", "trigger", {"entity_id": "automation.spy_rule"}, blocking=False
    )
    await _advance(hass, freezer, 6)
    await hass.services.async_call(
        "automation", "trigger", {"entity_id": "automation.spy_rule"}, blocking=False
    )
    await _settle()
    (run,) = spy_entity.action_script._runs
    assert run._variables["trigger"] == {"platform": None}



# --- Live test 2026-12-12: codeless refusals are never silent, with the facts --------------


def _our_records(caplog: pytest.LogCaptureFixture, level: int) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == level and r.name.startswith("custom_components.qolsys_panel")
    ]


async def test_codeless_refusal_with_no_matching_run_warns_with_the_facts(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    hass_admin_user,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="custom_components.qolsys_panel")
    alarm = await _setup(hass, mock_config_entry)
    context = Context(user_id=hass_admin_user.id)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "alarm_control_panel", "alarm_disarm", {"entity_id": alarm},
            blocking=True, context=context,
        )

    assert _our_records(caplog, logging.INFO) == [
        f"Codeless disarm requested; checking it against automation id {RULE_ID}"
    ]
    (warning,) = _our_records(caplog, logging.WARNING)
    assert warning.startswith(
        f"Refused a disarm without a code for automation id {RULE_ID}: "
        "no active run of the automation carries the call's context ["
    )
    assert f"call context id={context.id} parent_id=None age=" in warning
    assert "(max 2 s)" in warning
    assert f"automation: {AUTOMATION}; 0 active runs" in warning


async def test_codeless_refusal_lists_each_active_run(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    hass_admin_user,
    freezer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A run in progress (here in its 2 s delay) is listed with its context ids and the
    type and keys of its variables, never their values."""
    alarm = await _setup(hass, mock_config_entry)
    contexts: list[Context] = []
    hass.bus.async_listen("automation_triggered", lambda e: contexts.append(e.context))
    await _unlock(hass)
    await _advance(hass, freezer, 1)
    (run_context,) = contexts

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "alarm_control_panel", "alarm_disarm", {"entity_id": alarm},
            blocking=True, context=Context(user_id=hass_admin_user.id),
        )

    (warning,) = _our_records(caplog, logging.WARNING)
    assert f"automation: {AUTOMATION}; 1 active runs" in warning
    assert f"run context id={run_context.id} parent_id={run_context.parent_id}" in warning
    assert "variables=ScriptRunVariables keys=[" in warning
    assert "'trigger'" in warning
    assert "locked" not in warning  # keys only, no state values


@pytest.mark.parametrize(
    ("context_age", "reason", "fact"),
    [
        (None, "the call carries no context", "call context: none"),
        (5.0, "the call's context is too old", "age=5."),
    ],
)
async def test_codeless_refusal_without_a_fresh_context_warns(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    caplog: pytest.LogCaptureFixture,
    context_age: float | None,
    reason: str,
    fact: str,
) -> None:
    alarm = await _setup(hass, mock_config_entry)
    entity = hass.data["alarm_control_panel"].get_entity(alarm)
    if context_age is None:
        entity._context = None
        entity._context_set = None
    else:
        entity._context = Context()
        entity._context_set = time.time() - context_age

    with pytest.raises(ServiceValidationError):
        await entity.async_alarm_disarm(None)

    (warning,) = _our_records(caplog, logging.WARNING)
    assert warning.startswith(
        f"Refused a disarm without a code for automation id {RULE_ID}: {reason} ["
    )
    assert fact in warning


async def test_codeless_refusal_names_a_missing_automation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    hass_admin_user,
    caplog: pytest.LogCaptureFixture,
) -> None:
    alarm = await _setup(hass, mock_config_entry, option_id="gone_rule")

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "alarm_control_panel", "alarm_disarm", {"entity_id": alarm},
            blocking=True, context=Context(user_id=hass_admin_user.id),
        )

    (warning,) = _our_records(caplog, logging.WARNING)
    assert "automation: no registry entry with unique id gone_rule" in warning


async def test_no_codeless_log_lines_when_the_option_is_empty(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    hass_admin_user,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="custom_components.qolsys_panel")
    alarm = await _setup(hass, mock_config_entry, option=None)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "alarm_control_panel", "alarm_disarm", {"entity_id": alarm},
            blocking=True, context=Context(user_id=hass_admin_user.id),
        )

    assert not [m for m in _our_records(caplog, logging.INFO) if "odeless" in m]
    assert _our_records(caplog, logging.WARNING) == []



# --- Live test 2026-12-12: the library re-checks the code; options without a reload --------


async def test_accepted_disarm_tells_the_library_to_skip_its_code_check(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """Live failure, HA 2026.12.2: the rule's run was accepted, then the vendored library's
    own code check (audit C1, defence in depth) refused the empty code with
    QolsysUserCodeError: "That user code is not valid". Here the partition behaves like the
    library: an empty code is refused unless the entity says it already accepted the call."""
    partition = panel_controller.state.partitions[0]

    async def library_disarm(user_code: str = "", skip_user_code: bool = False) -> None:
        if not skip_user_code and panel_controller.panel.check_user(user_code) == -1:
            raise QolsysUserCodeError
        partition.system_status = PartitionSystemStatus.DISARM

    partition.disarm.side_effect = library_disarm
    await _setup(hass, mock_config_entry)

    await _unlock(hass)
    await _advance(hass, freezer, 3)

    partition.disarm.assert_awaited_once_with(user_code="", skip_user_code=True)
    assert partition.system_status == PartitionSystemStatus.DISARM


async def test_a_coded_disarm_keeps_the_library_check(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
) -> None:
    """Only the accepted no-code call skips the library's check; a coded one keeps it."""
    alarm = await _setup(hass, mock_config_entry)
    panel_controller.panel.check_user = MagicMock(return_value=3)

    await hass.services.async_call(
        "alarm_control_panel", "alarm_disarm", {"entity_id": alarm, "code": "1234"}, blocking=True
    )

    _disarms(panel_controller).assert_awaited_once_with(user_code="1234")


async def test_a_saved_option_takes_effect_without_a_reload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """Bug #2 from the live test: the option set after setup reaches the alarm entity
    through an update listener, with no reload (the controller is set up once)."""
    alarm = await _setup(hass, mock_config_entry, option=None)
    entity = hass.data["alarm_control_panel"].get_entity(alarm)
    assert entity._disarm_automation_id is None

    hass.config_entries.async_update_entry(
        mock_config_entry,
        options={
            **mock_config_entry.options,
            OPTION_DISARM_AUTOMATION: AUTOMATION,
            OPTION_DISARM_AUTOMATION_ID: RULE_ID,
        },
    )
    await _settle()

    assert hass.data["alarm_control_panel"].get_entity(alarm) is entity
    assert entity._disarm_automation_id == RULE_ID
    assert panel_controller.run_forever.await_count == 1
    await _unlock(hass)
    await _advance(hass, freezer, 3)
    _disarms(panel_controller).assert_awaited_once_with(user_code="", skip_user_code=True)


async def test_another_option_change_still_reloads(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
) -> None:
    """Changing any other option still reloads the entry (the controller reads those at setup)."""
    await _setup(hass, mock_config_entry)
    hass.config_entries.async_update_entry(
        mock_config_entry, options={**mock_config_entry.options, OPTION_DISARM_CODE: False}
    )
    await hass.async_block_till_done()

    assert panel_controller.run_forever.await_count == 2




async def test_clearing_the_option_without_a_reload_refuses_the_next_codeless_disarm(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
    freezer,
) -> None:
    """The option cleared after setup (no reload): the rule's next run is refused."""
    await _setup(hass, mock_config_entry)
    options = {
        k: v
        for k, v in mock_config_entry.options.items()
        if k not in (OPTION_DISARM_AUTOMATION, OPTION_DISARM_AUTOMATION_ID)
    }
    hass.config_entries.async_update_entry(mock_config_entry, options=options)
    await _settle()

    assert panel_controller.run_forever.await_count == 1
    await _unlock(hass)
    await _advance(hass, freezer, 15)
    _disarms(panel_controller).assert_not_awaited()


async def test_the_option_reaches_the_entity_even_when_a_reload_follows(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    panel_controller: MagicMock,
) -> None:
    """Review nit 1: another option changed with it, so a reload is scheduled; the entity
    still gets the new automation id first."""
    alarm = await _setup(hass, mock_config_entry, option=None)
    entity = hass.data["alarm_control_panel"].get_entity(alarm)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        hass.config_entries.async_update_entry(
            mock_config_entry,
            options={
                **mock_config_entry.options,
                OPTION_DISARM_CODE: False,
                OPTION_DISARM_AUTOMATION: AUTOMATION,
                OPTION_DISARM_AUTOMATION_ID: RULE_ID,
            },
        )
        await _settle()
    reload.assert_called_once_with(mock_config_entry.entry_id)
    assert entity._disarm_automation_id == RULE_ID
