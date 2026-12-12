"""Support for Qolsys Panel Partition."""

from __future__ import annotations

import asyncio
import logging
import time

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
    CodeFormat,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_ON
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, OPTION_DISARM_AUTOMATION
from .entity import QolsysPartitionEntity
from .types import QolsysPanelConfigEntry
from .vendor.qolsys_controller import qolsys_controller
from .vendor.qolsys_controller.enum_qolsys import (
    PartitionAlarmState,
    PartitionArmingType,
    PartitionSystemStatus,
    ZoneStatus,
)
from .vendor.qolsys_controller.errors import (
    QolsysOperationTimeoutError,
    QolsysUserCodeError,
    QolsysZoneBypassError,
)

_LOGGER = logging.getLogger(__name__)

# What the user was trying to do, in the words the error message uses.
ACTION_WORDS = {
    "DISARM": "disarm",
    "ARM_STAY": "arm home",
    "ARM_AWAY": "arm away",
    "ARM_NIGHT": "arm night",
}

PARALLEL_UPDATES = 0

# The automation component's run announcement: fired once each time a run of an
# automation actually starts (not for a run that mode: single drops), under the
# run's own context, which every service call of that run carries. "source" is
# the trigger's description; a run started by the Run button or the
# automation.trigger action has none. Named here rather than imported so the
# integration does not load the automation component.
EVENT_AUTOMATION_TRIGGERED = "automation_triggered"
ATTR_SOURCE = "source"

# How long after it started a run of the named automation may still disarm
# without a code (my call, 2026-12-12). The morning rule's run lasts about 25 s
# (a 2 s pause, a disarm, a 10 s wait, one retry, a 10 s wait) plus however long
# the panel takes to answer each disarm.
NO_CODE_RUN_WINDOW_SECONDS = 120

