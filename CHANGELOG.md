## Unreleased

- **One bad message from the panel no longer stops the integration (upstream
  0936006, qolsys-controller 1.17.0).** A message that was not an object, or a
  sensor update without its values, ended the controller for good, and the
  alarm and every zone kept showing their last value until a reload. Such a
  message is now skipped with one WARNING naming the topic and the exception
  type, and the next good one is applied. When the controller does end for
  good, it reads STOPPED and the entities go unavailable. The long exit delay
  shown in diagnostics read the entry delay's row; the scenes setting called
  itself forever. **Less in the log:** the invalid-JSON warning, a failed
  database query, a table without a reader and an unknown message no longer
  print the panel's data (the user table holds the PINs), and the start-up
  dump no longer lists the user ids. Tests:
  `test/test_vendor_bad_messages.py`, `test/test_vendor_panel_settings.py`.
- **The local copy of the panel's tables follows the panel, and an empty sync
  no longer deletes every zone (upstream 521b46b, qolsys-controller 1.18.0).**
  An insert for a row that exists updates the columns received instead of being
  dropped; rows without an id are kept; an update with nothing known in it
  is skipped; an update whose query has no "?" is applied even when arguments
  come with it; the alarms of a partition numbered 10 or higher are read; an
  inserted quick exit state is read. When the panel answers the sync with
  nothing (or with something that cannot be read), the stored zones stay, the
  entities are unavailable and the usual reconnect tries again. Tests:
  `test/test_vendor_table_copy.py`, `test/test_vendor_reconnect.py`.
- **An open smoke detector always refuses an arm.** A detector whose type or
  status the library could not read turned Unknown at the next resync, and a
  sync that had other tables but no zones deleted every zone: either way an arm
  went out over the open detector. Unknown no longer replaces a known type or a
  status that is not ready to arm, and a sync without zones counts as empty (so
  after really removing the last zone, reload the integration). The arm and
  disarm code is unchanged. Tests: `test/test_vendor_open_smoke_arm.py`.
- **The table copy, tightened.** The newest insert for a zone wins even without
  the row's id, and a cleared alarm stays cleared after a resync; a sync that
  cannot be read leaves the stored tables as they were; a change SQLite refuses
  leaves no transaction open, and one whose id belongs to another row still
  applies its other values; at most 500 rows without
  an id are kept per table, and the forecast still keeps one. A failed insert
  logs the column names. Tests: `test/test_vendor_table_copy.py`.
- **A malformed users.conf entry is logged by its number only.** The whole entry,
  a cleartext code included, went to the log. Test:
  `test/test_vendor_user_codes.py`.
- **A failed publish reconnects instead of ending the integration (upstream
  521b46b).** The library's own MQTT error now counts as a lost connection, with
  the same backoff as before. The panel's "primaryDisconnect" message logs one
  WARNING and changes nothing yet, so the log shows how often it comes. A
  camera snapshot cut off by a disconnect raises the normal snapshot error.
  Arming and disarming are unchanged: upstream's error for a command the panel
  refuses, and its immediate failure while disconnected, are not taken here.
