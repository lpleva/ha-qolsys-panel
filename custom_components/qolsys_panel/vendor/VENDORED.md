# Vendored `qolsys_controller`

Upstream: [EHylands/QolsysController](https://github.com/EHylands/QolsysController),
PyPI package `qolsys-controller`, **version 1.8.6 plus three fixes from 1.9.x,
the camera snapshot feature from 1.11.0, the `garageTilt2` sensor group from
1.12.5, the six emergency zone statuses from 1.12.7, four zone availability
helpers from 1.13.3b3, the partition fixes from 1.13.4 and 1.14.0, the
pairing-server stop fix from 1.14.0, and the message, table and reconnect fixes
from 1.17.0 and 1.18.0**
(1.7.1 vendored 2026-09-07; the 1.7.2 and 1.8.0 changes applied 2026-09-12 from
the PyPI wheels; 1.8.6 on 2026-09-19; three 1.8.7 to 1.9.13 fixes on 2026-10-09;
the 1.11.0 camera code on 2026-10-10; the 1.12.5 sensor group on 2026-10-27;
the 1.12.7 statuses on 2026-11-07; the 1.13.3b3 helpers on 2026-11-21; the 1.13.4 and 1.14.0 fixes on 2026-12-19; the 1.17.0 and 1.18.0 fixes on 2026-12-26, see "Upstream versions" below), taken from the
`qolsys_controller-1.7.1-py3-none-any.whl` wheel published on PyPI.
License: MIT, kept verbatim at `qolsys_controller/LICENSE`.

## Why it is vendored

The September 2026 security audit of this integration found seven defects whose
fix lives inside the library rather than in the integration: the file modes of
the PKI material (H2), the pairing server accepting any client (H1), the
`@SECLEVEL=0` cipher string (M3), the missing observer notification on the
`RECONNECTING` transition (M2), blocking filesystem I/O on the event loop (M5),
cleartext user codes (H3, L5), the unauthenticated MQTT-bridge disarm path (M8),
and the commented-out safety-zone guard (L1). Shipping a patched copy is the
only way to get those fixes onto a panel that guards a house without waiting on
an upstream release, so the PyPI dependency was dropped from
`manifest.json` and the code moved here.

Keep the copy close to upstream: every deviation is listed below, and a future
upgrade should re-apply exactly this list on top of the new upstream source.

## Changes made while vendoring (no behavior change)

1. **Import rewrite.** 60 modules used absolute imports (`from
   qolsys_controller.x import y`). Rewritten to package-relative imports
   (`from .x import y`, `from ..x import y`) so the package works at its new
   dotted path `custom_components.qolsys_panel.vendor.qolsys_controller`.
2. **`mqtt_bridge/broker.py`**: the amqtt plugin is selected by dotted path
   string, which moved with the package. Now built from `__package__`.
3. `qolsys_controller-1.7.1.dist-info/` was not copied; the LICENSE from it is
   kept at `qolsys_controller/LICENSE`.
4. The vendored tree is excluded from this repo's ruff and mypy configuration
   (`pyproject.toml`, `mypy.ini`): it is upstream code in upstream style, and
   linting it would bury the audit fixes in restyling noise.

## Dependencies

The library's own requirements are now declared directly in
`custom_components/qolsys_panel/manifest.json`: `aiofiles`, `aiomqtt`,
`paho-mqtt` (aiomqtt's transport), `cryptography`, `passlib` and `zeroconf`.

`mqtt_bridge/broker.py` and `mqtt_bridge/auth_plugin.py` additionally need
`amqtt`, which upstream ships as the optional `bridge` extra. It is deliberately
NOT declared: the broker is disabled and the modules that import `amqtt` are
imported lazily (`broker.py::_import_amqtt`) or not at all. `auth_plugin.py` is
therefore the one vendored module that cannot be imported, which is expected -
only amqtt's plugin loader ever loads it, by dotted path.

`passlib` must stay declared even though the new `user_codes.py` uses stdlib
`hashlib`: `mqtt_bridge/bridge.py` imports it at module scope and `controller.py`
imports that module.

**Decision on deleting `mqtt_bridge/` (review N8).** 1,240 lines that cannot run,
containing a disarm path, is dead weight in code that guards a house, and
deleting the package (plus the `MqttBridge` import in `controller.py`) would
close M8 by construction rather than by three guards, and drop `passlib` from
the manifest. Kept for now: it is a large deviation to re-apply at every
re-vendor, and the three guards (both settings pinned off with a startup check,
the broker certificate pinned, the disarm path requiring a valid code) are
tested. Revisit at the next upstream re-vendor, when the deviation can be judged
against the new upstream layout.

## Audit fixes applied to the vendored copy

Each entry names the audit ID; see the repository CHANGELOG for the matching
commit.

### H2 - PKI material was world readable (0o644) and went into every backup

New module `qolsys_controller/file_permissions.py`: `set_mode`, `secure_file`
(0o600), `secure_directory` (0o700) and `secure_tree` (a repair pass).

- `pki.py`: chmod the per-MAC subkeys directory 0o700 and the `.key`, `.cer`,
  `.csr` and MQTT-bridge key/cert files 0o600 right after writing them; new
  `QolsysPKI.secure_existing_material()`.
- `pairing_server.py`: same for the `.secure` client certificate and the
  `.qolsys` pinned CA.
- `settings.py::check_config_directory`: chmod the pki and mqtt_bridge
  directories 0o700.
- `controller.py::config_task`: run `secure_existing_material()` on startup so
  installations paired before this fix are repaired, not just new ones.

`secure_tree` and `set_mode` refuse to act through a symlink (review N1), so a
link planted in the PKI directory cannot make the startup repair pass chmod a
file elsewhere.

The three PKI files are written and then chmodded, so each exists at the umask
default for an instant. Left that way on purpose (review N9): the containing
directory is 0700 by then, so nothing can traverse to the file during the
window, and reworking three `aiofiles` writes into `os.open(..., 0o600)` buys
nothing that the directory mode does not already give.

Residual: the private key is still stored unencrypted (PKCS#8, `NoEncryption`).
Encrypting it needs a passphrase kept outside `/config`, which changes the
pairing format and cannot be validated without a panel. A `/config` backup taken
by a user who can already read files as the Home Assistant user still contains
the key.

### H3 / L5 - user codes were stored in cleartext and compared with `==`

New module `qolsys_controller/user_codes.py`: PBKDF2-HMAC-SHA256, 210,000
iterations, 16-byte random salt, stored as
`pbkdf2_sha256$<iterations>$<salt>$<hash>`, verified with
`hmac.compare_digest`.

- `users.py`: `QolsysUser.user_code` becomes `user_code_hash`; the cleartext
  code is never held in memory.
- `panel.py::read_users_file`: chmods users.conf 0o600, rejects malformed rows
  with `QolsysConfigError` (an unguarded `user.get()` used to store `None`, and
  a stored `None` then matched a `None` lookup), hashes any hand-written
  cleartext `user_code` and rewrites the file in place through a temporary file
  that is chmodded before the rename.
- `panel.py::check_user`: constant-time verification, and it checks every user
  instead of returning at the first match, so the answer does not depend on
  position in the list.
- `commands/panel.py`: `check_user` now derives a KDF, so both call sites run it
  with `asyncio.to_thread` rather than on the event loop.

A malformed row is logged, counted (`QolsysPanel.users_file_malformed_rows`) and
skipped rather than raising (review N4): raising failed the config entry and took
every entity with it, and losing the zone sensors and the alarm state because of
a typo in one code is worse than losing that one code. A file that is not
readable JSON still raises. A file with a malformed row is never rewritten, so
the line the operator has to fix is still there afterwards.

Residual: a 4-digit code has 10,000 possibilities, so a stolen users.conf is
still brute-forceable offline; the hash costs an attacker roughly 25 ms per
guess and removes the cleartext. The panel still receives only a user id, so
this validation is enforced by Home Assistant and never by the panel (audit C1).

### M8 - the disabled MQTT bridge carried an unauthenticated disarm and CERT_NONE TLS

- `mqtt_bridge/client.py`: the broker TLS context was
  `create_default_context()` with `check_hostname = False` and
  `verify_mode = CERT_NONE`, so any host could impersonate the broker. It now
  pins the bridge certificate written by `create_mqtt_bridge_certificates`
  (`CERT_REQUIRED`, `cafile=mqtt_bridge.cer`), hostname checking still off
  because that certificate has no SAN.
- `mqtt_bridge/client.py::_cmd_disarm`: refuses a payload with no `user_code`
  and validates the code against the panel database before disarming, whatever
  `check_user_code_on_disarm` says. Two new error responses,
  `user_code_required` and `invalid_user_code`.
- `settings.py`: `_mqtt_bridge_enabled` now defaults to `False`.

The integration additionally pins both bridge switches off in
`async_setup_entry` and refuses to start if they do not hold.

Residual: none of this path is exercised by the integration and it cannot be
tested without a broker, so the changes are defence in depth behind a bridge
that stays off.

### H1 - the pairing server authenticated no one

**Not fixed in full, and deliberately so.** The audit's preferred fix
(`verify_mode = CERT_REQUIRED` with the panel CA pinned) needs something to pin
before pairing has happened, and the vendor protocol offers nothing: the panel
presents no client certificate, and the CA it will use is exactly what pairing
fetches. Requiring a client certificate would make every pairing fail, and
inventing a challenge the panel does not implement is not something that can be
designed without a panel to test against. `verify_mode` therefore stays
`ssl.CERT_NONE`, with the reason written at the call site.

What was implemented instead, all in `pairing_server.py`:

- **One peer per window.** The first address that connects owns the pairing
  window; a connection from any other address is refused for the rest of it. A
  retry from the same address is still allowed, because a panel that drops
  mid-exchange must be able to come back.
- **Expected-address check.** When `settings.panel_ip` is already known, only
  that address may pair at all. That covers both the existing-PKI re-pair path
  and, since review B2, the common case: DHCP/zeroconf discovery stores the
  panel's address before the menu is shown, and the config flow now hands it to
  the pairing server. It is empty only on a manual add with no discovery, where
  the check stays off.
- **The peer is logged**, at warning level, with a "confirm this is your panel"
  note, so the address is in the log the operator reads after pairing.
- **The listener is bound only for the pairing window**: new `_close_listener()`
  closes the accepting socket the moment pairing completes, fails or times out,
  instead of leaving it bound until the controller stops the server.
- **The material is validated before it is written**: the signed client
  certificate must parse as X.509 and must carry the public key from our own
  CSR (`_validate_client_certificate`), and the `.qolsys` file that becomes the
  pinned trust anchor must parse as X.509 (`_validate_panel_ca`), which is
  logged with its subject, issuer and serial. Whether the client certificate
  verifies against that CA is logged as a warning rather than enforced: a panel
  that signs through an intermediate would fail the check, and breaking pairing
  on an unverifiable guess is worse than reporting it.

The config flow now tells the user to pair on a trusted network and to check the
logged address (`strings.json` **and** `translations/en.json` - Home Assistant
serves a custom integration's config-flow text from the translation file, so a
notice that lands only in `strings.json` is never shown; `test_translations.py`
keeps the two identical).

**Residual risk.** An attacker already on the LAN who connects during the
pairing window, before the panel does, still becomes the device Home Assistant
pairs with, unless the panel IP was known in advance - which it now is whenever
discovery found the panel. The certificate validation does not help against this
attacker: winning the race lets them sign our own CSR with their own CA, which
passes every check, and their chain is self-consistent so the CA cross-check
logs nothing. The expected-address check is the control that stops it. `settings.pairing_timeout`
is left at 180 s: shortening it trades a smaller window against a user who
cannot reach the wall panel in time, and that tradeoff cannot be measured
without the hardware. Pair on a quiet network, then check the pairing address in
the log and the stored `panel_ip`.

### M2 - the CONNECTED -> RECONNECTING transition emitted no notification

`controller.py::set_controller_state` now calls `notify_panel_status_update()`
itself, after the new state is committed and the condition released, and the two
callers that used to notify by hand no longer do: the one in the `finally` block
ran while the state still read CONNECTED, and entities went unavailable only
because a deferred state write happened to land after the flip.

Entities are unavailable whenever the controller is not CONNECTED, so this makes
"the panel is unreachable" deterministic instead of a scheduling accident.

`observable.py` gained a per-observer guard (review N6): notification now
happens on the reconnect path, where `run_supervised` catches only
`CancelledError`, so an observer that raised would stop the controller
reconnecting while entities sat on their last written state. Each callback is
delivered inside a try/except that logs and continues.

### M5 - blocking filesystem I/O on the event loop

`controller.py::config_task` called `settings.check_config_directory()`
(four `is_dir()` probes, up to four `mkdir(parents=True)` and eight `resolve()`
calls) and `pki.auto_discover_pki()` (`os.scandir`) directly on the loop, right
next to a `read_users_file` that was correctly wrapped. Both now run through
`asyncio.to_thread`.

### M3 - TLS to the panel ran at security level 0

`controller.py::mqtt_open_transport_task` now sets
`DEFAULT:@SECLEVEL=1` instead of `DEFAULT:@SECLEVEL=0`. The rest of that context
is unchanged and was already sound: `CERT_REQUIRED` against the pinned `.qolsys`
CA, `minimum_version = TLSv1_2`, and `tls_insecure=True` only turning off
hostname checking.

Residual: not verified against a physical panel. SECLEVEL=1 still accepts the
SHA-1/2048-bit chain these panels are documented to present; if a panel does
fail the handshake, the OpenSSL error appears as a QolsysSslError in the log and
the exact message should be recorded here before the level is lowered again.

### L1 - the open-safety-zone arming guard was commented out

`commands/panel.py::arm` built `open_safety_zones` and then used it only inside
a comment, so the panel armed with an open smoke, CO or water sensor and no
warning anywhere. The guard is restored: open safety zones raise
`QolsysZoneBypassError`, which the integration already surfaces as
"Zone bypass required".

Residual: a safety zone genuinely cannot be bypassed on these panels, so this
is the behavior the code intended; if a specific panel disagrees the error names
the zones, which is enough to tell.

Fork change, 2026-12-18 (Lukas): which zones the guard counts is narrowed to
life safety. Upstream's list also held `localsafety`, `safetymotion`,
`reportingsafety` and `delayedreportingsafety`, the panel's chime-only and
24-hour contact and motion groups; the house's PG9303 window sensors (zones
21-32) are `localsafety`, so an open window refused every arm from Home
Assistant ("Could not arm away, these safety zones are not clear: Master
Bedroom Bathroom (open)") while the panel itself, with Auto Bypass on, arms over
it. Chime-only window sensors are not life safety: those four groups left
`SafetyZoneSensorGroup`, so an open window or door contact in one is bypassable
like any other (it goes out in `bypass_zoneid_set` and the panel skips it), and
Home Assistant tells the phones after the fact (Leo's automation
`notify_armed_with_window_open`). Smoke, heat, CO, water and high temperature
still refuse: by group (`smoke_heat`, `co`, `WaterSensor`,
`Water_Non_Reporting`, `High_Temp_Non_Reporting`) and, new, by detector type
(`SafetyZoneSensorType`), so a detector filed under one of the four groups still
counts. Tests: `test/test_vendor_window_zones_arm.py`.

### Residual: disarming from Home Assistant needs `users.conf` to exist

Added after review (residual 9). The C1 default means a fresh install refuses
every disarm until the operator creates `config/qolsys_panel/users.conf`, and
`read_users_file` returns quietly when the file is absent, so nothing used to
explain it. Failing closed is right for an alarm and the physical panel is
unaffected, but it is the change most likely to be experienced as "the
integration broke", so the integration now logs a warning and raises a repair
issue naming the file (`__init__.py::_async_report_user_codes`), and the README
says it in the user-codes section.

### Residual: arming now fails with an open safety zone

The L1 guard is a behavior change users meet in normal life: a wet water sensor
or a smoke detector in fault stops arming, where earlier versions armed silently.
The error names the zones, and the README's alarm-entity description says so.


## 2026-09-07 follow-up: SECLEVEL back to 0 (M3 reverted)

The first pairing against a real IQ Panel failed the post-pairing TLS connection with `[SSL: CA_MD_TOO_WEAK] ca md too weak` at `load_cert_chain`: the panel's CA uses a digest that OpenSSL security level 1 rejects. `controller.py` is back to `DEFAULT:@SECLEVEL=0`, as upstream ships. Residual: level 0 permits weak signature digests and small keys in general; what protects this connection is the pin to the panel's own CA saved at pairing, the TLS 1.2 floor, and the LAN-only path. A firmware that moves the panel CA to SHA-256 would allow level 1 again.

## Upstream versions taken after the initial vendoring

- **1.7.2 to 1.8.0 (applied 2026-09-12):** `commands/panel.py` gains
  `change_master_volume_level` (0 to 15) and `change_doorbell_volume_level`
  (0 to 7), `panel.py` reads the `PANEL_VOLUME` and `VOLUME_DOORBELL` settings,
  and `automation_zwave/device.py` stops after the first matching service per
  endpoint and adds a default outlet service for an endpoint it has no service
  for. **Not taken:** 1.7.2's two new database tables (`table_yale_auth_ids.py`,
  `table_ime_data.py`, registered in `database/db.py`). Upstream declares them
  implemented with a single `_id` column and `_report_new_columns = True`, so
  every row the panel sends would log four "New column found ... Please Report"
  warnings at each load. This fork keeps those two tables in
  `UNUSED_TABLE_URIS` (skipped at debug level, 1.7.8), which reads nothing from
  them either. Revisit if upstream fills in their columns.
- **1.8.7 to 1.9.13 (reviewed 2026-10-09, three fixes taken):** the git tags
  `v1.8.6..v1.9.13` of EHylands/QolsysController, 43 files, 2,656 lines added
  (the 1.9.13 wheel on PyPI is byte-identical to the tag). **Taken**, all in
  code already vendored here: `automation/device.py` computes the device's own
  endpoint once as `int(end_point) if end_point.isdigit() else 0` and guards
  the ten `is_main_endpoint_service` comparisons with `self.end_point and`, so
  a device row with a blank END_POINT no longer raises `ValueError` in the
  constructor; `automation/service_thermostat.py::_set_hvac_modes_from_bitmask`
  accepts the bitmask as a list as well as a string (upstream issue #129,
  pairing failed with a thermostat that reports a list);
  `automation_zwave/service_light.py` drops a third argument from a two-slot
  `LOGGER.error` call, which made the logging module print its own error
  instead of the message. The manifest's cryptography cap moves from `<=50.0.0`
  to upstream's `<=50.0.2` (HA 2026.9.4 pins 48.0.1; the cap only matters when
  HA moves past 50.0.0). **Not taken:** the Z-Wave Central Scene feature
  (`automation/service_central_scene.py`,
  `automation_zwave/service_central_scene.py`, the MultiChannel and
  CentralScene commands in `commands/zwave.py`, the `enum_zwave` additions,
  `automation_zwave/device.py` report parsing, the
  `AUTOMATION_CENTRAL_SCENE_EVENT` notification) and the Alarm.com thermostat
  service (`automation_adc/service_thermostat.py`, `enum_adc.py`, the
  `commands/adc.py` changes, the ADC services' `is_main_endpoint_service`
  flags), together about 1,300 lines of new panel-command and report-parsing
  code for hardware this panel does not have (no automation devices are
  paired); the IQ Panel 2+ Z-Wave thermostat round-trips (`thermostat_*_get`
  commands and the preemptive state writes in
  `automation_zwave/service_thermostat.py`), same reason; the
  `node_battery_level_value` accessor (cosmetic); and the rewrite of every
  `except (A, B):` to the Python 3.14-only `except A, B:` form, which changes
  no behavior (upstream's `requires-python` is now `>=3.14`; the vendored copy
  keeps the parenthesized form every Python reads). Revisit the skipped
  features if a Z-Wave scene controller or an Alarm.com thermostat is ever
  paired to the panel. Upstream had also tagged 1.10.0 by review time; the
  integration upstream pins 1.9.13, so 1.10.0 was not reviewed.
- **1.10.0 and 1.11.0 (reviewed 2026-10-10, the camera feature taken):** the
  git tags `v1.9.13..v1.11.0`, 29 files, 1,056 lines added, of which 317 are
  tests. 1.10.0 is "support Python 3.12 and 3.13": it puts the parentheses
  back on every `except (A, B):` that 1.9.x had rewritten to the 3.14-only
  form, which is exactly what the vendored copy had kept, so **already here**;
  its `controller.pki` property is not taken (nothing uses it). 1.11.0 is the
  camera snapshot (upstream PR #77), **taken as upstream wrote it** with only
  the import rewrite: new `commands/camera.py` (`CameraCommands.capture_snapshot`
  and `cleanup_snapshot`), new `media_picture.py` (`QolsysPicture`, an
  observable holding the JPEG bytes, notifying `QOLSYS_PICTURE_UPDATE`), new
  `database/table_camera_request.py` registered in `database/db.py`,
  `commands/panel.py` gains `capture_photo`, `delete_photo`, `photo_exists`,
  `download_photo` and the generic `database_remote_insert/read/delete`,
  `mqtt_command.py` gains `MQTTCommand_CameraService` (IPC service
  `qcamservice`), `enum_qolsys.py` the `CameraServiceTransactionType` and
  `PhotoDirectory` enums, `errors.py` `QolsysSnapshotError`, `state.py` the
  `picture_peek_in` attribute, and `commands/service.py` the `camera` handle.
  Upstream's 22 tests are carried as `test/test_vendor_camera.py`.

  Audit of what the feature does on the wire: everything goes over the
  existing paired, CA-pinned MQTT connection to the panel; no new host, port
  or dependency. A capture is (1) a `database` insert of one row into the
  panel's `camerarequest` content provider with `user_id=-2`, firmware 2.8.1's
  local-only sentinel that stops the panel forwarding the photo to Alarm.com,
  (2) an IPC `CAPTURE_PIC` call, (3) polling the row for the filename the panel
  chose, (4) a `photoFrameImageDownloadRequest` that returns the JPEG as base64
  (capped at 8 MB, validated as base64 and as a JPEG by its start and end
  markers), then (5) an IPC `DELETE_PIC` of `../PeekInPhotos/<filename>` and a
  `database` delete of the row, each verified by read-back. The filename is
  checked against `<request_id>_<digits>.jpg` before it is used in a delete,
  the request id is a UUID the library generated, and `cleanup_snapshot`
  refuses a request id that is not a UUID, so the selection strings built by
  f-string cannot carry anything else. Logging: the request id, directory and
  filename at DEBUG, never the image; the full-payload MQTT debug line in
  `controller.py` is gated by `settings.log_mqtt_messages`, which the
  integration pins to False at setup. The generic `database_remote_*` commands
  are a powerful primitive (any content-provider URI on the panel); they are
  used by the camera code only and nothing in the integration exposes them.
  Residuals: the protocol was verified upstream on an IQ Panel 2+ with
  firmware 2.8.1 only; each capture is a flash write and a delete on the panel,
  so upstream's guidance of at most one every 30 to 60 seconds applies to
  automations; `photo_exists` downloads the whole file to answer. The
  `camerarequest` table is registered with `_report_new_columns = True`, so a
  column this firmware adds would log a "Please Report" warning once per load,
  the same as every other table.
- **1.11.1 to 1.12.5 (reviewed 2026-10-27, one fix taken):** the PyPI sdists
  `qolsys_controller-1.11.0.tar.gz` through `-1.12.5.tar.gz`, all ten
  downloaded and diffed release by release (the integration upstream pins
  1.12.5 since its 1.12.0). The library delta is 18 files, 430 lines added and
  132 removed, plus 13 new Z-Wave service test files. Before diffing, the
  vendored copy was compared with pristine 1.11.0 (imports normalized on both
  sides): every difference is an entry on this page, so the baseline holds.
  **Taken:** `enum_qolsys.py` gains `ZoneSensorGroup.GARAGE_TILT_2 =
  "garageTilt2"` (1.12.5, upstream #102). A zone the panel puts in that group
  used to log an ERROR with a traceback from the `sensorgroup` setter whenever
  the group was set (the setter only validates on a change) and an "Unknown ZoneSensorGroup, please report" warning on every event
  dict, and its `group` read as the raw string instead of `garage_tilt_2`. It is
  not in `SafetyZoneSensorGroup`, so the L1 guard decides exactly as before.
  Tests in `test/test_vendor_zone_sensor_groups.py` (the unknown-group path is
  pinned too, so a value the library has never seen still gets reported).
  **Not taken**, by release:
  - 1.11.1, 1.12.0, 1.12.1, **IP cameras**: new `camera_ip.py`
    (`QolsysIpCamera`, an observable with press and motion events), `panel.py`
    reads the `IP_CAMERA_LIST` panel setting into camera objects and hands the
    doorbell event's `cameraId` to the matching camera, `state.py` keeps the
    list with add/delete/sync and a debug dump, `enum_qolsys.py` the
    `CAMERA_ADD`, `CAMERA_DELETE`, `CAMERA_PRESS_EVENT` and
    `CAMERA_MOTION_EVENT` notifications. No IP camera is paired to this panel
    (the house's cameras are UniFi Protect, in Home Assistant directly).
  - 1.11.1, 1.11.3, 1.12.0, `controller.py`: on every connect, a
    `database_remote_read` dump of the IQ camera table (1.11.1, removed in
    1.11.2), then of the thermostat, Z-Wave node and automation tables (1.11.3,
    commented out in 1.12.0). Debug scaffolding that would have logged whole
    panel tables at DEBUG; the commented block left in 1.12.5 is not carried.
  - 1.11.2: `"extras"` in the automation device's `to_dict` (no automation
    device is paired).
  - 1.11.3, 1.12.2, 1.12.4, **Z-Wave thermostat**: new
    `thermostat_mode_supported_get`, `thermostat_fan_mode_supported_get` and
    `thermostat_operating_state_get` commands, the `parse_command_42`
    operating-state report with nine new `ThermostatOperatingState` values and
    an `hvac_action` setter, the IQ2+ preemptive setpoint/mode/fan writes
    commented out, `round()` for the setpoint. Also from 1.12.2: `update_raw`
    rewritten to call `commands.zwave.*_get` helpers (new `barrier_operator_get`
    and `doorlock_get`), `switch_binary_get` accepting an outlet, an outlet
    guard in multi-channel discovery, and the Z-Wave light trusting
    `extras["LEVEL"]` only while on. No Z-Wave device is paired to this panel;
    revisit with the Central Scene and ADC thermostat items above if one is.
  - 1.12.1: `state.py` sorts automation devices by `int(virtual_node_id)`
    instead of as strings (ordering only; no devices).
  - 1.12.3, **Force Arm**: `commands/panel.py::arm` gains `force_arm`, which
    with `AUTO_BYPASS == "false"` bypasses the open zones instead of raising
    `QolsysZoneBypassError`; `partition.py` gains the one-shot
    `command_force_arm` flag. Declined by Lukas: the whole point of that
    refusal is that an open door stops the arm until someone looks. The hunk
    sits in the AUTO_BYPASS branch directly under the L1 safety-zone guard and
    leaves it alone, so nothing here would have undone the audit fix either way.
  - 1.12.3, **locks** (upstream #86): the Z-Wave, PowerG and Zigbee
    `service_lock.py` no longer return early when the cached state already
    reads locked/unlocked (IQ Panel 2 dropped commands as "already locked"),
    PowerG and Zigbee fix a bare `self.automation_device.notify` that never
    called anything, and the Z-Wave lock reports `supports_jam`, sets
    `is_jammed` from the status "jammed" and asks for a `doorlock_get` report
    after each command on an IQ2+. The house's four locks are Matter devices
    Home Assistant drives over Thread; none is paired to the panel. If one ever
    is, note that without the early return every lock/unlock call from HA
    sends a radio command even when the state already matches.
  - 1.12.3, `automation_zwave/service_outlet.py`: deletion of a commented-out
    block; `pyproject.toml`, CI workflows, changelog templates: metadata.

  Checklist over the whole delta: no new host, port, package or dependency; no
  logging of codes, keys or certificates (the camera code logs camera ids and
  names at DEBUG); no blocking I/O on the loop; one swallowed exception
  (`get_ip_camera_list_from_settings` turns a bad `IP_CAMERA_LIST` JSON into a
  warning), in declined code; nothing touches keys, certificates or pairing;
  nothing undoes an audit fix.
- **1.12.6 (reviewed 2026-10-31, written our own way, not taken):** one
  commit (upstream library #104, `834e50d`), which adds `QolsysZone.is_on()`
  and `is_trouble()` for the integration's 687ab08 (#170). The 1.12.6 sdist as
  a whole still ships `commands/panel.py::arm` with the L1 safety-zone guard
  commented out (plus the 1.12.3 Force Arm bypass), so the library copy is not
  replaced. Instead `enum_qolsys.py` gains two frozensets next to
  `TroubleZoneStatus`, `OnZoneStatus` {Open, Alarmed, Activated, Active,
  Occupied} and `ConnectionTroubleZoneStatus` {Unreachable, Failure, Not
  Networked, Trouble, Synchronizing, disconnected}, and `zone.py` gains the two
  one-line methods that read them. Same membership as upstream's; the sets are
  named and exported so a test can check every `ZoneStatus` is classified on
  purpose. `TroubleZoneStatus` (the arm-readiness list the L1 guard walks) is
  untouched and nothing new reads it. Tests in
  `test/test_vendor_zone_status.py`; `test/test_vendor_arm_guard.py` gains
  real-zone cases so the guard is re-proven on this exact tree.
- **1.12.7 (reviewed 2026-11-07, half taken):** one change, `zone.py::is_on()`
  (the integration upstream pins it in 210f79f). Its `commands/panel.py` is
  byte-identical to 1.12.6, so the L1 guard is still commented out there and
  the library copy is still not replaced. **Taken, in `enum_qolsys.py`'s
  `OnZoneStatus`:** the six emergency statuses now read on (`Fire Emergency`,
  `Police Emergency`, `Auxiliary Emergency`, `Silent Police Emergency`,
  `Silent Auxiliary Emergency`, `High Temp Alert`). They are the panel's own
  alarm words for a zone that tripped, and a zone in one of them used to read
  off in Home Assistant while the panel sounded. **Not taken (Lukas, 2026-11-07):**
  1.12.7 also drops `Active` from the on set and adds `Inactive`. On this panel
  `Active` is a motion sensor seeing motion (the 1.10.0 reading, kept since)
  and `Inactive` is the same sensor at rest, so the fork keeps Active on and
  Inactive off. `ConnectionTroubleZoneStatus` (behind `is_trouble()`) and
  `TroubleZoneStatus` (the arm guard's list) are untouched; the six words are
  in neither, so arming and the Status sensor decide exactly as before. The
  integration's keypad list (`binary_sensor.py::KEYPAD_PROBLEM_STATUS`, not
  library code) gets the same six words so an IQ Remote panic reads on. The
  classification table in `test/test_vendor_zone_status.py` says so per status.
- **1.13.3b3 (reviewed 2026-11-21, four helpers written our own way, not taken):**
  the integration's cb11be0 (#183/#184, approved by Lukas 2026-11-21) pins
  1.13.3b3 for four `QolsysZone` methods: `is_tampered()` (status Tampered),
  `is_available_reading()` (not `is_trouble()`: battery, AC, dBm and PowerG
  readings are current), `is_available_status()` (not in trouble, not
  tampered, not Unknown: the open/closed state is known) and
  `is_available_tamper()` (tampered, or the status is known). They are added to
  our `zone.py` with the same meaning; our `is_trouble()` reads
  `ConnectionTroubleZoneStatus`, the same six statuses as upstream's inline set.
  The library copy is still not replaced: 1.13.3b3's `commands/panel.py::arm`
  collects `open_safety_zones` and never refuses on them (audit L1 still off)
  and keeps the Force Arm bypass. `TroubleZoneStatus` and the arm guard are
  untouched. Tests in `test/test_vendor_zone_availability.py` (every
  `ZoneStatus`) and `test/test_zone_availability.py` (the entities).
  Inherited, unchanged: with the Motion sensor delay option on (off by
  default), `delay_zone` overwrites a motion zone's status with Idle after
  `motion_sensor_delay_sec` (310 s by default) whatever the status was, so a
  lost or tampered motion zone is unavailable for about 5 minutes and then
  reads available and Idle. Upstream 1.13.3b3 behaves the same.
- **1.13.4, partly taken (reviewed 2026-12-19; upstream integration
  4c966d2):** the PyPI sdists 1.13.3 and 1.13.4 diffed. **Taken, written our
  own way:** `partition.py::QolsysPartition.__init__` called
  `append_alarm_type()` before `_quick_exit_state`, `_quick_exit_delay`,
  `_quick_exit_start_time` and the `_command_*` fields existed, so a partition
  whose data already held alarm types (the panel in alarm when Home Assistant
  connects or reconnects) raised `AttributeError` out of `to_dict_event()`
  and stopped the controller while the alarm sounded. The call now comes last,
  and the partition sends one update. In `panel.py`, an unknown
  `SYSTEM_STATUS` or `ALARM_STATE` in the update and insert paths, and an
  unknown alarm type, `ALARM_STATE` or `QUICK_EXIT_STATE` in
  `get_partitions_from_db`, used to raise; each now goes through one helper,
  `enum_qolsys.py::known_or()` (also used by the partition constructor),
  which logs an ERROR with the partition id, the field and the value only and
  falls back (alarm type to `EMPTY`, which `append_alarm_type` reads as
  Police Emergency, the same as the insert path already did; the rest to
  `UNKNOWN`). Our improvement over upstream: an unknown `SYSTEM_STATUS` in the
  partition constructor (the load path) falls back to `UNKNOWN` the same way.
  Read-only state reporting; nothing sent to the panel changes, and the tests
  assert no command goes out. Tests:
  `test/test_vendor_partition_unknown_values.py`. **Not taken:** the
  library's `cryptography` upper-bound bump (the manifest pins
  `cryptography` itself).
- **1.14.0, partly taken (reviewed 2026-12-19; upstream integration 2198cd2):**
  the library delta 1.13.4 to 1.14.0 read in full. **Taken, written our own
  way:** `pairing_server.py::handle_client` keeps the connected panel's writer
  (`_client_writer`) and clears it in `finally`; `stop()` calls
  `transport.abort()` on it right after `_closed = True` and before cancelling
  the server. `asyncio.Server.wait_closed()` waits for every open connection
  and the handler's reads have no timeout, so a panel that connected and went
  silent mid-pairing could hold `stop()` (pairing timeout, config flow cancel)
  forever. A connection `stop()` closed now logs one DEBUG line instead of a
  "Pairing failed" traceback, and keeps an error already recorded (the pairing
  timeout's) instead of replacing it with the cut-short read; with none, it
  records "Pairing stopped before the panel completed the exchange", so
  `wait_until_paired()` never reads a shutdown as paired. The one-peer rule, the expected-address check
  and which panel is accepted are unchanged (audit H1). Tests in
  `test/test_vendor_pairing_server.py`: a silent TLS client on loopback,
  `stop()` back within 5 s, no ERROR or traceback, the writer cleared.
  **Not taken:** Z-Wave shade (cover) support and the Z-Wave device class table
  (no Z-Wave device is paired to this panel; revisit if one is); the IQ Hub
  (`rk68_qls_cnt`) panel type (hardware we don't have; an unknown type already
  reads UNKNOWN); upstream's new DEBUG logging of raw partial pairing bytes and
  of the text before the certificate (pairing data the audit keeps out of the
  log); the DEBUG lines naming users.conf's path and each user id; the
  library's `cryptography` bound bump; a type annotation.
- **1.17.0, partly taken (reviewed 2026-12-26; upstream integration 0936006):**
  **Taken, written our own way:** `controller.py::mqtt_listen_task` hands each
  message to the new `_handle_message()` and skips one that raises, with one
  WARNING (topic and exception type; upstream logs the traceback, whose text can
  quote the message). `run_forever` always ends STOPPED, through SHUTTING_DOWN
  (CONNECTED to STOPPED is not a valid transition, and the error was swallowed).
  `panel.py`: `TIMER_LONG_EXIT_DELAY` and `PANEL_SCENES_SETTING` read their own
  row; the user ids left the debug dump. **Ours, on top:** `zone.py` ends its
  batch in a `finally`, so a zone message that fails halfway still announces what
  it applied, and an unknown sensor type in an update keeps the known one
  (`is_safety()` reads it); `errors.py::QolsysSqlError`, `table.py::insert` and
  the catch-all debug lines in `panel.py` log names, never values (the `user`
  table has a `userPin` column); a malformed `users.conf` entry is logged by its
  number (it can hold a cleartext code). Tests: `test/test_vendor_bad_messages.py`,
  `test/test_vendor_panel_settings.py`. **Not taken:** the 0600 file modes
  (already here, audit H2), the `stop()` rewrite (nothing calls `stop()`), the
  MQTT-bridge and CLI fixes (the bridge is pinned off, audit M8), the debug-line
  cleanup and the new debug line with the users file path.
- **1.18.0, partly taken (reviewed 2026-12-26; upstream integration 521b46b):**
  **Taken, written our own way:** `database/table.py`: an insert is an upsert of
  the columns received, a missing id is stored as NULL (0 is an id), an update
  with no known column is skipped, and `_selection_arguments()` passes arguments
  only for a "?"; `db.py::get_alarm_type` passes the partition id as a tuple;
  `panel.py::_apply_quick_exit_state()` serves the update and the insert;
  `run_supervised` treats `QolsysMqttError` like aiomqtt's own error;
  `commands/camera.py` turns it into `QolsysSnapshotError`. **Different from
  upstream:** an empty sync (missing, or no row of a table we read) also fails
  the connection (`QolsysDB.has_rows()`, `QolsysPanel.load_database`), where
  upstream keeps the copy and shows it as current, and a sync that cannot be
  read does the same instead of ending `run_forever`; "primaryDisconnect" only
  logs a WARNING, where upstream reconnects after at least 10 s. **Ours, on
  top (review, 2026-12-26):** a sync with no zones while zones are stored counts
  as empty (`QolsysDB.has_zones()`; the cost: a panel whose last zone was really
  removed keeps reconnecting until a reload); `load_db` runs
  in one transaction, rolled back when the answer cannot be read, and the
  connection is otherwise in autocommit, so a write SQLite refuses leaves no
  transaction open and nothing waits on a lock; an update whose `_id` belongs to
  another row applies its other columns; `zone.py` never lets Unknown replace a known
  sensor type, or a status that is not ready to arm, since a resync rebuilds an
  unreadable word as Unknown and the L1 guard would lose the detector; a live
  insert updates the row about the same zone, PowerG device, partition, setting or
  state (`_natural_key`), whatever its id, since the reads take the oldest row;
  rows without an id are bounded to the newest 500 per table, and the weather
  table keeps only the first row without an id, so the forecast matches what it
  was before 1.18.0. A zone that is not ready keeps reading so until the panel
  sends a status we can read. Residual: a sensor row SQLite cannot
  store (a nested value) is dropped with an ERROR, as before, so that zone goes.
  Tests: `test/test_vendor_table_copy.py`, `test/test_vendor_reconnect.py`,
  `test/test_vendor_open_smoke_arm.py`, `test/test_vendor_camera.py`. **Not taken:**
  the error for a command the panel refuses, the immediate failure of a command
  sent while disconnected and the ignored `ui_delay` refusal (they change the arm
  and disarm path: Lukas's call); the table and dispatch refactors, the removal
  of the protocol modules, the numeric sorting, the MQTT-bridge and CLI changes.
- **Fork fix, 2026-12-18 (no upstream counterpart): `SafetyZoneSensorGroup`
  loses `localsafety`, `safetymotion`, `reportingsafety` and
  `delayedreportingsafety`; new `SafetyZoneSensorType`.** Chime-only window
  sensors are not life safety (Lukas, 2026-12-18): an open window in one of those
  groups now arms like any open contact, bypassed by the panel's Auto Bypass. A
  smoke, heat, CO, water or high-temperature detector counts as safety by its
  type whatever its group (`zone.py::is_safety`). Detail under L1 above.
- **Fork fix, 2026-10-31 (no upstream counterpart): `SafetyZoneSensorGroup`
  gains `smoke_heat`, `co` and `WaterSensor`.** The L1 guard decides by that
  list, and upstream's six names did not include the groups the panel files
  smoke/heat detectors, CO detectors and reporting water sensors under, so a
  tripped zone in one of them was neither bypassable nor safety, landed in
  `arm()`'s never-read `open_zone_list`, and the arm command went out.
  Upstream has the same gap. Left out on purpose (the reasons are in the
  comment above the list): `freeze`, `Freeze_Non_Reporting`, `Temperature`,
  `Temperature CMS`, the panic-button groups, `Siren`, `takeovermodule`,
  `translator`, every intrusion group. Same file, `commands/panel.py::arm`
  now logs `open_zone_list` at WARNING ("Arming with zones not ready that
  cannot be bypassed") instead of dropping it; the decision for those zones is
  unchanged (the arm goes out, the panel rules) and `bypass_zoneid_set` is
  built exactly as before. Tests: `test/test_vendor_zone_sensor_groups.py`
  classifies every `ZoneSensorGroup`; `test/test_vendor_arm_guard.py` runs the
  three groups through the real `arm()` with the command class patched.
