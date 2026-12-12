"""The Qolsys Panel integration."""

from __future__ import annotations

import asyncio
import logging
import ssl

from homeassistant.const import CONF_HOST, CONF_MAC, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_RANDOM_MAC,
    DEFAULT_ARM_CODE_REQUIRED,
    DEFAULT_DISARM_CODE_REQUIRED,
    DEFAULT_MOTION_SENSOR_DELAY,
    DEFAULT_MOTION_SENSOR_DELAY_ENABLED,
    DOMAIN,
    LIVE_OPTIONS,
    OPTION_ARM_CODE,
    OPTION_DISARM_AUTOMATION_ID,
    OPTION_DISARM_CODE,
    OPTION_MOTION_SENSOR_DELAY,
    OPTION_MOTION_SENSOR_DELAY_ENABLED,
    SIGNAL_DISARM_AUTOMATION,
)
from .services import async_setup_services
from .stale_devices import (
    StaleZoneWatch,
    async_remove_entry_data,
    get_watch,
    panel_has_device,
    set_watch,
)
from .types import QolsysPanelConfigEntry
from .utils import get_local_ip
from .vendor.qolsys_controller import qolsys_controller
from .vendor.qolsys_controller.enum_qolsys import ControllerState, QolsysNotification
from .vendor.qolsys_controller.errors import QolsysMqttError, QolsysSslError

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
    Platform.LIGHT,
    Platform.SWITCH,
    Platform.LOCK,
    Platform.MEDIA_PLAYER,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.SCENE,
    Platform.WEATHER,
    Platform.VALVE,
    Platform.SIREN,
    Platform.IMAGE,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# How long to wait for the panel to connect during setup before retrying.
_CONNECT_TIMEOUT_SECONDS = 30

# How long a failed setup waits for the cancelled controller task to end
# before giving up on it (the same bound as the config flow's teardown).
_TEARDOWN_TIMEOUT_SECONDS = 10

# Panel reports of a partition, zone or Z-Wave device added or deleted.
# Entities are only created at setup, so any of these reloads the entry (our
# version of upstream 79e61727e). Upstream also listens to CAMERA_ADD/DELETE;
# the vendored enum has no such members, so naming them would fail at import.
_DEVICE_CHANGE_NOTIFICATIONS = (
    QolsysNotification.PARTITION_ADD,
    QolsysNotification.PARTITION_DELETE,
    QolsysNotification.ZONE_ADD,
    QolsysNotification.ZONE_DELETE,
    QolsysNotification.AUTOMATION_ADD,
    QolsysNotification.AUTOMATION_DELETE,
)

# The reload runs this long after the last such report, so a burst (a
# partition deleted along with its zones) gives one reload.
_RELOAD_DELAY_SECONDS = 10


def _setup_error(
    exc: BaseException | None,
) -> ConfigEntryAuthFailed | ConfigEntryNotReady:
    """Map a fatal controller startup failure to the right ConfigEntry* error."""
    if isinstance(exc, (QolsysSslError, ssl.SSLError)):
        return ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="authentication_failed"
        )
    if isinstance(exc, QolsysMqttError):
        return ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="mqtt_error"
        )
    # QolsysConfigError or anything unexpected.
    return ConfigEntryNotReady(
        translation_domain=DOMAIN, translation_key="configuration_error"
    )


ISSUE_NO_USER_CODES = "no_user_codes"
ISSUE_MALFORMED_USER_CODES = "malformed_user_codes"


