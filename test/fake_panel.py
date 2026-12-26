"""A stand-in for the panel's MQTT broker, under the real QolsysController.

run_forever, the supervisor, the listener and the command queue all run for real;
only the socket is replaced. Every command the controller publishes is recorded,
so a test can assert that nothing but the connect sequence went out.
"""

import asyncio
from collections.abc import Callable
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import aiomqtt
from conftest import RANDOM_MAC

from custom_components.qolsys_panel.vendor.qolsys_controller.controller import QolsysController
from custom_components.qolsys_panel.vendor.qolsys_controller.enum_qolsys import ControllerState

PROVIDER = "content://com.qolsys.qolsysprovider."
SENSOR_URI = PROVIDER + "SensorContentProvider/sensor"
PARTITION_URI = PROVIDER + "PartitionContentProvider/partition"
SETTINGS_URI = PROVIDER + "QolsysSettingsProvider/qolsyssettings"
STATE_URI = PROVIDER + "StateContentProvider/state"
ALARMED_URI = PROVIDER + "AlarmedSensorProvider/alarmedsensor"

RESPONSE_TOPIC = "response_" + RANDOM_MAC

# What the connect sequence and the keep-alive send, today and after this change.
CONNECT_COMMANDS = {"connect_v204", "pingevent", "pair_status_request", "syncdatabase"}

DATABASE: list[dict[str, Any]] = [
    {
        "uri": PARTITION_URI,
        "resultSet": [{"_id": "1", "partition_id": "0", "name": "House"}],
    },
    {
        "uri": SETTINGS_URI,
        "resultSet": [
            {"_id": "1", "partition_id": "0", "name": "SYSTEM_STATUS", "value": "DISARM"}
        ],
    },
    {
        "uri": SENSOR_URI,
        "resultSet": [
            {
                "_id": str(zone),
                "zoneid": str(zone),
                "partition_id": "0",
                "sensorname": f"Zone {zone}",
                "sensorstatus": "Closed",
                "sensortype": "Door_Window",
                "sensorgroup": "entryexitdelay",
            }
            for zone in (1, 2)
        ],
    },
]


def sensor_update(zone: str, status: str) -> dict[str, Any]:
    """The panel's message for a zone that opened or closed."""
    return {
        "eventName": "dbChanged",
        "dbOperation": "update",
        "uri": SENSOR_URI,
        "selection": "zoneid=?",
        "selectionArgs": [zone],
        "contentValues": {"zoneid": zone, "sensorstatus": status},
    }


class _Connection:
    """One MQTT connection: the part of aiomqtt.Client the controller uses."""

    def __init__(self, panel: "FakePanel") -> None:
        self._panel = panel
        self.inbox: asyncio.Queue[Any] = asyncio.Queue()

    async def __aenter__(self) -> "_Connection":
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def subscribe(self, *_: Any, **__: Any) -> None:
        return None

    async def publish(self, _topic: str, payload: str, _qos: int) -> None:
        command = json.loads(payload)
        self._panel.sent.append(command["eventName"])
        self._panel.on_publish(command["eventName"])
        reply = {"requestID": command["requestID"], "responseStatus": "success"}
        if command["eventName"] == "syncdatabase":
            reply |= self._panel.next_sync()
        self.deliver(RESPONSE_TOPIC, json.dumps(reply).encode())

    def deliver(self, topic: str, payload: Any) -> None:
        self.inbox.put_nowait(
            SimpleNamespace(topic=aiomqtt.Topic(topic), payload=payload)
        )

    @property
    async def messages(self) -> Any:
        while True:
            item = await self.inbox.get()
            if isinstance(item, BaseException):
                raise item
            yield item


class FakePanel:
    """Runs a real controller against a scripted panel.

    syncs: what each database sync answers with, in order; the last one repeats.
    delays: every reconnect delay the supervisor asked for.
    """

    def __init__(self, monkeypatch: Any, syncs: list[dict[str, Any]] | None = None) -> None:
        self.controller = QolsysController()
        self.controller.settings.random_mac = RANDOM_MAC
        self.controller._is_configured = True
        self.syncs = syncs or [{"fulldbdata": DATABASE}]
        self.sent: list[str] = []
        self.delays: list[float] = []
        self.connections: list[_Connection] = []
        self.on_publish: Callable[[str], None] = lambda _event: None
        self.controller.mqtt_open_transport_task = AsyncMock(side_effect=self._open)
        self.task: asyncio.Task[None] | None = None

        real_sleep = asyncio.sleep

        async def sleep(delay: float, *args: Any) -> None:
            if self.controller.controller_state is ControllerState.RECONNECTING:
                self.delays.append(delay)
            # The keep-alive and meter loops (300 s) stay asleep; the 2 s settle
            # time and the reconnect delays pass at once.
            await real_sleep(delay if delay == 300 and not self._reconnecting() else 0)

        monkeypatch.setattr(asyncio, "sleep", sleep)
        self._real_sleep = real_sleep

    def _reconnecting(self) -> bool:
        return self.controller.controller_state is ControllerState.RECONNECTING

    async def _open(self) -> _Connection:
        self.connections.append(_Connection(self))
        return self.connections[-1]

    def next_sync(self) -> dict[str, Any]:
        return self.syncs.pop(0) if len(self.syncs) > 1 else self.syncs[0]

    def send(self, message: Any, topic: str = "iq2meid") -> None:
        """Deliver a message on the current connection (bytes go out as they are)."""
        payload = message if isinstance(message, bytes) else json.dumps(message).encode()
        self.connections[-1].deliver(topic, payload)

    def fail(self, error: BaseException) -> None:
        """Make the current connection's message stream raise."""
        self.connections[-1].inbox.put_nowait(error)

    async def until(self, condition: Callable[[], bool]) -> None:
        """Let the loop run until the condition holds (at most 2 s)."""
        async with asyncio.timeout(2):
            while not condition():
                await self._real_sleep(0.001)

    async def settle(self) -> None:
        """Let everything already queued be handled."""
        for _ in range(50):
            await self._real_sleep(0)

    async def start(self, **kwargs: Any) -> None:
        self.task = asyncio.create_task(self.controller.run_forever(**kwargs))

    async def connect(self) -> None:
        await self.start()
        await self.until(
            lambda: self.controller.controller_state is ControllerState.CONNECTED
        )

    async def stop(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()
        if self.task is not None:
            await asyncio.wait({self.task}, timeout=2)

    def zone_status(self, zone_id: str) -> str | None:
        zone = self.controller.state.zone(zone_id)
        return None if zone is None else str(zone.sensorstatus.value)
