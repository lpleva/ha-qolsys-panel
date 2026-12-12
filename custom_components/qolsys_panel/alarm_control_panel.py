"""Support for Qolsys Panel Partition."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import logging
import time
from typing import Any

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
    CodeFormat,
)
from homeassistant.const import STATE_ON
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN, OPTION_DISARM_AUTOMATION_ID, SIGNAL_DISARM_AUTOMATION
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

# The automation component keeps its entities in hass.data["automation"] (an
# EntityComponent); an automation entity's action_script._runs lists the runs in
# progress, each with its _context (the context every service call of the run
# carries) and _variables["trigger"] (what started it; a Run button or
# automation.trigger run has {"platform": None}). These are private Home Assistant
# internals, read only here and pinned by
# test_home_assistant_run_internals_still_have_the_shape_we_read, so a Core change
# fails the tests instead of this check. If the shape is gone, no disarm without a
# code is accepted (it fails closed) and a warning says why.
AUTOMATION_DOMAIN = "automation"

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

    # The automation is kept by its registry unique id (its config id), so it is
    # found again after a rename, and another automation given its old entity id
    # is not it (review B1).
    disarm_automation_id = config_entry.options.get(OPTION_DISARM_AUTOMATION_ID) or None

    for partition in QolsysPanel.state.partitions:
        entities.append(
            PartitionAlarmControlPanel(
                QolsysPanel,
                partition.id,
                unique_id,
                disarm_automation_id,
                config_entry.entry_id,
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
        disarm_automation_id: str | None = None,
        entry_id: str | None = None,
    ) -> None:
        super().__init__(QolsysPanel, partition_id, unique_id)
        self._entry_id = entry_id
        self._attr_unique_id = self._partition_unique_id
        # The registry unique id (config id) of the one automation that may
        # disarm without a code (the integration option; empty by default, so
        # nothing changes until it is set).
        self._disarm_automation_id = disarm_automation_id or None
        # The automation's entity id as found for the last accepted call (for the log).
        self._disarm_automation_entity_id: str | None = None

    async def async_added_to_hass(self) -> None:
        """Take a new disarm-automation option without a reload (update listener)."""
        await super().async_added_to_hass()
        if self._entry_id is not None:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    SIGNAL_DISARM_AUTOMATION.format(self._entry_id),
                    self._async_set_disarm_automation,
                )
            )

    @callback
    def _async_set_disarm_automation(self, disarm_automation_id: str | None) -> None:
        self._disarm_automation_id = disarm_automation_id or None

    def _disarm_automation_run(self, context_id: str) -> tuple[str, Any, Any] | None:
        """(entity id, automation entity, run) for the named automation's active run with this context id.

        None when the option is empty, the automation is gone, or no run of it in
        progress carries the context: a forged automation_triggered event, an ended
        run, another automation, a script or the dashboard all land here.
        """
        unique_id = self._disarm_automation_id
        if unique_id is None:
            return None
        entity_id = er.async_get(self.hass).async_get_entity_id(
            AUTOMATION_DOMAIN, AUTOMATION_DOMAIN, unique_id
        )
        component = self.hass.data.get(AUTOMATION_DOMAIN)
        if entity_id is None or component is None:
            return None
        automation = component.get_entity(entity_id)
        if automation is None:
            return None
        runs = getattr(getattr(automation, "action_script", None), "_runs", None)
        if not isinstance(runs, list):
            _LOGGER.warning(
                "Cannot check the runs of %s: Home Assistant no longer exposes them;"
                " a disarm without a code is refused",
                entity_id,
            )
            return None
        for run in runs:
            run_context = getattr(run, "_context", None)
            if run_context is not None and run_context.id == context_id:
                return entity_id, automation, run
        return None

    def _warn_refused(self, reason: str) -> None:
        """One WARNING for a codeless disarm refused while the option is set (live test
        2026-12-12: the refusal paths were silent). Nothing when the option is empty."""
        if self._disarm_automation_id is None:
            return
        _LOGGER.warning(
            "Refused a disarm without a code for automation id %s: %s [%s]",
            self._disarm_automation_id,
            reason,
            self._codeless_diagnostics(),
        )

    def _codeless_diagnostics(self) -> str:
        """The facts that decide a codeless disarm, for the log: the call's context id and
        parent id, its age against CALL_CONTEXT_MAX_AGE_SECONDS, the automation entity found
        (or why not), and each active run's context id, parent id and the type and keys of
        its variables. Ids and key names only, never a value, so no code can appear."""
        parts: list[str] = []
        context = self._context
        context_set = self._context_set
        if context is None:
            parts.append("call context: none")
        else:
            age = "unknown" if context_set is None else f"{time.time() - context_set:.2f} s"
            parts.append(
                f"call context id={context.id} parent_id={context.parent_id}"
                f" age={age} (max {CALL_CONTEXT_MAX_AGE_SECONDS} s)"
            )
        unique_id = self._disarm_automation_id
        entity_id = (
            er.async_get(self.hass).async_get_entity_id(
                AUTOMATION_DOMAIN, AUTOMATION_DOMAIN, unique_id
            )
            if unique_id is not None and self.hass is not None
            else None
        )
        component = self.hass.data.get(AUTOMATION_DOMAIN) if self.hass is not None else None
        if entity_id is None:
            parts.append(f"automation: no registry entry with unique id {unique_id}")
            return "; ".join(parts)
        if component is None:
            parts.append(f"automation: {entity_id}, but the automation component is not loaded")
            return "; ".join(parts)
        automation = component.get_entity(entity_id)
        if automation is None:
            parts.append(f"automation: {entity_id}, but no loaded entity has that id")
            return "; ".join(parts)
        runs = getattr(getattr(automation, "action_script", None), "_runs", None)
        if not isinstance(runs, list):
            parts.append(f"automation: {entity_id}; its runs are not readable ({type(runs).__name__})")
            return "; ".join(parts)
        described = []
        for run in runs:
            run_context = getattr(run, "_context", None)
            variables = getattr(run, "_variables", None)
            try:
                keys = sorted(str(k) for k in variables.keys())  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                keys = ["<unreadable>"]
            described.append(
                f"run context id={getattr(run_context, 'id', None)}"
                f" parent_id={getattr(run_context, 'parent_id', None)}"
                f" variables={type(variables).__name__} keys={keys}"
            )
        parts.append(f"automation: {entity_id}; {len(runs)} active runs")
        parts.extend(described)
        return "; ".join(parts)

    def _may_disarm_without_code(self) -> bool:
        """Whether this disarm call is the named automation's, and may skip the code.

        Accepted only when every one of these holds: the call's context is the
        context of a run of the named automation that is in progress now (looked
        up in the automation component, not taken from any event, so a script
        firing a fake automation_triggered event gains nothing, review B1); that
        run was started by a lock going to unlocked (not the Run button or
        automation.trigger, which skip the rule's checks); it started no more
        than NO_CODE_RUN_WINDOW_SECONDS ago; the automation is on; and the
        partition is armed Stay, or in an entry delay while its system status is
        still Arm Stay. A call from anywhere else is refused silently, exactly as
        before; a run of the named automation that fails a later check is refused
        with a warning naming why. No code is involved, so none can be logged.
        """
        context = self._context
        context_set = self._context_set
        if self._disarm_automation_id is not None:
            _LOGGER.info(
                "Codeless disarm requested; checking it against automation id %s",
                self._disarm_automation_id,
            )
        if context is None or context_set is None:
            self._warn_refused("the call carries no context")
            return False
        if time.time() - context_set > CALL_CONTEXT_MAX_AGE_SECONDS:
            self._warn_refused("the call's context is too old")
            return False
        found = self._disarm_automation_run(context.id)
        if found is None:
            self._warn_refused("no active run of the automation carries the call's context")
            return False
        entity_id, automation, run = found

        try:
            trigger = run._variables["trigger"]  # noqa: SLF001
        except (AttributeError, KeyError, TypeError):
            trigger = None
        if not isinstance(trigger, Mapping):
            trigger = {}
        to_state = trigger.get("to_state")
        from_state = trigger.get("from_state")
        trigger_entity = trigger.get("entity_id")
        last_triggered = getattr(automation.action_script, "last_triggered", None)
        automation_state = self.hass.states.get(entity_id)
        refusal: str | None = None
        if trigger.get("platform") != "state":
            refusal = "the run was started by hand (Run or automation.trigger), not by its trigger"
        elif not (
            isinstance(trigger_entity, str)
            and trigger_entity.startswith("lock.")
            and getattr(to_state, "state", None) == "unlocked"
            and getattr(from_state, "state", None) not in (None, "unavailable", "unknown")
        ):
            refusal = "the run was not started by a lock going to unlocked"
        elif (
            last_triggered is None
            or (dt_util.utcnow() - last_triggered).total_seconds() > NO_CODE_RUN_WINDOW_SECONDS
        ):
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
                "Refused a disarm without a code for %s: %s [%s]",
                entity_id,
                refusal,
                self._codeless_diagnostics(),
            )
            return False
        self._disarm_automation_entity_id = entity_id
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
        accepted_without_code = False
        if self.QolsysPanel.settings.check_user_code_on_disarm:
            if not code and self._may_disarm_without_code():
                accepted_without_code = True
                # WARNING, not INFO: a live success must show at Home Assistant's
                # default log level (live test 2026-12-12).
                _LOGGER.warning(
                    "Disarmed without a code for %s", self._disarm_automation_entity_id
                )
            else:
                await self._validate_user_code(code, "DISARM")

        try:
            if accepted_without_code:
                # The library re-checks the code (audit C1) and refused the empty one
                # live (2026-12-12); this call was accepted above, so it skips that check.
                await self._partition.disarm(user_code="", skip_user_code=True)
            else:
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