- **Icons (upstream bc762ee, #206)** for the partition switches Exit Sounds,
  Entry Delay, Arm Stay Instant and Arm Stay Silent Disarming, the Peek In
  image, Last Error and Quick Exit. Names and entity ids are unchanged. The
  Force Arm icon is not taken (Lukas declined that switch). Tests:
  `test/test_icons.py`.

- **A panel already in alarm when Home Assistant connects no longer stops the
  integration (upstream 4c966d2, qolsys-controller 1.13.4).** The vendored
  library built the partition by appending its alarm types before the quick
  exit fields its update reads existed, so connecting or reconnecting while
  the alarm sounded raised `AttributeError` and the controller stopped. The
  alarm types now go in last and the partition sends one update. A value the
  library has never seen from the panel (new firmware) now logs one ERROR with
  the partition id, the field and the value and falls back instead of raising:
  the system status and alarm state in a live update (the update and insert
  paths) fall back to UNKNOWN, and in the load (connect and reconnect) the
  alarm state, quick exit state and system status fall back to UNKNOWN and an
  alarm type to EMPTY, read as Police Emergency. Live updates of the quick exit
  state and of an alarm type were already guarded and are unchanged. Nothing sent to the panel
  changes; the tests assert no command goes out. Tests:
  `test/test_vendor_partition_unknown_values.py`.
- **Stopping the pairing server no longer waits on a panel that went silent
  mid-pairing (upstream 2198cd2, qolsys-controller 1.14.0).** `stop()` now
  drops the open pairing connection before it closes the listener, and that
  close logs at DEBUG instead of as "Pairing failed", and it keeps an error
  already recorded (the pairing timeout), so the config flow still reports
  the timeout. Upstream's new DEBUG
  logging of raw pairing bytes is not taken; the one-peer rule and which panel
  may pair are unchanged (audit H1). Tests in
  `test/test_vendor_pairing_server.py` (a silent TLS client on loopback,
  `stop()` back within 5 s). Declined from 1.14.0: Z-Wave shades, the Z-Wave
  device class table, the IQ Hub panel type, the users.conf path and user id
  DEBUG lines, the `cryptography` bound bump (`vendor/VENDORED.md`).

- **An open window no longer stops arming; smoke, CO and water still do (Lukas,
  2026-12-18).** Arming from Home Assistant refused with "these safety zones are
  not clear: Master Bedroom Bathroom (open)" because the house's window sensors
  (zones 21-32, PG9303) sit in the panel's chime-only *Local Safety Sensor* group
  (`localsafety`), which upstream's `SafetyZoneSensorGroup` counted as a safety
  zone. Chime-only window sensors are not life safety, so `localsafety`,
  `safetymotion`, `reportingsafety` and `delayedreportingsafety` left that list:
  an open window or door contact in one is bypassable like any other contact and
  goes out in the arm command's bypass set, so the panel's Auto Bypass skips it
  (the panel's own screen already armed over it); an open motion sensor in
  `safetymotion` arms with the existing "zones not ready" warning. Smoke/heat,
  CO, water and high-temperature zones still refuse exactly as before, by group
  and now also by detector type (new `SafetyZoneSensorType`: `Smoke_M`,
  `SmokeDetector`, `Heat`, `CODetector`, `Water`, `High Temperature`), so a
  detector filed under one of the four groups still refuses. With a smoke
  detector and a window open together, the refusal names only the smoke
  detector. **What this changes in the house:** arming Home, Away or Night with a
  window open (the dashboard, the app, the 10 PM rule, vacation mode) arms and
  skips that window; Leo's automation "Tell us when the alarm arms with a window
  open" pushes both phones after the fact. Tests:
  `test/test_vendor_window_zones_arm.py` (every mode, each of the four groups,
  two windows, safetymotion, Auto Bypass off, hard plus soft, detector types in a
  chime group); `test_vendor_zone_sensor_groups.py` flips the four rows.

- **The automatic disarm now reaches the panel (live test 2026-12-12).** The vendored
  library re-checks the user code (audit C1) and refused the accepted codeless disarm
  with "That user code is not valid". The entity now tells it to skip that check only
  after its own check accepted the named automation's run (`skip_user_code`); a disarm
  with a code keeps the library check. **An automatic disarm shows on the panel as
  user 1**, the id the library sends when no code is checked. The accept line ("Disarmed
  without a code for ...") logs at WARNING so it shows at the default log level; every
  refusal of a codeless disarm while the option is set logs a WARNING with the context
  ids, the automation found and its active runs. The option now takes effect without a
  reload (an update listener; the options form no longer reloads by itself), and any
  other option change still reloads the entry.
- **One named automation may disarm from armed Home without a code.** A new
  option on the Configure page, *Automation that may disarm without a code*
  (`option_disarm_automation`, an entity selector limited to automations, one,
  optional), for Lukas's morning rule: a door unlocked by the inside thumb turn
  between 5 and 10 AM turns the alarm off, because a push reminding whoever
  is up to disarm was not enough. Approved by Lukas 2026-12-12 ("Yeah let's do that",
  Option 1 of the spec in Leo's drafts). Empty by default and after an
  upgrade, so installing this release changes nothing until it is set. With the
  disarm code required (the default since audit C1), `async_alarm_disarm`
  with no code now skips the code check only when all of these hold: the
  entity's context is the call's own (set within the last 2 s) and is the
  context of a run of the named automation that is in progress now, looked up
  in the automation component at disarm time (review B1: an
  `automation_triggered` event can be fired by any script, so no event is
  trusted); that run's trigger is a state trigger on a `lock.` entity going to
  `unlocked` (a run from the Run button or the `automation.trigger` action has
  none, and skips the automation's conditions, so it is refused); the
  automation last triggered no more than 120 s ago (my call: the rule runs
  about 25 s plus the panel's answers); the automation exists and reads on; and the partition's system status is
  `ARM-STAY` with no alarm, or an entry delay (`Delay`) under `ARM-STAY`.
  Everything else gets the existing `user_code_required` error: the
  dashboard, the app, an API call, another automation, armed Away or Night,
  an exit delay, a triggered or unknown state, an entry delay under Away. The
  automation is kept by its registry unique id (its config id, stored by the
  options form as `option_disarm_automation_id`), so a rename keeps it and
  another automation given its entity id is not it; an automation with no id
  cannot be picked. The check reads private Home Assistant internals (the
  automation entity's `action_script._runs`, each run's `_context` and
  `_variables["trigger"]`); a test pins their shape so a Core change fails the
  tests, and if they are gone the check refuses and logs a warning. An accepted disarm logs one INFO line,
  "Disarmed without a code for <automation>"; a run of the named automation
  refused for another reason logs a WARNING with the reason. No code, hash or
  user id is logged. A disarm that carries a code takes the existing path
  unchanged; `code_format` and `code_arm_required` are unchanged, so the
  dashboard and the app still show the keypad and need the code; arming is
  unchanged. **What this changes in the house:** nothing until the option
  names the morning rule; then that rule, and only a run its lock trigger
  started, can turn the alarm off from armed Home. Tests (against the real
  automation component and the real alarm entity, controller mocked): the
  named run disarms Stay once; refused with the option empty; refused from a
  user's context and from another automation's run; refused with the
  automation turned off mid-run and accepted again once it is back on; refused
  when the option names a missing automation; refused for Away, Night, a
  triggered alarm under Stay and Away, both exit delays, an unknown status and
  an unknown alarm state, each followed by an accepted run once Stay; accepted
  in an entry delay from Stay, refused in one from Away; refused from
  `automation.trigger` with and without conditions; the retry 12 s into the
  run accepted, also after a second door's run was dropped mid-run; refused
  past 120 s; a coded disarm unchanged (right code disarms, wrong refused);
  `code_format` unchanged; arming unchanged; the one INFO line with no code;
  the options form offers the selector, saves and clears it; an upgrade
  leaves it empty; a forged `automation_triggered` event from a script
  refused; an ended run's context refused; an impostor automation at the
  rule's entity id refused; the rule renamed still accepted; label and help text in English, en and fr-CA (English
  text).

- **Ready for Home Assistant 2026.12's DeviceInfo deprecation.** Our version
  of upstream b8681e26e (#197). Core 2026.11 turned `DeviceInfo` into a
  dataclass and kept dict-style access (`[]`, `.get`, `**`, `dict()`)
  through a compatibility layer that 2026.12 logs as deprecated and 2027.12
  removes; `device_info` used all three to check for the panel and to add
  the parent link. It now reads fields with `getattr` (a field still at
  its declared default, core's not-set sentinel, counts as unset, found
  through `dataclasses.fields()` so the module never imports the sentinel,
  whose old name `UNDEFINED` is itself deprecated in 2026.12) and links a child with
  `dataclasses.replace(info, via_device_id=...)`; on the TypedDict of Core
  2026.10 and older it builds a new mapping as before. The stored device info
  is never changed. Unchanged: the fork's no-fallback link (`via_device_id`
  or nothing, never `via_device`), identifiers, unique ids, entity ids,
  arming and disarming. Not taken: upstream's README minimum line,
  `docs/ha-compatibility.md` and `hacs.json` minimum. **What this changes in
  the house:** nothing visible; once Core 2026.12 is installed the log has no
  DeviceInfo deprecation line from this integration. Tests: six in
  `test_entity.py` against a stand-in of core's 2026.11 dataclass that fails
  on any dict-style access (linked, parent missing, before hass is set, the
  panel itself, unset identifiers, a sentinel the module has never seen), one
  that the TypedDict is not mutated, and one that fails if `entity.py` imports
  or reads `UNDEFINED`/`Undefined`; the harness still runs Core 2026.10.4, so the real dataclass is not
  exercised until it catches up.

- **A sensor added at the panel now appears in Home Assistant within about a
  minute, without a restart.** Our version of the automatic-reload half of
  upstream 79e61727e (#195), approved by Lukas 2026-11-28. When the panel
  reports a partition, zone or automation (Z-Wave) device added or deleted
  (`PARTITION_ADD/DELETE`, `ZONE_ADD/DELETE`, `AUTOMATION_ADD/DELETE`), the
  entry reloads once, 10 seconds after the last such report, through a Home
  Assistant `Debouncer` (`immediate=False`) that calls
  `async_schedule_reload`; each report restarts the 10 seconds, so a burst
  gives one reload (upstream's Debouncer counts from the first report).
  Differences from upstream: no `CAMERA_ADD/DELETE` (our vendored enum has
  no such members, so upstream's tuple would fail at import); nothing
  reloads while the controller is not CONNECTED: a report then (the resync
  after a reconnect reports only real differences, i.e. a sensor added or
  deleted while Home Assistant was disconnected) or a reload falling due
  then waits for the connection and runs 10 seconds after it is back; and no
  reload starts while Home Assistant is stopping. Unload unregisters the six
  listeners and shuts the debouncer down, so a waiting reload is dropped.
  The reload deletes no device; the seven-day stale-zone Repair is
  unchanged. `quality_scale.yaml`'s `dynamic-devices` is now done. Not
  taken: upstream's README rewrite and `docs/automation-examples.md`.
  Unchanged: entity ids, arming and disarming, the force-arm switch staying
  out, the MQTT-bridge refusal (M8), the users.conf Repairs. **What this
  changes in the house:** after a sensor is added at the panel it shows up
  in Home Assistant within about a minute; the alarm entities read
  unavailable for a few seconds during that reload. Tests:
  `test_device_change_reload.py` (one reload per report, one per burst, none
  while not connected and one 10 seconds after a report made then, a reload
  due during a reconnect waits for it, none while Home Assistant stops,
  nothing pending after unload, a full reload end to end that keeps a
  deleted zone's device).

- **Unloading or reloading the alarm integration can no longer hang.** Our
  version of the hang-fix half of upstream 79e61727e (#195). The vendored
  controller's `stop()` cancels its supervisor task, a child of the
  TaskGroup inside `run_forever`; a TaskGroup ignores a cancelled child, so
  while the supervisor waited to reconnect, `run_forever` stayed parked and
  `stop()` never returned. Unload awaited it, and so did a reload. Now the
  controller runs as a config entry background task
  (`entry.async_create_background_task`), which Home Assistant cancels when
  the entry unloads; `async_unload_entry` only unloads the platforms; a
  failed or timed-out setup cancels the controller task and waits for it, at
  most 10 seconds, instead of calling `stop()` (SSL errors still ask for
  re-authentication, MQTT errors and a timeout still retry with the same
  messages); and the config flow's teardown (`_async_stop_controller`)
  cancels its own run task and waits at most 10 seconds instead of awaiting
  `stop()`. Not taken here: upstream's automatic reload when devices are
  added on the panel (taken separately, above, once Lukas approved it) and
  its README and docs changes. Unchanged: arming and disarming, entity ids,
  the MQTT-bridge refusal (M8), the users.conf Repairs, the stale-zone watch
  and its check after a reconnect, the missing-unique_id retry (N5). **What
  this changes in the house:** a reload of the alarm config entry finishes
  within seconds instead of possibly never. Tests: `test_init.py`'s real
  vendored `run_forever` unloaded while waiting to reconnect (it hung
  before), and `test_config_flow.py` (a `stop()` that never returns, a
  running controller cancelled once, the bounded wait, cancellation still
  propagating).

- **A zone the panel has lost or that has its cover off now reads
  unavailable instead of closed, for every zone type (door, window, smoke,
  motion, glass break, water, CO, keypad), as upstream does.** Our version of upstream cb11be0
  (#183/#184), approved by Lukas 2026-11-21. The panel reports trouble
  (Failure, Unreachable, Not Networked, Trouble, Synchronizing, disconnected)
  and Tampered in the same status field that otherwise carries Open/Closed,
  so a zone in one of them used to read closed in Home Assistant while nobody
  knew whether the door was shut. Four helpers from upstream library 1.13.3b3
  are written into our vendored `zone.py` (`is_tampered`,
  `is_available_reading`, `is_available_status`, `is_available_tamper`;
  vendor/VENDORED.md), without taking the library, whose `arm()` still never
  refuses an open safety zone (audit L1). **(Z1)** The zone's main entity is
  unavailable while the zone is in trouble, tampered, or reports a status
  word the library does not know (`Unknown`, as upstream does). **(Z2)**
  While the zone is in trouble, its battery status, AC status, battery level,
  battery voltage, latest and average dBm, PowerG temperature and PowerG
  light read unavailable instead of their last value; a tamper leaves them
  available. **(Z3)** The Status entity stays available and reads
  Disconnected; Tamper stays available and reads on while the cover is off,
  and is unavailable only while its own state is unknown (lost or Unknown).
  **(Z4)** When the zone reports Open or Closed again, every entity comes back
  by itself. **(Z5)** Unchanged: arming and disarming (the arm guard reads the
  library's `TroubleZoneStatus`), the keypad's on/off exception (a keypad in
  trouble or tampered is unavailable like any zone; at rest it still reads
  off), every entity id and name, a whole-panel disconnect, and the
  manifest's requirements. **Motion zones, inherited from upstream 1.13.3b3:**
  with the Motion sensor delay option on (off by default), the library
  overwrites any status on a motion zone with Idle once the delay runs out
  (`zone.py::delay_zone`, 310 s by default), so a lost or tampered motion zone
  reads unavailable for about 5 minutes and then reads available and off.
  **What this changes in the house:** a sensor that drops off the panel or is
  opened up shows unavailable on the dashboard instead of closed. When the
  zone reports again, its entity goes from unavailable to off or on, and that
  change fires any `to: 'off'` or `to: 'on'` trigger written without a
  `from:`. Leo checked the house: no automation locks or unlocks on these;
  the worst case is a light or a motion push. Tests: `test_vendor_zone_availability.py`
  (every `ZoneStatus` against all four helpers on a real zone, 32 cases) and
  `test_zone_availability.py` (213 cases on real vendored zones: each rule,
  tamper then recovery, lost then recovery, a keypad, a panel disconnect, the
  unique ids, the motion-delay overwrite), and an availability case for each
  reading sensor in `test_sensor.py`.

- **Four upstream housekeeping commits, in our own version; nothing changes in
  the house.** Sync of 2026-11-21. **(1)** Upstream f4332f1 (#189): the
  integration now ships its icon and logo in `brand/` (eight PNGs,
  byte-identical to upstream's, which match the brands repository), where
  Home Assistant 2026.3+ looks before the brands CDN whose custom-integration
  folder is now legacy. Static files only. **(2)** Upstream 7ddb3c7 (#190):
  tests for the config flow's three untested error paths (an error escaping
  the pairing task, including a `BaseExceptionGroup`; an `AbortFlow` from
  that task keeping its own reason; a cancellation while the controller
  stops), plus an unexpected `run_forever` error on the existing-PKI path.
  Our flow has the same paths; the one adaptation is that the first test also
  checks the log levels are put back (audit M1). `config_flow.py` coverage
  goes from 95% to 100%, and breaking each guarded line fails its test.
  **(3)** Upstream 89ed4dd (#193), in part: the three arm/disarm errors that
  were still plain English now raise translated errors with the same meaning
  (`operation_timeout`, "Could not arm away: the Qolsys Panel did not respond
  in time."; `arm_failed`; `disarm_failed`) in `strings.json`, `en.json`
  and `fr-CA.json`. The commands sent to the panel are unchanged. **Not
  taken:** upstream's invalid-code and open-zone messages (ours stay, and its
  bypass message tells you to turn on Force Arm, which this fork declined),
  and its `ConfigEntryError` for a missing unique_id, which would undo review
  N5. **(4)** Upstream b687704 (#191): `quality_scale.yaml` lists all 54
  rules (adds docs-conditions and docs-triggers as exempt, dynamic-devices as
  todo, strict-typing as done) and corrects action-setup to done and
  entity-translations to todo, merged with our own repair-issues and
  stale-devices entries. has-entity-name stays done while 820cf52 waits on
  Lukas. Tests: `test_brand.py` (10), `test_quality_scale.py` (15), 5 new
  config-flow cases, and 20 new cases in `test_alarm_control_panel.py`,
  including ones that pin our four refusal messages word for word.

- **A zone deleted on the panel can now be deleted from its device page, and
  a Repair says so after seven days; nothing is ever deleted automatically.**
  Our own version of upstream dc5130c (#175, "remove devices no longer present
  on the panel"). Upstream does two things: at every Home Assistant start and
  every reload it deletes any zone, partition, automation or camera device the
  panel does not report at that moment, and it adds a Delete to the device
  page for the same set. The automatic half is not taken: it has no guard
  against a panel that answers one reload with a partial or empty zone table,
  so one bad reading would remove every door, window and smoke zone with its
  name, area and dashboard spots, and it calls `state.ip_camera()`, which the
  vendored library does not have, so a camera device would crash it. What this
  fork does instead (`stale_devices.py`): **(1)** the device page's Delete
  works, but only when the panel is connected and its complete zone table does
  not list that zone, partition or automation device; the Panel device, anything
  the panel still lists, a disconnected panel, an empty zone table and a kind
  of device we cannot look up (`camera`, anything unknown) are refused, with the
  reason in the log at INFO. **(2)** Nothing deletes a device on its own.
  **(3)** A zone missing from the panel for seven days in a row raises a
  Repair naming the zone and the date it went missing, with the device-page
  steps in its text; it is not fixable from the Repair itself because the Delete
  button already is the fix, and a second confirm flow would be the same action
  behind more code. The first-missing time is kept per device in a
  `helpers.storage.Store` (`.storage/qolsys_panel.stale_zones.<entry>`), so the
  seven days survive restarts and reloads; the config entry was not used because
  its data is the connection configuration and writing it fires update
  listeners. The Repair and the clock clear when the panel lists the zone
  again, when the device is deleted, or when the device disappears from the
  registry by any other route; the store is deleted with the integration.
  **(4)** A bad reading never counts: the judgment runs only while the
  controller is CONNECTED (the library sets that after the full database sync,
  so the table is complete), on each connect and every 6 hours after, and a
  reading where the panel lists no zones at all, or where more than
  `max(2, a quarter of the known zones)` are missing at once, is ignored with a
  warning: no clock starts, none is cleared, no Repair is raised from it. The
  floor of two lets a small install that genuinely lost one or two sensors
  still get its Repair; the quarter scales for a large one (20 zones allow 5);
  a half-read table or a whole-house wipe never starts a clock. **What this
  changes in the house:** nothing on its own. If a sensor is ever removed from
  the panel, its Home Assistant device stays with its last state, a Repair
  appears a week later, and the device can then be deleted from its page; the
  Panel device and every zone the panel still has refuse the Delete. 29 test
  cases in `test_stale_devices.py` cover each rule: Delete refused for a listed zone,
  the Panel, a camera (no crash), an unknown kind, a disconnected or unloaded
  integration and an empty table, and allowed for a missing zone, partition
  and automation device; the clock starting, being saved, surviving an unload
  and reload, raising at exactly 7 days and not at 6 days 18 hours, clearing on
  reappearance, on Delete and on a device removed another way; a reconnect
  triggering a check; and the empty-table and mass-missing readings leaving
  every clock alone while a stale device is still in the registry after seven
  days, a reload and a reconnect. The README's removal section and
  `quality_scale.yaml` (`repair-issues`, `stale-devices`) say the same.
- **A zone the panel has put into an emergency state now reads on.** The panel
  writes six words of its own on a zone that raised an alarm: `Fire Emergency`
  (a smoke or heat detector that went off), `Police Emergency`, `Auxiliary
  Emergency`, `Silent Police Emergency` and `Silent Auxiliary Emergency` (a
  panic button or a keypad panic), and `High Temp Alert` (a temperature
  sensor). None of them was in `OnZoneStatus`, so a zone in one of them read
  off in Home Assistant while the panel was sounding; now all six read on.
  Taken from upstream library 1.12.7 (integration 210f79f pins it), written
  into the vendored `enum_qolsys.py` rather than taking the library, whose
  `arm()` still ships with the audit L1 safety-zone guard commented out.
  **Not taken, Lukas's call:** the other half of 1.12.7, which reads `Active`
  as off and `Inactive` as on. On this panel Active is a motion sensor seeing
  motion (the reading since 1.10.0) and Inactive is that sensor at rest, so
  both stay as they were. The keypad exception in `binary_sensor.py` (an IQ
  Remote rests at Active, so it reads its own short list instead of
  `is_on()`) gets the same six words, so a panic pressed on the keypad shows
  on too (review finding, 2026-11-07). The Status sensor (`is_trouble()`) and
  the arm guard's list are untouched: the six words are in neither, so
  arming decides exactly as before. **What this changes in the house:** a
  smoke detector that sets off the alarm now shows Smoke detected in Home
  Assistant for as long as the panel keeps the zone at Fire Emergency, where
  it used to show Clear throughout. Which zones in the house ever carry one of
  the other five words is not known; nothing else moves. Tests: the classification table in
  `test_vendor_zone_status.py` flips the six rows, and `test_binary_sensor.py`
  reads each of the six through the real zone sensor as a door and as a
  keypad, on both ways (6 new cases, plus the every-status keypad test).
- **Arming now refuses a tripped smoke/heat, CO or reporting water zone.** The
  audit L1 guard (`commands/panel.py::arm`) decides by
  `SafetyZoneSensorGroup`, and that list had upstream's six names
  (`reportingsafety`, `delayedreportingsafety`, `localsafety`, `safetymotion`,
  `Water_Non_Reporting`, `High_Temp_Non_Reporting`) but not the groups the
  panel files smoke/heat detectors (`smoke_heat`), CO detectors (`co`) and
  reporting water sensors (`WaterSensor`) under. A tripped zone in one of
  those was neither bypassable nor safety, so it fell into a list `arm()`
  builds and never reads, and the arm command went to the panel while the
  README said it would not. Pre-existing, also in upstream, found 2026-10-31
  while re-proving the guard. Those three groups are in the list now, so a
  zone in them at Open, Tampered, Failure, Synchronizing or Not Networked
  refuses to arm with the same error and the same "these safety zones are not
  clear: Upstairs Smoke (open)" sentence as the older groups, nothing sent to
  the panel. **What this changes in the house:** the 3 smokes and 2 floods are
  in these groups, so a smoke detector with its cover off or its supervision
  lost (Tampered, Failure) blocks arming from Home Assistant, the 10 PM
  automation included, until it is fixed; the panel's own screen still arms.
  Not added, on purpose: `freeze` and `Freeze_Non_Reporting`, `Temperature`
  and `Temperature CMS` (environmental monitoring; the 2 freeze sensors are
  meant to trip in a cold snap, which is no reason to refuse arming), the key
  fob / keypad / pendant panic groups, `Siren`, `takeovermodule`,
  `translator`, and every intrusion group. `test_vendor_zone_sensor_groups.py`
  now classifies all 41 groups by hand, so a new group fails a test until
  someone decides. The never-read list is still never acted on (a tampered
  motion sensor or keypad still arms, as the panel allows from its own
  screen), but `arm()` now logs it at WARNING so an arm that went ahead over a
  troubled zone leaves a trace; ordinary door, window, motion and glass zones
  arm and bypass exactly as before. 59 new test cases: each new group at
  Open, Tampered and Failure through the real `arm()` with the MQTT command
  class patched (nothing sent), the same with Auto Bypass on, a control that
  still arms and bypasses the open door only, the unchanged motion case with
  its log line, a clean arm with no warning, every group's safety answer, and
  the refusal sentence on a real `smoke_heat` zone.
- The IQ Remote's zone sensor (`binary_sensor.zone20_iq_remote_1`, device
  class Problem) reads off again in normal service. Its resting status is
  `Active`, which 1.10.0 started counting as on for every zone (right for a
  motion sensor, where Active means motion), so the keypad showed "Problem"
  all day. A zone of type `Keypad` is now on for Open, Alarmed or Activated
  only (what 1.9.x read as on, minus the link words the Status sensor carries
  since 1.10.0) and off for Active, Idle, Closed, Occupied and the rest.
  Motion, occupancy and every other type keep Active = on; the vendored
  `is_on()` is unchanged, the exception lives in `binary_sensor.py`. Cosmetic
  regression from 1.10.0, 2026-10-31. 33 new test cases: the status table
  reads every status as a door and as a keypad, every `ZoneStatus` on a
  keypad, and Active = on for four other types.
- A zone sensor the panel has lost now reads closed, and the zone's Status
  sensor reports every kind of link trouble. Before: a door or window sensor
  that dropped off the panel (status `disconnected`) showed open, and the
  per-zone **Status** sensor (device class connectivity) went to Disconnected
  for `Unreachable` only, so a smoke listener whose supervision timed out sat
  at `Failure` while Home Assistant said Connected throughout (upstream #169).
  Now the zone sensor is on for Open, Alarmed, Activated, Active and Occupied,
  nothing else; Status is off (Disconnected) for Unreachable, Failure, Not
  Networked, Trouble, Synchronizing and disconnected, and carries the panel's
  own word in a new `zone_status` attribute (`Failure`, `Closed`). Tampered
  stays with the Tamper sensor. Our own version of upstream 687ab08 (#170):
  upstream's change calls two methods from library 1.12.6, and that library
  copy still ships `arm()` with the audit L1 safety-zone guard commented out,
  so the library is not taken; the two one-line helpers and the status sets
  behind them live in our vendored copy instead (`vendor/VENDORED.md`,
  1.12.6 entry). Automations keyed on a lost zone reading open will see
  closed from here on; key them on the Status sensor instead. 56 test cases:
  every `ZoneStatus` the library knows is classified on purpose (34), one
  status table drives all three zone sensors (19), and the L1 guard is
  re-proven on real zones, including a smoke zone at Failure (3). No timing added on reconnect: the
  controller re-reads every zone from the panel's table before it reports
  connected, while the entities are unavailable, so a brief Disconnected after
  a reconnect is the panel's own report and is shown as such.
- The thermostat entity now provides Home Assistant 2026.11's `native_*`
  temperature properties (`native_current_temperature`,
  `native_target_temperature`, `native_target_temperature_high`,
  `native_target_temperature_low`, `native_temperature_unit`) and keeps the
  five old names as aliases that return the native twin. HA 2026.11 renamed
  the properties and reads only the native ones (its
  `climate/entity.py` turns each old name into a `DeprecatedEntityProperty`
  that stops working in 2027.11); HA 2026.10 has no `native_*` and reads only
  the old names. With both present, 2026.10 keeps working and 2026.11 logs no
  deprecation warning. No logic changed: each property body moved to its
  `native_` name. The aliases can go once the house's HA is on 2026.11 or
  later. Our own version of upstream c32dbe4 (#173), checked against HA core
  2026.10.4, 2026.11.0b2 and dev. Six tests, one per native property plus one
  that each old name equals its twin in every mode and unit.
- A refused arm now says which zones blocked it, by name, instead of
  `ARM_AWAY: Zone bypass required:['4']`. Two sentences through Home
  Assistant's translation system (English and French), one per refusal. A
  tripped safety zone (smoke, CO or water; audit L1) reads "Could not arm away,
  these safety zones are not clear: Hallway Smoke (open). Smoke, CO and water
  zones cannot be bypassed; clear them first, then try to arm away again."
  Open zones the panel will not bypass with Auto Bypass off read "Could not arm
  away, these zones are not ready: Front Door (open), Garage Window (tampered).
  Close or fix them, then try to arm away again." The names and the safety
  classification come from the vendored library's own zone table
  (`state.zone`, `sensorname`, `is_safety`); the library is unchanged and no
  request goes to the panel. Wording only: the L1 guard and the Auto Bypass
  refusal decide exactly as before, and neither message suggests a way around
  them. Inspired by upstream a6afab0 (#157), whose Force Arm switch, "turn on
  the Force Arm switch to arm anyway" hint and qolsys-controller 1.12.3 bump
  are not taken. Six tests.
- Vendored `qolsys_controller`: upstream 1.11.1 to 1.12.5 reviewed release by
  release from the PyPI sdists (the integration upstream now pins 1.12.5).
  **Taken:** the `garageTilt2` zone sensor group (1.12.5, upstream #102); a
  zone the panel puts in that group used to log an error with a traceback
  whenever its group was set, a warning on every event, and read as the raw
  string. One line, three tests.
  **Declined:** Force Arm (1.12.3: arms with open zones the panel refuses
  while Auto Bypass is off; Lukas's call), the IP camera list and camera
  motion/doorbell-press events (1.11.1, 1.12.0, 1.12.1; no IP camera is paired
  to the panel), the Z-Wave thermostat operating state and supported-modes
  commands (1.11.3, 1.12.2, 1.12.4), the Z-Wave light level fix and the lock
  changes (1.12.2, 1.12.3; no Z-Wave device is paired to the panel, and the
  house's locks are Matter devices Home Assistant drives itself), and
  upstream's debug table dumps and CI/metadata churn. `vendor/VENDORED.md`
  lists every hunk.

## 1.9.0

- Upstream 1.9.0 (8 commits, 2026-10-09 to 10-10) reviewed commit by commit.
  **Taken:** the config flow raises the qolsys loggers to DEBUG only for a
  session a person starts (user, reconfigure, reauth; upstream 92d070a, #137).
  This fork already put the levels back when the flow ended (audit M1, review
  N2), so the "stays on after boot" half of upstream's #134 never applied
  here; what did apply is that the raise came first, in `__init__`, so the
  DHCP re-discovery of the configured panel about a minute after every boot
  logged every configured panel's host and MAC at DEBUG before the abort put
  the level back. Five tests, one tightened to assert that no DEBUG line is
  emitted on that path. **Taken, adapted:** the Peek-In picture (1ebb18e,
  ccec800, a7b79fa): the panel camera's most recent photo as an `image`
  entity on the panel device, and a `qolsys_panel.update_picture_peek_in`
  action that takes a new one, both behind a new "Enable Peek In Picture"
  option, on by default as upstream ships it. Nothing captures on its own.
  Departures: the option removes the entity when off instead of leaving it
  unavailable with the last photo; the entity uses this fork's thread-safe
  state write (M4) and follows the panel connection for availability; the
  action turns every library failure (snapshot error, timeout, refused
  command) into a readable error; 16 tests. The deletion of the unreferenced
  `assets/qolsys01.jpg` is taken with it. **Declined:** the manifest's
  library pin 1.9.13 to 1.11.0 (this fork vendors the library; the delta is
  reviewed below), the two version-bump commits (22b9442, d334573) and the
  1.9.0 release commit (0f5fa60; the version is set here instead), and
  353a9d0's test line that ccec800 removes again.
- Vendored `qolsys_controller`: the camera snapshot feature from 1.11.0, as
  upstream wrote it (import rewrite only); 1.10.0 restored the parenthesized
  `except (A, B):` form this copy had kept, so nothing to take from it. Audit:
  every byte goes over the existing paired, CA-pinned MQTT connection, no new
  host or dependency; the capture is marked local-only (`user_id=-2`) so the
  panel does not forward the photo to Alarm.com; the panel's copy is deleted
  after download with read-back checks; filenames are validated before any
  delete; the image is never logged. Upstream's 22 library tests carried.
  `vendor/VENDORED.md` has the detail, including the generic
  `database_remote_*` panel commands the feature brings in and uses alone.

**Before updating:** a new entity, the panel device's **Peek In Picture**
(`image`), appears after the restart HACS asks for. It is a camera inside the
house, visible to every Home Assistant user; turn it off on the integration's
Configure page if that is not wanted. Each call of the action is a photo, a
flash write and a delete on the panel, so keep any automation to one every 30
to 60 seconds at most. The protocol was verified upstream on an IQ Panel 2+
with firmware 2.8.1; on other panels the action may fail with a readable error
and nothing else changes.

## 1.8.4

- Upstream 1.7.0 to 1.8.4 (38 commits, 2026-09-19 to 10-07) reviewed commit by
  commit. **Taken:** a dynamic automation-sensor add is skipped when the entity
  registry already holds that unique_id (a reconnect followed by a database
  sync re-fires the event, and HA rejected the duplicate; upstream d905fc7,
  with an explicit guard where upstream used `assert`); upstream's diagnostics
  line wrap; the README's actions table gains a Target column and the
  `change_master_volume` service this fork has shipped since 1.8.0.
  **Already here:** upstream's `via_device_id` link (ours since 1.7.2/1.7.3);
  its fallback to the deprecated `via_device` tuple is declined, that tuple is
  what HA 2026.9 raised on when an entity was re-added, and four tests for our
  resolver are added instead. **Declined:** the Z-Wave Central Scene event
  platform (`event.py`, `Platform.EVENT`) and the Alarm.com thermostat support,
  both for hardware this panel does not have and both needing library code
  this fork does not vendor; 21 manifest pin bumps of the PyPI library (this
  fork vendors it; the library delta is reviewed separately, below); 7
  semantic-release version commits; 5 CI commits (this fork does not run
  upstream's release pipeline, and one deletes the `requirements_test.txt` the
  test runner needs).
- Vendored `qolsys_controller`: three fixes from 1.8.7 to 1.9.13 taken into code
  already vendored (a blank automation-device END_POINT no longer raises in
  the device constructor; the thermostat HVAC-mode bitmask accepts a list; a
  Z-Wave light log call with one argument too many). The cryptography cap
  moves to upstream's `<=50.0.2`. The Central Scene, Alarm.com thermostat and
  IQ2+ thermostat code is not taken; `vendor/VENDORED.md` lists every file.

## 1.8.3

- Vendored `qolsys_controller` brought from 1.8.0 to 1.8.6 (upstream's six manifest bumps of 2026-09-14 to 09-18 were pin changes to this library; the library delta itself is what was reviewed). All of it is Z-Wave automation-device handling, which this house's panel does not use (no automation devices are paired): multi-channel endpoint discovery from `multi_channel_details` (a light service per SwitchMultilevel endpoint, an outlet per SwitchBinary endpoint with no other service), an `is_main_endpoint_service` flag on every service and the base status/battery services placed on the device's own endpoint instead of 0, SwitchMultilevel (0x26) reports update a light's level and on/off, SwitchBinary (0x25) reports update a light's on/off, `switch_binary_set` accepts outlets, and the outlet's turn_on/turn_off no longer skip the command when the cached state already matches. Audit: no new network endpoints, dependencies or logging of panel data; the JSON parse of `multi_channel_details` is guarded; the new `int(self.end_point)` calls follow the pattern the 1.8.0 base already used at construction. Import lines rewritten to the package-relative form the vendored copy uses, nothing else changed.

## 1.8.1

- The user-code errors are sentences a person can act on ("Enter your user code to disarm.", "That user code is not valid. Check it and try to arm home again."), raised through Home Assistant's translation system so the dashboard shows them without a "Validation error: DISARM:" prefix. English and French.

## 1.8.0

- New service `qolsys_panel.change_master_volume` (target: the panel's config entry; volume 0 to 15), from upstream 1.7.0-beta. Upstream's doorbell-volume service was added and removed the same day and is not carried.
- Vendored `qolsys_controller` brought from 1.7.1 to 1.8.0: the volume commands and panel settings above, and the Z-Wave binary-switch parser stops after the first matching service and adds a default outlet for an unknown endpoint. 1.7.2's two new database tables are deliberately not taken; see `vendor/VENDORED.md`.
- Reviewed and already present, so nothing to take: upstream 1.6.2 to 1.6.4 backported this fork's own commits (platform `unique_id` guard, entity import path, binary-sensor fix) and 1.6.5 set `DEFAULT_DISARM_CODE_REQUIRED = True`, which this fork has had since 1.7.0.

## 1.7.9

- The panel's own broadcasts to keypads (no requestID; the daily weather `splitMessage`) are routed to a broadcast handler instead of the command queue, which had logged them as errors every evening. Known broadcast types are skipped at debug level; a type never seen before is logged once by name. The queue itself now treats a stray reply (no requestID, or nobody waiting) as a debug line. Tests for both.

## 1.7.8

- Unknown panel database tables: the two the panel is known to ship and nothing reads (`UNUSED_TABLE_URIS`: Yale lock ids, keyboard data) are skipped at debug level; a table the library has never seen logs one warning naming it, instead of 1.7.7's silent skip or upstream's three errors.

## 1.7.7

- The panel's database tables the library does not use (Yale lock ids, keyboard data) no longer log three ERROR lines each at every start; they are skipped with one debug line.

## 1.7.6

- State updates are written on Home Assistant's event loop no matter which thread the library notified on. A failed arm (open zone, Auto Bypass off) notified from an executor thread; HA refused the write, the observer logged `Observer for PARTITION_UPDATE raised` and the update was dropped. The doorbell and chime handlers get the same guard, since they also start a timer.

## 1.7.5

- The arm-flag switches redraw after toggling (upstream never wrote the new state, so the dashboard showed the old value until the next update). Tests updated for the 1.7.4 default change.

## 1.7.4

- The arm-flag switches (exit sounds, entry delay, arm-stay instant, silent disarming) keep the library defaults on a fresh install instead of starting off. Upstream treated a missing saved state as off, so a new install armed from Home Assistant with no entry delay.

## 1.7.3

- The parent-device lookup uses `async_get_device_by_identifier` (the current registry API) instead of the deprecated `async_get_device`.

## 1.7.2

- Child devices (partitions, zones, automation devices) link to the panel with `via_device_id` resolved from the device registry instead of the deprecated `via_device` tuple. On HA 2026.9 the deprecation is raised as an error when an entity is re-added from the settings UI, which is how the alarm entity failed to come back after a rename.

## 1.7.1

- TLS security level for the panel connection back to 0 (M3 reverted): a real IQ Panel fails level 1 with `CA_MD_TOO_WEAK`. Trust remains the pinned panel CA plus the TLS 1.2 floor; see VENDORED.md.

# CHANGELOG

<!-- version list -->

## v1.7.0 (2026-09-07)

Security release: the September 2026 audit of the integration and of
`qolsys-controller` 1.7.1, all 18 findings. The library is now vendored under
`custom_components/qolsys_panel/vendor/qolsys_controller/` so the findings that
live in it could be fixed; `custom_components/qolsys_panel/vendor/VENDORED.md`
records the upstream version, every change and the residual risks.

### Breaking Changes

- **Disarming now requires a user code** (C1). Existing config entries are
  migrated to 1.1 with the option forced on; add your codes to
  `config/qolsys_panel/users.conf` and see the README section "User Codes,
  Arming and Disarming". Arming stays code-optional.
- **`users.conf` is rewritten as hashes** (H3). A cleartext `user_code` is
  hashed on the next start and the file is replaced, `0600`. Malformed entries
  now raise instead of being silently stored as `None`.
- **`qolsys-controller` is no longer a requirement** of the integration; the
  manifest declares the vendored code's own dependencies (`aiofiles`,
  `aiomqtt`, `paho-mqtt`, `cryptography`, `passlib`, `zeroconf`).

### Bug Fixes

- **C1**: disarm requires a code by default (`DEFAULT_DISARM_CODE_REQUIRED`),
  with a config-entry migration, and the integration validates the code before
  any disarm command is built.
- **H1**: the pairing window accepts one peer, enforces the expected panel
  address when it is known, logs the peer, binds the listener only for the
  window, and validates the certificate and CA the panel returns before writing
  them. Full client authentication is not implementable without a panel; the
  residual is documented.
- **H2**: PKI key material is written `0600` in `0700` directories, with a
  one-time repair pass for installations paired before this release.
- **H3**: user codes are stored as salted PBKDF2-SHA256 hashes and verified in
  constant time.
- **M1**: the config flow restores the log levels it raised, instead of leaving
  the library at DEBUG until a restart.
- **M2**: the controller notifies observers from the state transition itself, so
  entities go unavailable on RECONNECTING deterministically.
- **M3**: TLS to the panel moves from `@SECLEVEL=0` to `@SECLEVEL=1`.
- **M4**: entities register an explicit state-write callback instead of
  `schedule_update_ha_state`, which the library was calling with
  `force_refresh=True` (a Task per event).
- **M5**: `check_config_directory` and `auto_discover_pki` run off the event
  loop.
- **M7**: `Entity` is imported from `homeassistant.helpers.entity`.
- **M8**: the MQTT bridge is pinned off and setup fails if it is not; its client
  verifies the broker certificate and its disarm path refuses without a valid
  code.
- **L1**: the open-safety-zone arming guard is restored.
- **L2**: the zone AC-status docstring matches the code.
- **L3**: `assert` guards that matter became explicit errors.
- **L4**: `get_local_ip` returns the first IPv4 of the default adapter and logs
  when there is none.
- **L5**: covered by H3 (constant-time comparison).

### Review Fixes

An independent review of the audit fixes found two blocking issues in the H1
mitigation surface and nine smaller ones; all are addressed here.

- **B1**: the "pair on a network you trust" notice was added to `strings.json`
  only, and Home Assistant serves config-flow text from
  `translations/<lang>.json`, so no user ever saw it. Copied across, with a test
  that keeps the two files identical.
- **B2**: the expected-panel-address check was inert on the autodiscovery path,
  because the flow started pairing with an empty host and discarded the address
  DHCP/zeroconf had already found. That check is the only control that stops an
  attacker winning the mDNS race, so it now gets the discovered address.
- **N1**: the PKI permission repair pass no longer acts through symlinks.
- **N2**: the config flow restores its log levels on every exit, including the
  two `AbortFlow` paths and a dialog the user simply closes.
- **N3**: a warning and a repair issue when a code is required to disarm but
  `users.conf` holds none - previously every code was refused with nothing in
  the log to say why.
- **N4**: a malformed `users.conf` row is logged, counted and skipped instead of
  failing the config entry and removing every entity. The file is left as
  written so the row can be fixed.
- **N5**: platform setups raise `ValueError` for a missing unique_id;
  `ConfigEntryNotReady` from a forwarded platform is not retried by HA.
- **N6**: one raising observer can no longer break the controller's reconnect
  loop.
- **N7**: the migration's warning no longer looks up the disarm option with the
  arm constant.
- **N8**: `follow_imports = skip` dropped, so call sites into the vendored
  library are type-checked under any mypy invocation. The decision not to delete
  the unused `mqtt_bridge` package yet is recorded in VENDORED.md.
- **N9**: the write-then-chmod window on PKI files is left as is, deliberately,
  with the reasoning recorded: the containing directory is 0700 before the file
  exists.

Two behaviours worth knowing about before upgrading, both now in the README:
**disarming from Home Assistant fails until `config/qolsys_panel/users.conf`
exists**, and **arming fails while a safety zone (smoke, CO, water) is open**.

### Testing

- **M6**: the suite runs against Home Assistant 2026.9.1
  (pytest-homeassistant-custom-component 0.13.364) and against the vendored
  library, with the PyPI wheel uninstalled.
- **L6**: 296 tests -> 365, including the previously untested paths: pairing
  server (guards and a full handshake), PKI file modes, user-code hashing,
  controller state notification, disarm without a code, and entity availability
  driven by the real controller.


## v1.6.1 (2026-08-27)

### Bug Fixes

- Disable automatic debug log level
  ([`978c302`](https://github.com/EHylands/ha-qolsys-panel/commit/978c3020b1c472d4224f09207603cd8bc4a32ae8))

### Chores

- **deps**: Bump gitpython in the pip group across 1 directory
  ([#113](https://github.com/EHylands/ha-qolsys-panel/pull/113),
  [`17930cf`](https://github.com/EHylands/ha-qolsys-panel/commit/17930cf586d06babd816eae22f2931cddc972232))


## v1.6.0 (2026-08-25)

### Chores

- Semantic relase update
  ([`353160f`](https://github.com/EHylands/ha-qolsys-panel/commit/353160f5f745c5392b4f7e02cacfad536174afe5))

- **deps**: Bump mypy from 2.3.0 to 2.3.1
  ([#112](https://github.com/EHylands/ha-qolsys-panel/pull/112),
  [`63cf6d1`](https://github.com/EHylands/ha-qolsys-panel/commit/63cf6d108692b74c02d7390dfd0f42a06f090943))

- **deps**: Bump qolsys-controller from 1.6.7 to 1.7.0
  ([#110](https://github.com/EHylands/ha-qolsys-panel/pull/110),
  [`aa53f30`](https://github.com/EHylands/ha-qolsys-panel/commit/aa53f30f1b076700ff2a13cbadd9fd50742ccd92))

### Features

- Show pending status on alarm control panel during entry delay
  ([`232332b`](https://github.com/EHylands/ha-qolsys-panel/commit/232332b009a22648f2704f41af8c6221d19199af))


## v1.5.0 (2026-08-10)

### Features

- Bump qolsys-controller to 1.6.7
  ([`633d89a`](https://github.com/EHylands/ha-qolsys-panel/commit/633d89aa547dadbc636ed79b26611fbb17f1ffbb))

- Bump qolsys-controller to 1.6.7
  ([`bae01b2`](https://github.com/EHylands/ha-qolsys-panel/commit/bae01b2fe2243f64f3e747c1b0957f085314358a))


## v1.4.0 (2026-07-24)

### Features

- Add require disarm code option ([#101](https://github.com/EHylands/ha-qolsys-panel/pull/101),
  [`ba8e2bf`](https://github.com/EHylands/ha-qolsys-panel/commit/ba8e2bf252175f625149f91aca731ce0a43675c6))

- Feature update
  ([`9e8303e`](https://github.com/EHylands/ha-qolsys-panel/commit/9e8303efbc6711f3f1bb1775ab157f6bdcb55d1a))

- Feature update ([#101](https://github.com/EHylands/ha-qolsys-panel/pull/101),
  [`ba8e2bf`](https://github.com/EHylands/ha-qolsys-panel/commit/ba8e2bf252175f625149f91aca731ce0a43675c6))


## v1.3.0 (2026-07-05)

### Features

- Adding partition quick exit service
  ([`0086271`](https://github.com/EHylands/ha-qolsys-panel/commit/0086271f29ed6f22f13a4104d6f7bd1bfef7438b))

- Adding partition quick exit service
  ([`885bc81`](https://github.com/EHylands/ha-qolsys-panel/commit/885bc8137d6468ebd9f8846ce3675a3937a92bc5))


## v1.2.8 (2026-06-24)

### Bug Fixes

- Bump qolsys-controller
  ([`3bf2e05`](https://github.com/EHylands/ha-qolsys-panel/commit/3bf2e05904d63a26397b0163f25601500cea43b7))


## v1.2.7 (2026-06-21)

### Bug Fixes

- Allow controller to parse list fan_mode
  ([`ef4c3cc`](https://github.com/EHylands/ha-qolsys-panel/commit/ef4c3cc8c2ac1cefdc9a32c5cfa150cd2d9a40f9))


## v1.2.6 (2026-06-14)

### Bug Fixes

- Add garageTilt1 zone sensor group
  ([`b2df5cd`](https://github.com/EHylands/ha-qolsys-panel/commit/b2df5cd3a2b78260237ba37a49fe93046c5c7fd3))

### Chores

- Update issue template
  ([`2c75e14`](https://github.com/EHylands/ha-qolsys-panel/commit/2c75e14a003592ff3accfc4cb188d322b0f2d884))


## v1.2.5 (2026-06-08)

### Bug Fixes

- Enable auto-bypass for safety sensor when enabled on pane;
  ([`54f2778`](https://github.com/EHylands/ha-qolsys-panel/commit/54f27784fa3009f2a77a7e31e79575c48f20920c))


## v1.2.4 (2026-06-08)

### Bug Fixes

- Enable auto-bypass for safety zone when enable on main panel
  ([`682565f`](https://github.com/EHylands/ha-qolsys-panel/commit/682565f93a5670d6a4fbd31108f1a6f81113cbf4))


## v1.2.3 (2026-06-08)

### Bug Fixes

- Bump version
  ([`9da9407`](https://github.com/EHylands/ha-qolsys-panel/commit/9da9407bfdddae923308b836a09d4dab2f969b3e))


## v1.2.1 (2026-05-27)

### Bug Fixes

- Bump qolsys-controller 1.3.2
  ([`da28175`](https://github.com/EHylands/ha-qolsys-panel/commit/da28175916c9aa809fee7ec547bac8ab7af84869))


## v1.2.0 (2026-05-25)

### Bug Fixes

- Bump version
  ([`008de9c`](https://github.com/EHylands/ha-qolsys-panel/commit/008de9c0c03b6ace9623323b92cfbe70e71c76eb))

- Removing panel.connected value
  ([`1b4bc01`](https://github.com/EHylands/ha-qolsys-panel/commit/1b4bc01aedba68139903849822d6b97e17f010c6))

### Features

- Bump qolsys-controller 1.3.0
  ([`5945e65`](https://github.com/EHylands/ha-qolsys-panel/commit/5945e6545590a74724983577da01e79265ba5424))


## v1.1.1 (2026-05-19)


## v1.1.0-beta.4 (2026-05-19)


## v1.1.0 (2026-05-18)


## v1.0.3-beta.4 (2026-05-18)

### Bug Fixes

- Prevent reconnect loop on cofiguration error
  ([`eaee256`](https://github.com/EHylands/ha-qolsys-panel/commit/eaee25693b369d60fd8d05d87652a56cde3bf3e0))


## v1.0.3-beta.3 (2026-05-16)

### Bug Fixes

- Partition bypass last error
  ([`f220572`](https://github.com/EHylands/ha-qolsys-panel/commit/f2205723ee43bdcaf1e97a2673927427615a4a3c))


## v1.0.3-beta.2 (2026-05-16)

### Features

- Adding partition last_error sensor
  ([`83771b6`](https://github.com/EHylands/ha-qolsys-panel/commit/83771b60a46362f58f0c74c19178ac8bb454927f))


## v1.0.3-beta.1 (2026-05-16)

### Chores

- Badge position in readme.md
  ([`45136f5`](https://github.com/EHylands/ha-qolsys-panel/commit/45136f501501a305264738261e3e08fb9a336172))

- Change workflow name
  ([`962c8e6`](https://github.com/EHylands/ha-qolsys-panel/commit/962c8e6c3aa254b0c51ea0577049a09b14de3035))

- Update badge
  ([`815be67`](https://github.com/EHylands/ha-qolsys-panel/commit/815be67c6d8a11d104a7f5d71861163a89120721))


## v1.0.3 (2026-05-11)

### Bug Fixes

- Cryptography>=44.0.1,<=47.0.0 requirement for older ha installs
  ([`2a93c46`](https://github.com/EHylands/ha-qolsys-panel/commit/2a93c4638d8595fe9dd65137f17a43322c3b9ec2))


## v1.0.2 (2026-05-11)

### Bug Fixes

-
  ([`33d845c`](https://github.com/EHylands/ha-qolsys-panel/commit/33d845c2ac02ca198905c0024e6829ea9a5d358b))


## v1.0.1 (2026-05-08)

### Bug Fixes

- Bump qolsys-controller 1.0.21 - resolve issue where panel failed to reconnect
  ([`d3e0bc3`](https://github.com/EHylands/ha-qolsys-panel/commit/d3e0bc3ae986f0e4dd0319f5e9e841608160cc2e))


## v1.0.0 (2026-05-07)


## v0.5.0-beta.13 (2026-05-07)

### Bug Fixes

- Bump qolsys-controller 1.0.20
  ([`267c66e`](https://github.com/EHylands/ha-qolsys-panel/commit/267c66ecb85c669e0c0811e7398d09f09f2df9a0))


## v0.5.0-beta.12 (2026-05-07)

### Features

- Bump to qolsys-controller 1.0.19
  ([`65dd4be`](https://github.com/EHylands/ha-qolsys-panel/commit/65dd4be124bff13fedff8018f55fec7f4faab788))


## v0.5.0-beta.11 (2026-05-07)

### Features

- Ci-cd 10
  ([`0c8c17d`](https://github.com/EHylands/ha-qolsys-panel/commit/0c8c17d8e36c82148a85002a295dc336fa776bc3))

- Ci-cd 11
  ([`ae1065f`](https://github.com/EHylands/ha-qolsys-panel/commit/ae1065f46b58649f5220f666d96688a13aa1cbaf))

- Ci-cd 13
  ([`434476f`](https://github.com/EHylands/ha-qolsys-panel/commit/434476f067f52687d2df4159b118fca7f4f8cfdf))

- Ci-cd 2
  ([`54ec40f`](https://github.com/EHylands/ha-qolsys-panel/commit/54ec40f8a3b862d19395606e71d9c7df078f8bc3))

- Ci-cd 3
  ([`2e2ce73`](https://github.com/EHylands/ha-qolsys-panel/commit/2e2ce736d58d9d1b1f1e2693671550f8ce40dc35))

- Ci-cd 4
  ([`2e81e8c`](https://github.com/EHylands/ha-qolsys-panel/commit/2e81e8c3bb7bc03bfc405a0915721370734d1352))

- Ci-cd 5
  ([`8af8e9c`](https://github.com/EHylands/ha-qolsys-panel/commit/8af8e9cc4123131e05eebe96468bcdd664cd6ca2))

- Ci-cd 6
  ([`8bdff46`](https://github.com/EHylands/ha-qolsys-panel/commit/8bdff46ddd16ef06e1c5c45d2b66041d6b8f5726))

- Ci-cd 7
  ([`65571c0`](https://github.com/EHylands/ha-qolsys-panel/commit/65571c0f8bc6fdaf321c39aeb3075bb9df63274c))

- Ci-cd 8
  ([`5655e90`](https://github.com/EHylands/ha-qolsys-panel/commit/5655e90a9887d540dbec2279433a5a58ca2fda44))

- Ci-cd 9
  ([`10196c8`](https://github.com/EHylands/ha-qolsys-panel/commit/10196c8b3f4ba47169f877990293123ac025ecc9))

- Create ci-cd pipeline
  ([`9717526`](https://github.com/EHylands/ha-qolsys-panel/commit/971752645783387900a277629b1971e6a09661f7))

- Ct-cd 12
  ([`0d828b1`](https://github.com/EHylands/ha-qolsys-panel/commit/0d828b1e34e001b5ef357b64925ba501f112a56b))


## v1.0.0-beta.1 (2026-05-06)

### Features

- Ci-cd 10
  ([`0c8c17d`](https://github.com/EHylands/ha-qolsys-panel/commit/0c8c17d8e36c82148a85002a295dc336fa776bc3))

- Ci-cd 11
  ([`ae1065f`](https://github.com/EHylands/ha-qolsys-panel/commit/ae1065f46b58649f5220f666d96688a13aa1cbaf))

- Ci-cd 2
  ([`54ec40f`](https://github.com/EHylands/ha-qolsys-panel/commit/54ec40f8a3b862d19395606e71d9c7df078f8bc3))

- Ci-cd 3
  ([`2e2ce73`](https://github.com/EHylands/ha-qolsys-panel/commit/2e2ce736d58d9d1b1f1e2693671550f8ce40dc35))

- Ci-cd 4
  ([`2e81e8c`](https://github.com/EHylands/ha-qolsys-panel/commit/2e81e8c3bb7bc03bfc405a0915721370734d1352))

- Ci-cd 5
  ([`8af8e9c`](https://github.com/EHylands/ha-qolsys-panel/commit/8af8e9cc4123131e05eebe96468bcdd664cd6ca2))

- Ci-cd 6
  ([`8bdff46`](https://github.com/EHylands/ha-qolsys-panel/commit/8bdff46ddd16ef06e1c5c45d2b66041d6b8f5726))

- Ci-cd 7
  ([`65571c0`](https://github.com/EHylands/ha-qolsys-panel/commit/65571c0f8bc6fdaf321c39aeb3075bb9df63274c))

- Ci-cd 8
  ([`5655e90`](https://github.com/EHylands/ha-qolsys-panel/commit/5655e90a9887d540dbec2279433a5a58ca2fda44))

- Ci-cd 9
  ([`10196c8`](https://github.com/EHylands/ha-qolsys-panel/commit/10196c8b3f4ba47169f877990293123ac025ecc9))

- Create ci-cd pipeline
  ([`9717526`](https://github.com/EHylands/ha-qolsys-panel/commit/971752645783387900a277629b1971e6a09661f7))


## v0.5.0-beta.10 (2026-05-02)


## v0.5.0-beta.9 (2026-05-02)


## v0.5.0-beta.8 (2026-04-27)


## v0.5.0-beta.7 (2026-04-20)


## v0.5.0-beta.6 (2026-04-13)


## v0.5.0-beta.5 (2026-04-13)


## v0.5.0-beta.4 (2026-04-13)


## v0.5.0-beta.3 (2026-04-12)


## v0.5.0-beta.2 (2026-04-12)


## v0.5.0-beta.1 (2026-04-12)


## v0.5.0 (2026-04-12)


## v0.4.5 (2026-03-28)


## v0.4.4 (2026-03-27)


## v0.4.4-beta.7 (2026-03-27)


## v0.4.4-beta.6 (2026-03-27)


## v0.4.4-beta.5 (2026-03-27)


## v0.4.4-beta.4 (2026-03-24)


## v0.4.4-beta.3 (2026-03-22)


## v0.4.4-beta.2 (2026-03-22)


## v0.4.4-beta.1 (2026-03-20)


## v0.4.4 (2026-03-20)


## v0.4.3 (2026-03-10)


## v0.4.2 (2026-03-08)


## v0.4.2-beta.5 (2026-03-08)


## v0.4.2-beta.4 (2026-03-07)


## v0.4.2-beta.3 (2026-03-07)


## v0.4.2-beta.2 (2026-03-07)


## v0.4.2-beta.1 (2026-03-07)


## v0.4.2 (2026-03-06)

### Documentation

- Add Media Player (TTS) to supported entities in README
  ([`eb0f4c7`](https://github.com/EHylands/ha-qolsys-panel/commit/eb0f4c7aadd04a7fb7ec0bfa7a54979516606b38))


## v0.4.1 (2026-03-04)


## v0.4.1 (2026-03-04)


## v0.4.0 (2026-03-02)


## v0.4.0-beta.28 (2026-03-02)


## v0.4.0-beta.27 (2026-02-28)


## v0.4.0-beta.26 (2026-02-28)


## v0.4.0-beta.25 (2026-02-26)


## v0.4.0-beta.24 (2026-02-25)


## v0.4.0-beta.23 (2026-02-25)


## v0.4.0-beta.22 (2026-02-24)


## v0.4.0-beta.21 (2026-02-24)


## v0.4.0-beta.20 (2026-02-23)


## v0.4.0-beta.19 (2026-02-23)


## v0.4.0-beta.18 (2026-02-23)


## v0.4.0-beta.17 (2026-02-23)


## v0.4.0-beta.16 (2026-02-22)


## v0.4.0-beta.15 (2026-02-22)


## v0.4.0-beta.14 (2026-02-20)


## v0.4.0-beta.13 (2026-02-20)


## v0.4.0-beta.12 (2026-02-19)


## v0.4.0-beta.11 (2026-02-19)


## v0.4.0-beta.10 (2026-02-15)


## v0.4.0-beta.9 (2026-02-05)


## v0.4.0-beta.8 (2026-02-05)


## v0.4.0-beta.7 (2026-02-05)


## v0.4.0-beta.6 (2026-02-03)


## v0.4.0-beta.4 (2026-02-02)


## v0.4.0-beta.3 (2026-02-02)


## v0.4.0-beta.2 (2026-02-02)


## v0.4.0-beta.1 (2026-02-02)


## v0.4.0 (2026-02-01)


## v0.3.0 (2026-01-28)


## v0.3.0-beta.10 (2026-01-25)


## v0.3.0-beta.9 (2026-01-25)


## v0.3.0-beta.8 (2026-01-24)


## v0.3.0-beta.7 (2026-01-24)


## v0.3.0-beta.6 (2026-01-21)


## v0.3.0-beta.5 (2026-01-19)


## v0.3.0-beta.4 (2026-01-18)


## v0.3.0-beta.3 (2026-01-18)


## v0.3.0-beta.2 (2026-01-18)


## v0.3.0-beta.1 (2026-01-17)


## v0.3.0 (2026-01-15)


## v0.2.7 (2026-01-14)


## v0.2.6 (2026-01-11)


## v0.2.5 (2026-01-11)


## v0.2.4 (2026-01-10)


## v0.2.3 (2026-01-09)


## v0.2.2 (2026-01-09)


## v0.2.0 (2026-01-09)


## v0.2.1 (2026-01-08)


## v0.1.0 (2026-01-08)


## v0.0.24-beta.34 (2026-01-08)


## v0.0.24-beta.33 (2026-01-05)


## v0.0.24-beta.32 (2026-01-05)


## v0.0.24-beta.31 (2026-01-05)


## v0.0.24-beta.30 (2026-01-04)


## v0.0.24-beta.29 (2026-01-03)


## v0.0.24-beta.28 (2026-01-03)


## v0.0.24-beta.27 (2026-01-02)


## v0.0.24-beta.26 (2026-01-02)


## v0.0.24-beta.24 (2026-01-02)


## v0.0.24-beta.23 (2026-01-02)


## v0.0.24-beta.22 (2026-01-01)


## v0.0.24-beta.21 (2026-01-01)


## v0.0.24-beta.20 (2026-01-01)


## v0.0.24-beta.18 (2026-01-01)


## v0.0.24-beta.16 (2025-12-30)


## v0.0.24-beta.15 (2025-12-30)


## v0.0.24-beta.14 (2025-12-30)


## v0.0.24-beta.13 (2025-12-30)


## v0.0.24-beta.12 (2025-12-29)


## v0.0.24-beta.11 (2025-12-28)


## v0.0.24-beta.9 (2025-12-26)


## v0.0.24-beta.8 (2025-12-26)


## v0.0.25-beta.6 (2025-12-26)


## v0.0.24-beta.5 (2025-12-24)


## v0.0.24-beta.4 (2025-12-24)


## v0.0.24-beta.3 (2025-12-24)


## v0.0.24-beta.2 (2025-12-24)


## v0.0.24-beta.1 (2025-12-23)


## v0.0.24 (2025-12-23)


## v0.0.23 (2025-12-23)


## v0.0.23-beta.1 (2025-12-21)


## v0.0.23 (2025-12-21)


## v0.0.22 (2025-12-21)


## v0.0.22-beta.3 (2025-12-13)


## v0.0.22-beta.2 (2025-12-13)


## v0.0.22 (2025-12-10)


## v0.0.21 (2025-12-09)


## v0.0.20 (2025-12-08)


## v0.0.19 (2025-12-05)


## v0.0.19-beta.4 (2025-11-20)


## v0.0.19-beta.3 (2025-11-20)


## v0.0.19-beta.2 (2025-11-19)


## v0.0.19-beta.1 (2025-11-19)


## v0.0.19 (2025-11-19)


## v0.0.18 (2025-11-12)


## v0.0.17 (2025-11-11)


## v0.0.16 (2025-11-11)


## v0.0.15 (2025-11-10)


## v0.0.14 (2025-11-09)


## v0.0.13 (2025-11-09)


## v0.0.12 (2025-11-09)


## v0.0.11 (2025-11-08)


## v0.0.10 (2025-11-08)


## v0.0.9 (2025-11-08)


## v0.0.8 (2025-11-08)


## v0.0.7 (2025-10-31)

### Bug Fixes

- Complete thermostat climate control implementation
  ([`374b58f`](https://github.com/EHylands/ha-qolsys-panel/commit/374b58fb8f4719b365209a1f51d643cdf4528a2d))


## v0.0.6 (2025-10-28)


## v0.0.6-beta.8 (2025-10-28)


## v0.0.6-beta.7 (2025-10-28)


## v0.0.6-beta.4 (2025-10-28)


## v0.0.6-beta.3 (2025-10-27)


## v0.0.6-beta.2 (2025-10-27)


## v0.0.6-beta.1 (2025-10-27)


## v0.0.6 (2025-10-27)


## v0.0.5 (2025-10-27)


## v0.0.4 (2025-10-27)


## v0.0.3 (2025-10-27)


## v0.0.2 (2025-10-27)


## v0.0.1 (2025-10-21)

- Initial Release