def _async_report_user_codes(
    hass: HomeAssistant, entry: QolsysPanelConfigEntry, QolsysPanel: qolsys_controller
) -> None:
    """Say why disarming will fail, before the family finds out at the door.

    With the C1 default on and no users.conf, the frontend shows a keypad and
    refuses every code with "Invalid user code", and nothing anywhere says the
    file is missing - a fresh install never sees the migration warning either,
    because it never migrates (review N3). Malformed rows are now skipped rather
    than failing setup (review N4), so they need saying too.
    """
    panel = QolsysPanel.panel
    users_file = QolsysPanel.settings.users_file_path
    no_codes = QolsysPanel.settings.check_user_code_on_disarm and not panel.users

    if no_codes:
        _LOGGER.warning(
            "A user code is required to disarm, but %s holds no codes;"
            " disarming from Home Assistant will fail until you add them",
            users_file,
        )
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{ISSUE_NO_USER_CODES}_{entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_NO_USER_CODES,
            translation_placeholders={"path": str(users_file)},
        )
    else:
        ir.async_delete_issue(
            hass, DOMAIN, f"{ISSUE_NO_USER_CODES}_{entry.entry_id}"
        )

    if malformed := panel.users_file_malformed_rows:
        _LOGGER.warning(
            "%d entries in %s were ignored because they are malformed;"
            " those codes will not disarm",
            malformed,
            users_file,
        )
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"{ISSUE_MALFORMED_USER_CODES}_{entry.entry_id}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_MALFORMED_USER_CODES,
            translation_placeholders={
                "count": str(malformed),
                "path": str(users_file),
            },
        )
    else:
        ir.async_delete_issue(
            hass, DOMAIN, f"{ISSUE_MALFORMED_USER_CODES}_{entry.entry_id}"
        )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up Qolsys Panel services."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: QolsysPanelConfigEntry) -> bool:
    """Set up Qolsys Panel from a config entry."""
    QolsysPanel = qolsys_controller()
    QolsysPanel.settings.config_directory = hass.config.config_dir + "/qolsys_panel/"
    QolsysPanel.settings.plugin_ip = await get_local_ip(hass=hass)
    QolsysPanel.settings.panel_ip = entry.data[CONF_HOST]
    QolsysPanel.settings.panel_mac = entry.data[CONF_MAC]
    QolsysPanel.settings.random_mac = entry.data[CONF_RANDOM_MAC]
    QolsysPanel.settings.log_mqtt_messages = False
    QolsysPanel.settings.auto_discover_pki = False
    QolsysPanel.settings.pairing_resume = False
    # Audit M8: the library's MQTT bridge is a second, unauthenticated way into
    # the disarm command. This integration never uses it, so pin both switches
    # off and refuse to start if they do not hold.
    QolsysPanel.settings.mqtt_bridge_enabled = False
    QolsysPanel.settings.mqtt_bridge_broker_enabled = False
    if (
        QolsysPanel.settings.mqtt_bridge_enabled
        or QolsysPanel.settings.mqtt_bridge_broker_enabled
    ):
        raise ConfigEntryError(
            "Refusing to start: the Qolsys MQTT bridge must stay disabled"
        )

    arm_code_required = entry.options.get(OPTION_ARM_CODE, DEFAULT_ARM_CODE_REQUIRED)
    disarm_code_required = entry.options.get(
        OPTION_DISARM_CODE, DEFAULT_DISARM_CODE_REQUIRED
    )

    QolsysPanel.settings.check_user_code_on_arm = arm_code_required
    QolsysPanel.settings.check_user_code_on_disarm = disarm_code_required

    QolsysPanel.settings.motion_sensor_delay_sec = entry.options.get(
        OPTION_MOTION_SENSOR_DELAY, DEFAULT_MOTION_SENSOR_DELAY
    )
    QolsysPanel.settings.motion_sensor_delay = entry.options.get(
        OPTION_MOTION_SENSOR_DELAY_ENABLED, DEFAULT_MOTION_SENSOR_DELAY_ENABLED
    )

    # Start the controller (long-lived) and, separately, wait for the CONNECTED state.
    # The controller runs as a config entry background task, so Home Assistant
    # cancels it when the entry unloads (our version of upstream 79e61727e).
    controller_task = entry.async_create_background_task(
        hass,
        QolsysPanel.run_forever(reconnect=True, run_once=False, start_pairing=False),
        "qolsys-controller",
    )
    connected_task = hass.async_create_task(QolsysPanel.wait_until_connected())

    done, _pending = await asyncio.wait(
        {controller_task, connected_task},
        timeout=_CONNECT_TIMEOUT_SECONDS,
        return_when=asyncio.FIRST_COMPLETED,
    )

    if connected_task not in done or connected_task.exception() is not None:
        # Fatal startup failure or timeout: tear everything down and surface the reason.
        # Cancel the controller task and wait for it rather than calling
        # QolsysPanel.stop(): stop() cancels the supervisor, a child of the
        # TaskGroup inside run_forever, and a TaskGroup ignores a cancelled
        # child, so while the supervisor waits to reconnect run_forever stays
        # parked and stop() never returns (upstream 79e61727e).
        connected_task.cancel()
        controller_task.cancel()
        _stopped, still_running = await asyncio.wait(
            {controller_task}, timeout=_TEARDOWN_TIMEOUT_SECONDS
        )
        if still_running:
            # Left running; Home Assistant cancels it again as soon as the failed setup returns.
            _LOGGER.warning(
                "Qolsys controller did not stop within %s seconds of being"
                " cancelled after a failed setup",
                _TEARDOWN_TIMEOUT_SECONDS,
            )
        if controller_task in done:
            exc = controller_task.exception()
            _LOGGER.error("Qolsys Panel startup failed: %r", exc)
            raise _setup_error(exc) from exc
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="connection_timeout"
        )

    entry.runtime_data = QolsysPanel

    # users.conf is read during the controller's config task, so this is the
    # first point where the loaded codes can be reported on.
    _async_report_user_codes(hass, entry, QolsysPanel)

    # Reload when a partition, zone or Z-Wave device is added to or deleted
    # from the panel (our version of upstream 79e61727e), 10 s after the last
    # report. Nothing reloads while the controller is not CONNECTED: a report
    # then (the resync during a reconnect reports only real differences from
    # the table held before the drop, i.e. a sensor added or deleted while we
    # were disconnected) is remembered, and the reload runs 10 s after the
    # connection is back. The first table read happens before these
    # listeners exist, so it never reloads. The reload never deletes a
    # device; stale zones keep their 7-day Repair.
    reload_after_reconnect = False

    @callback
    def _defer_until_connected() -> None:
        nonlocal reload_after_reconnect
        if not reload_after_reconnect:
            _LOGGER.info(
                "Devices changed on the Qolsys Panel while disconnected;"
                " reloading after reconnect"
            )
        reload_after_reconnect = True

    @callback
    def _reload_entry() -> None:
        if hass.is_stopping:
            return
        if QolsysPanel.controller_state != ControllerState.CONNECTED:
            _defer_until_connected()
            return
        _LOGGER.info("Devices changed on the Qolsys Panel, reloading")
        hass.config_entries.async_schedule_reload(entry.entry_id)

    reload_debouncer = Debouncer(
        hass,
        _LOGGER,
        cooldown=_RELOAD_DELAY_SECONDS,
        immediate=False,
        function=_reload_entry,
    )

    @callback
    def _schedule_reload() -> None:
        # Debouncer counts its cooldown from the first call; cancelling first
        # restarts the 10 s at every report, so it ends 10 s after the last.
        reload_debouncer.async_cancel()
        reload_debouncer.async_schedule_call()

    @callback
    def _on_device_change() -> None:
        if QolsysPanel.controller_state != ControllerState.CONNECTED:
            _defer_until_connected()
            return
        _schedule_reload()

    def _unregister_device_change_listener() -> None:
        for notification in _DEVICE_CHANGE_NOTIFICATIONS:
            QolsysPanel.state.unregister(notification, _on_device_change)
        reload_debouncer.async_shutdown()

    for notification in _DEVICE_CHANGE_NOTIFICATIONS:
        QolsysPanel.state.register(notification, _on_device_change)
    entry.async_on_unload(_unregister_device_change_listener)

    # Log once when the connection to the panel is lost and once when it is
    # restored.
    was_connected = True

    def _check_connection() -> None:
        nonlocal was_connected, reload_after_reconnect
        state = QolsysPanel.controller_state
        if was_connected and state == ControllerState.RECONNECTING:
            _LOGGER.info("Connection to Qolsys Panel lost, reconnecting")
        elif not was_connected and state == ControllerState.CONNECTED:
            _LOGGER.info("Connection to Qolsys Panel restored")
            # A reconnect re-reads the whole zone table before the state
            # flips, so this is a full reading: judge the stale-zone timers.
            if (watch := get_watch(hass, entry.entry_id)) is not None:
                watch.schedule_check()
            if reload_after_reconnect:
                reload_after_reconnect = False
                _schedule_reload()
        was_connected = state == ControllerState.CONNECTED

    def _on_panel_status_update() -> None:
        hass.loop.call_soon(_check_connection)

    def _unregister_connection_logger() -> None:
        QolsysPanel.state.unregister(
            QolsysNotification.PANEL_STATUS_UPDATE, _on_panel_status_update
        )

    QolsysPanel.state.register(
        QolsysNotification.PANEL_STATUS_UPDATE, _on_panel_status_update
    )
    entry.async_on_unload(_unregister_connection_logger)

    device_registry = dr.async_get(hass)
    mac = entry.data.get(CONF_MAC)
    if (unique_id := entry.unique_id) is None:
        raise ConfigEntryNotReady(
            "Config entry has no unique_id; re-add the integration"
        )

    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        connections={(CONNECTION_NETWORK_MAC, mac)} if mac else set(),
        identifiers={(DOMAIN, unique_id)},
        name="Panel",
        manufacturer="Johnson Controls",
        model=f"Qolsys Panel ({QolsysPanel.panel.HARDWARE_VERSION})",
    )

    # Zones the panel no longer lists: a Repair after seven days, never a
    # deletion (our version of upstream dc5130c; see stale_devices.py).
    watch = StaleZoneWatch(hass, entry, QolsysPanel)
    set_watch(hass, entry.entry_id, watch)
    entry.async_on_unload(watch.stop)
    entry.async_on_unload(lambda: set_watch(hass, entry.entry_id, None))
    await watch.async_start()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Options: the disarm-automation option takes effect at once; any other option is
    # read by the controller at setup, so changing it reloads the entry (live test
    # 2026-12-12: the option alone needed a manual reload).
    setup_options = hass.data.setdefault(f"{DOMAIN}_setup_options", {})
    setup_options[entry.entry_id] = dict(entry.options)

    @callback
    def _forget_setup_options() -> None:
        setup_options.pop(entry.entry_id, None)

    entry.async_on_unload(_forget_setup_options)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