# How fresh the entity's context must be to count as the call's own. Home
# Assistant sets it from the service call just before it calls the method, so a
# real call is well inside this; an older one belongs to an earlier call.
CALL_CONTEXT_MAX_AGE_SECONDS = 2


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: QolsysPanelConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up alarm control panels for each partition."""
    QolsysPanel = config_entry.runtime_data
    if (unique_id := config_entry.unique_id) is None:
        # A forwarded platform must not raise ConfigEntryNotReady: HA logs a
        # complaint rather than retrying, and __init__.async_setup_entry already
        # refuses a None unique_id before any platform is set up (review N5).
        raise ValueError("Config entry has no unique_id; re-add the integration")

    entities: list[AlarmControlPanelEntity] = []

    disarm_automation = config_entry.options.get(OPTION_DISARM_AUTOMATION) or None

    for partition in QolsysPanel.state.partitions:
        entities.append(
            PartitionAlarmControlPanel(
                QolsysPanel,
                partition.id,
                unique_id,
                disarm_automation,
            )
        )

    async_add_entities(entities)


class PartitionAlarmControlPanel(QolsysPartitionEntity, AlarmControlPanelEntity):
    """An alarm control panel entity for a Qolsys Panel."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_features = (
        AlarmControlPanelEntityFeature.ARM_HOME
        | AlarmControlPanelEntityFeature.ARM_AWAY
        | AlarmControlPanelEntityFeature.ARM_NIGHT
    )

    def __init__(
        self,
        QolsysPanel: qolsys_controller,
        partition_id: str,
        unique_id: str,
        disarm_automation: str | None = None,
    ) -> None:
        super().__init__(QolsysPanel, partition_id, unique_id)
        self._attr_unique_id = self._partition_unique_id
        # The one automation that may disarm without a code (the integration
        # option; empty by default, so nothing changes until it is set).
        self._disarm_automation = disarm_automation or None
        # Runs of that automation seen starting: run context id -> (when it
        # started, whether its trigger started it). Pruned to the window.
        self._disarm_automation_runs: dict[str, tuple[float, bool]] = {}

    async def async_added_to_hass(self) -> None:
        """Observe the partition, and the named automation's runs when one is set."""
        await super().async_added_to_hass()
        if self._disarm_automation is not None:
            self.async_on_remove(
                self.hass.bus.async_listen(
                    EVENT_AUTOMATION_TRIGGERED, self._async_automation_triggered
                )
            )

    @callback
    def _async_automation_triggered(self, event: Event) -> None:
        """Remember a run of the named automation by its context id."""
        if event.data.get(ATTR_ENTITY_ID) != self._disarm_automation:
            return
        started = event.time_fired_timestamp
        self._disarm_automation_runs = {
            context_id: run
            for context_id, run in self._disarm_automation_runs.items()
            if started - run[0] <= NO_CODE_RUN_WINDOW_SECONDS
        }
        self._disarm_automation_runs[event.context.id] = (
            started,
            bool(event.data.get(ATTR_SOURCE)),
        )

    def _may_disarm_without_code(self) -> bool:
        """Whether this disarm call is the named automation's, and may skip the code.

        Accepted only when every one of these holds: the call carries the
        context of a run of the named automation that its own trigger started
        (not the Run button or automation.trigger, which skip the rule's checks)
        no more than NO_CODE_RUN_WINDOW_SECONDS ago; that automation exists and
        is on; and the partition is armed Stay, or in an entry delay while its
        system status is still Arm Stay. A call from anywhere else (the
        dashboard, the app, an API call, another automation) is not a run of
        the named automation and is refused silently, exactly as before; a run
        of it that fails a later check is refused with a warning naming why.
        No code is involved, so none can be logged.
        """
        automation = self._disarm_automation
        context = self._context
        context_set = self._context_set
        if automation is None or context is None or context_set is None:
            return False
        if time.time() - context_set > CALL_CONTEXT_MAX_AGE_SECONDS:
            return False
        run = self._disarm_automation_runs.get(context.id)
        if run is None:
            return False

        started, by_trigger = run
        automation_state = self.hass.states.get(automation)
        refusal: str | None = None
        if not by_trigger:
            refusal = "the run was started by hand (Run or automation.trigger), not by its trigger"
        elif time.time() - started > NO_CODE_RUN_WINDOW_SECONDS:
            refusal = f"the run started more than {NO_CODE_RUN_WINDOW_SECONDS} s ago"
        elif automation_state is None or automation_state.state != STATE_ON:
            refusal = "the automation is off"
        elif not (
            self._partition.system_status == PartitionSystemStatus.ARM_STAY
            and self._partition.alarm_state
            in (PartitionAlarmState.NONE, PartitionAlarmState.DELAY)
        ):
            refusal = "the alarm is not armed Home or in an entry delay from armed Home"
        if refusal is not None:
            _LOGGER.warning(
                "Refused a disarm without a code for %s: %s", automation, refusal
            )
            return False
        return True

    @property
    def _next_action_is_arm(self) -> bool:
        """Return whether the next state change is arming.

        A triggered alarm can report a DISARM system status; disarming is
        still the pending action in that case.
        """
        return (
            self._partition.system_status == PartitionSystemStatus.DISARM
            and self._partition.alarm_state != PartitionAlarmState.ALARM
        )

    @property
    def code_arm_required(self) -> bool:
        """Return whether a code is required for the next state change."""
        if self._next_action_is_arm:
            return self.QolsysPanel.settings.check_user_code_on_arm
        return self.QolsysPanel.settings.check_user_code_on_disarm

    @property
    def code_format(self) -> CodeFormat | None:
        """Return the code format when the next state change requires a code."""

        # Disarm prompts whenever code_format is set, so the format must be
        # exposed only when the pending action actually needs a code.
        return CodeFormat.NUMBER if self.code_arm_required else None

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        alarm_state = self._partition.alarm_state
        system_status = self._partition.system_status

        if alarm_state == PartitionAlarmState.ALARM:
            return AlarmControlPanelState.TRIGGERED

        if system_status == PartitionSystemStatus.DISARM:
            return AlarmControlPanelState.DISARMED

        if system_status in (
            PartitionSystemStatus.ARM_AWAY_EXIT_DELAY,
            PartitionSystemStatus.ARM_STAY_EXIT_DELAY,
            PartitionSystemStatus.ARM_NIGHT_EXIT_DELAY,
        ):
            return AlarmControlPanelState.ARMING

        if alarm_state == PartitionAlarmState.DELAY:
            return AlarmControlPanelState.PENDING

        if system_status == PartitionSystemStatus.ARM_STAY:
            return AlarmControlPanelState.ARMED_HOME

        if system_status == PartitionSystemStatus.ARM_AWAY:
            return AlarmControlPanelState.ARMED_AWAY

        if system_status == PartitionSystemStatus.ARM_NIGHT:
            return AlarmControlPanelState.ARMED_NIGHT

        return None

    async def _validate_user_code(self, code: str | None, action: str) -> None:
        """Reject a missing or unknown user code before any command is sent.

        The panel disarms on the authority of the paired keypad certificate and
        never checks a user code itself, so this check is the only one there is
        (audit C1). The comparison runs in constant time against the stored
        hash of the code (see the vendored panel.check_user, audit H3/L5).
        """
        if not code:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="user_code_required",
                translation_placeholders={"action": ACTION_WORDS[action]},
            )

        # check_user derives a PBKDF2 hash per stored code (audit H3), so it runs
        # in an executor rather than on the event loop.
        user_id = await asyncio.to_thread(self.QolsysPanel.panel.check_user, code)
        if user_id == -1:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="user_code_invalid",
                translation_placeholders={"action": ACTION_WORDS[action]},
            )

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        """Disarm this panel."""
        if self.QolsysPanel.settings.check_user_code_on_disarm:
            if not code and self._may_disarm_without_code():
                _LOGGER.info(
                    "Disarmed without a code for %s", self._disarm_automation
                )
            else:
                await self._validate_user_code(code, "DISARM")

        try:
            await self._partition.disarm(user_code=code or "")
        except QolsysUserCodeError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="user_code_invalid",
                translation_placeholders={"action": ACTION_WORDS["DISARM"]},
            ) from err
        except QolsysOperationTimeoutError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="operation_timeout",
                translation_placeholders={"action": ACTION_WORDS["DISARM"]},
            ) from err
        except Exception as err:
            _LOGGER.error("Failed to disarm partition%s: %s", self._partition_id, err)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="disarm_failed"
            ) from err

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        """Send ARM-STAY command."""
        await self._async_alarm_arm_custom(PartitionArmingType.ARM_STAY, code)

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        """Send ARM-AWAY command."""
        await self._async_alarm_arm_custom(PartitionArmingType.ARM_AWAY, code)

    async def async_alarm_arm_night(self, code: str | None = None) -> None:
        """Send ARM-NIGHT command."""
        await self._async_alarm_arm_custom(PartitionArmingType.ARM_NIGHT, code)

    async def _async_alarm_arm_custom(
        self, arm_mode: PartitionArmingType, code: str | None = None
    ) -> None:
        """Arm with custom mode."""
        if self.QolsysPanel.settings.check_user_code_on_arm:
            await self._validate_user_code(code, arm_mode.name)

        try:
            await self._partition.arm(arm_mode, user_code=code or "")
        except QolsysUserCodeError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="user_code_invalid",
                translation_placeholders={"action": ACTION_WORDS[arm_mode.name]},
            ) from err
        except QolsysOperationTimeoutError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="operation_timeout",
                translation_placeholders={"action": ACTION_WORDS[arm_mode.name]},
            ) from err
        except QolsysZoneBypassError as err:
            raise self._arm_blocked_error(arm_mode, err.zones) from err
        except Exception as err:
            _LOGGER.error("Failed to arm partition%s: %s", self._partition_id, err)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="arm_failed",
                translation_placeholders={"action": ACTION_WORDS[arm_mode.name]},
            ) from err

    def _arm_blocked_error(
        self, arm_mode: PartitionArmingType, zone_ids: list[str]
    ) -> HomeAssistantError:
        """Describe a refused arm by the zones that blocked it, by name.

        The library raises QolsysZoneBypassError for two refusals and hands
        over zone ids: a tripped safety zone (smoke, CO, water; audit L1,
        refused before anything is sent to the panel) and open zones the panel
        will not bypass because Auto Bypass is off. The dashboard shows zones
        by name, so the message does too. This only words the refusal: whether
        the arm is allowed is decided in the library, and nothing here suggests
        a way around it.
        """
        action = ACTION_WORDS[arm_mode.name]
        safety: list[str] = []
        other: list[str] = []
        for zone_id in zone_ids:
            zone = self.QolsysPanel.state.zone(zone_id)
            if zone is None:
                other.append(f"zone {zone_id}")
                continue
            name = zone.sensorname
            label = name if isinstance(name, str) and name else f"zone {zone_id}"
            status = zone.sensorstatus
            if isinstance(status, ZoneStatus):
                label = f"{label} ({status.value.lower()})"
            (safety if zone.is_safety() else other).append(label)

        # The library refuses on safety zones before it looks at the rest, so
        # they arrive alone; they are also the ones no setting can bypass, so
        # they get their own sentence whenever one is present.
        if safety:
            return HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="arm_blocked_safety_zones",
                translation_placeholders={
                    "action": action,
                    "zones": ", ".join(safety),
                },
            )
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="arm_blocked_open_zones",
            translation_placeholders={"action": action, "zones": ", ".join(other)},
        )
