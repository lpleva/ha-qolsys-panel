"""Icons for the partition switches, the Peek In image, Last Error and quick exit.

Upstream bc762ee (#206), minus the Force Arm icon (Lukas declined that switch). The
entity ids, unique ids and names below were read off the entities before the
translation keys were added; the keys must not move any of them.
"""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from conftest import PANEL_MAC
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockEntityPlatform,
)

from custom_components.qolsys_panel.binary_sensor import PartitionQuickExitSensor
from custom_components.qolsys_panel.const import DOMAIN
from custom_components.qolsys_panel.image import PeekInPicture
from custom_components.qolsys_panel.sensor import Partition_LastError
from custom_components.qolsys_panel.switch import (
    PartitionSwitch_ArmStayInstant,
    PartitionSwitch_EntryDelay,
    PartitionSwitch_ExitSounds,
    PartitionSwitch_SilentDisarming,
)
from homeassistant.core import HomeAssistant

COMPONENT = Path("custom_components/qolsys_panel")
P = f"{PANEL_MAC}_partition1"
DEVICE = "partition1_house"

ENTITIES = [
    # class, platform, translation key, unique id, entity id, name
    (PartitionSwitch_ExitSounds, "switch", "exit_sounds", f"{P}_arming_exit_sounds", f"switch.{DEVICE}_exit_sounds", "Exit Sounds"),
    (PartitionSwitch_EntryDelay, "switch", "entry_delay", f"{P}_command_arm_entry_delay", f"switch.{DEVICE}_entry_delay", "Entry Delay"),
    (PartitionSwitch_ArmStayInstant, "switch", "arm_stay_instant", f"{P}_arm_stay_instant", f"switch.{DEVICE}_arm_stay_instant", "Arm Stay Instant"),
    (PartitionSwitch_SilentDisarming, "switch", "arm_stay_silent_disarming", f"{P}_arm_stay_silent_disarming", f"switch.{DEVICE}_arm_stay_silent_disarming", "Arm Stay Silent Disarming"),
    (PeekInPicture, "image", "peek_in_picture", f"{PANEL_MAC}_picture_peek_in", None, "Peek In Picture"),
]  # fmt: skip


def _controller() -> MagicMock:
    controller = MagicMock()
    controller.state.partition.return_value = SimpleNamespace(
        id="1", name="House", register=MagicMock(), unregister=MagicMock(),
        command_exit_sounds=True, command_arm_entry_delay=True,
        command_arm_stay_instant=True, command_arm_stay_silent_disarming=False,
    )  # fmt: skip
    return controller


def _build(hass: HomeAssistant, cls):
    if cls is PeekInPicture:
        return cls(hass, _controller(), PANEL_MAC)
    return cls(_controller(), "1", PANEL_MAC)


@pytest.mark.parametrize(("cls", "platform", "key", "_unique", "_entity_id", "_name"), ENTITIES)
async def test_d_the_entity_has_an_icon(
    hass: HomeAssistant, cls, platform, key, _unique, _entity_id, _name
) -> None:
    icons = json.loads((COMPONENT / "icons.json").read_text())["entity"]
    assert _build(hass, cls).translation_key == key
    assert icons[platform][key]["default"].startswith("mdi:")


@pytest.mark.parametrize(
    ("cls", "platform"),
    [(Partition_LastError, "sensor"), (PartitionQuickExitSensor, "binary_sensor")],
)
async def test_d_last_error_and_quick_exit_have_an_icon(hass: HomeAssistant, cls, platform) -> None:
    icons = json.loads((COMPONENT / "icons.json").read_text())["entity"]
    assert icons[platform][_build(hass, cls).translation_key]["default"].startswith("mdi:")


def test_d_there_is_no_force_arm_icon() -> None:
    assert "force" not in (COMPONENT / "icons.json").read_text()


@pytest.mark.parametrize(("cls", "platform", "_key", "unique", "entity_id", "name"), ENTITIES)
async def test_d_ids_and_names_did_not_move(
    hass: HomeAssistant, cls, platform, _key, unique, entity_id, name
) -> None:
    """Added through a real entity platform, so Home Assistant itself names them."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=PANEL_MAC)
    entry.add_to_hass(hass)
    entity_platform = MockEntityPlatform(hass, domain=platform, platform_name=DOMAIN)
    entity_platform.config_entry = entry
    entity = _build(hass, cls)

    await entity_platform.async_add_entities([entity])

    assert entity.unique_id == unique
    assert entity.name == name
    if entity_id is None:
        # The Peek In image sits on the panel device, which this platform leaves unnamed.
        assert entity.entity_id.endswith("_peek_in_picture")
    else:
        assert entity.entity_id == entity_id