def _without_live_options(options: dict) -> dict:
    return {k: v for k, v in options.items() if k not in LIVE_OPTIONS}


async def _async_options_updated(
    hass: HomeAssistant, entry: QolsysPanelConfigEntry
) -> None:
    """Apply a disarm-automation change in place; reload for any other option."""
    setup_options = hass.data.get(f"{DOMAIN}_setup_options", {})
    before = setup_options.get(entry.entry_id, {})
    # The entity gets the disarm-automation option first, also when a reload follows
    # (review nit: until the reload finishes, the old id must not stay in force).
    async_dispatcher_send(
        hass,
        SIGNAL_DISARM_AUTOMATION.format(entry.entry_id),
        entry.options.get(OPTION_DISARM_AUTOMATION_ID) or None,
    )
    if _without_live_options(before) != _without_live_options(dict(entry.options)):
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return
    setup_options[entry.entry_id] = dict(entry.options)


async def async_unload_entry(
    hass: HomeAssistant, entry: QolsysPanelConfigEntry
) -> bool:
    """Unload a config entry.

    Home Assistant cancels the controller task (a config entry background task)
    once the platforms have unloaded. QolsysPanel.stop() is not awaited: it can
    hang for good while the controller waits to reconnect (upstream 79e61727e).
    """
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(
    hass: HomeAssistant, entry: QolsysPanelConfigEntry
) -> None:
    """Drop the stale-zone Repairs and timers saved for an entry that is being removed."""
    await async_remove_entry_data(hass, entry.entry_id)


