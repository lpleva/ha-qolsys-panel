"""Two panel settings read the right row, and the debug dump names no user.

Upstream qolsys-controller 1.17.0 (0936006), A3.
"""

import logging
from unittest.mock import MagicMock

from custom_components.qolsys_panel.vendor.qolsys_controller.panel import QolsysPanel


def _with_settings(**settings: str) -> QolsysPanel:
    parser = QolsysPanel(MagicMock())
    for number, (name, value) in enumerate(settings.items(), 1):
        parser.db.table_qolsyssettings.insert(
            {"_id": str(number), "partition_id": "0", "name": name, "value": value}
        )
    return parser


def test_a3_long_exit_delay_reads_its_own_row() -> None:
    parser = _with_settings(TIMER_LONG_ENTRY_DELAY="45", TIMER_LONG_EXIT_DELAY="90")
    assert parser.TIMER_LONG_EXIT_DELAY == "90"
    assert parser.TIMER_LONG_ENTRY_DELAY == "45"


def test_a3_panel_scenes_setting_returns() -> None:
    assert _with_settings(PANEL_SCENES_SETTING="true").PANEL_SCENES_SETTING == "true"


def test_a3_the_dump_names_no_user(caplog) -> None:
    parser = _with_settings()
    user = MagicMock()
    user.id = 98765
    parser._users = [user]
    caplog.set_level(logging.DEBUG)

    parser.dump()

    assert "Panel Information" in caplog.text
    assert "98765" not in caplog.text