async def async_remove_config_entry_device(
    hass: HomeAssistant,
    entry: QolsysPanelConfigEntry,
    device_entry: dr.DeviceEntry,
) -> bool:
    """Allow the device page's Delete only for a device the panel no longer lists.

    Our version of upstream dc5130c's manual half. Refuses (returns False)
    for the panel's own device, for any zone, partition or automation device
    the panel still reports, and whenever the answer cannot be trusted: the
    integration is not loaded, the controller is not connected, the panel
    lists no zones at all, or the device is of a kind we cannot look up (a
    ``camera`` device; the vendored library has no camera list, so unlike
    upstream nothing is called that does not exist). The stale-zone clock's
    "too many missing at once" share rule is deliberately not applied to a
    manual Delete (see ``panel_has_device``). Nothing here deletes; Home
    Assistant removes the device after a True.
    """
    unique_id = entry.unique_id
    controller = getattr(entry, "runtime_data", None)
    name = device_entry.name_by_user or device_entry.name or device_entry.id

    if unique_id is None or controller is None:
        _LOGGER.info(
            "Refusing to delete device %s: the Qolsys Panel integration is not"
            " loaded, so the panel cannot be asked whether it still has it",
            name,
        )
        return False

    has_it = panel_has_device(controller, unique_id, device_entry)
    if has_it is False:
        _LOGGER.info(
            "Deleting device %s (%s): the panel no longer lists it",
            name,
            device_entry.id,
        )
        if (watch := get_watch(hass, entry.entry_id)) is not None:
            await watch.async_forget(device_entry.id)
        return True

    _LOGGER.info(
        "Refusing to delete device %s (%s): %s",
        name,
        device_entry.id,
        "the panel still lists it"
        if has_it
        else "the panel is not connected, lists no zones, or this kind of"
        " device cannot be checked against it",
    )
    return False


async def async_migrate_entry(
    hass: HomeAssistant, config_entry: QolsysPanelConfigEntry
) -> bool:
    """Migrate old entry."""
    _LOGGER.debug(
        "Migrating configuration from version %s.%s",
        config_entry.version,
        config_entry.minor_version,
    )

    if config_entry.version > 1:
        # This means the user has downgraded from a future version
        return False

    if config_entry.version < 1:
        # 0.x -> 1.0: the disarm code option was split out of the arm code
        # option; carry over the old combined behavior.
        new_options = {**config_entry.options}
        new_options.setdefault(
            OPTION_DISARM_CODE,
            new_options.get(OPTION_ARM_CODE, DEFAULT_ARM_CODE_REQUIRED),
        )
        hass.config_entries.async_update_entry(
            config_entry, options=new_options, minor_version=0, version=1
        )

    if config_entry.version == 1 and config_entry.minor_version < 1:
        # 1.0 -> 1.1: disarming used to default to requiring no code, which made
        # the house one dashboard tap away from disarmed (audit C1). Force the
        # safe value on entries that predate the new default; it can be turned
        # back off in the integration options.
        new_options = {**config_entry.options}
        # An entry that never set the option was running without a disarm code
        # (review N7: the default here is about disarming, not arming).
        if not new_options.get(OPTION_DISARM_CODE, False):
            _LOGGER.warning(
                "Qolsys Panel now requires a user code to disarm. Add your codes to"
                " users.conf; you can turn the check off again in the integration"
                " options"
            )
        new_options[OPTION_DISARM_CODE] = True
        hass.config_entries.async_update_entry(
            config_entry, options=new_options, version=1, minor_version=1
        )

    _LOGGER.debug(
        "Migration to configuration version %s.%s successful",
        config_entry.version,
        config_entry.minor_version,
    )
    return True
