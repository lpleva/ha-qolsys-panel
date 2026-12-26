import logging
import sqlite3

from ..errors import QolsysSqlError

LOGGER = logging.getLogger(__name__)

# Rows the panel sent without an id, per table: the newest are kept
MAX_ROWS_WITHOUT_ID = 500


class QolsysTable:
    def __init__(self, db: sqlite3.Connection, cursor: sqlite3.Cursor) -> None:
        self._db: sqlite3.Connection = db
        self._cursor: sqlite3.Cursor = cursor
        self._uri: str = ""
        self._table: str = ""
        self._columns: list[str] = []
        self._abort_on_error: bool = False
        self._implemented: bool = False
        self._report_new_columns: bool = True
        # The columns that say which thing a row is about, for a table read by them
        self._natural_key: tuple[str, ...] = ()
        # False: only the first row without an id is kept
        self._keep_rows_without_id: bool = True

    @property
    def uri(self) -> str:
        return self._uri

    @property
    def table(self) -> str:
        return self._table

    def _create_table(self) -> None:
        if not self._columns:
            msg = "The column list must not be empty."
            raise ValueError(msg)

        primary_key = self._columns[0]
        other_columns = self._columns[1:]

        column_defs = [f"{primary_key} TEXT PRIMARY KEY"]
        column_defs += [f"{col} TEXT" for col in other_columns]

        try:
            query: str = f"CREATE TABLE {self._table} ({', '.join(column_defs)})"
            self._cursor.execute(query)

        except sqlite3.Error as err:
            error = QolsysSqlError(
                {
                    "table": self.table,
                    "query": query,
                    "columns": self._columns,
                }
            )

            if self._abort_on_error:
                raise error from err

    def clear(self) -> None:
        try:
            query = f"DELETE from {self.table}"
            self._cursor.execute(query)

        except sqlite3.Error as err:
            error = QolsysSqlError(
                {
                    "table": self.table,
                    "query": query,
                    "columns": self._columns,
                }
            )

            if self._abort_on_error:
                raise error from err

    @staticmethod
    def _selection_arguments(selection: str | None, selection_argument: list[str] | str | None) -> list[str]:
        # selection: 'zone_id=?, partition_id=?'
        # Firmware 4.4.1: selection_argument: '[3,1]'
        # Firmware 4.6.1: selection_argument: ['3','1']

        # Without a "?" SQLite refuses any argument, and the change was lost
        if not selection or "?" not in selection or selection_argument is None:
            return []

        # Firmware 4.4.1: selection_argument is sent as a string and needs to be converted to an array
        if isinstance(selection_argument, str):
            return [item.strip() for item in selection_argument.strip("[]").split(",")]

        return selection_argument

    def _update_same_thing(self, data: dict[str, str]) -> bool:
        """Give a live insert to the rows about the same thing; False when there are none.

        A second row for one zone would never be read: the reads take the oldest.
        """
        if not self._natural_key or any(data.get(col) in (None, "") for col in self._natural_key):
            return False

        primary_key = self._columns[0]
        where = " AND ".join(f"{col} = :{col}" for col in self._natural_key)
        received = {col: data[col] for col in self._columns if col in data}
        assignments = ", ".join(f"{col} = :{col}" for col in received if col != primary_key)
        self._cursor.execute(f"UPDATE {self.table} SET {assignments} WHERE {where}", received)
        if self._cursor.rowcount == 0:
            return False

        # The row that is read answers to the id just sent, unless another row has it
        if received.get(primary_key) not in (None, ""):
            self._cursor.execute(
                f"UPDATE OR IGNORE {self.table} SET {primary_key} = :{primary_key} "
                f"WHERE rowid = (SELECT MIN(rowid) FROM {self.table} WHERE {where})",
                received,
            )
        return True

    def insert(self, data: dict[str, str], live: bool = True) -> None:
        """Store a row: live from a change message, not live from a full sync."""
        query = f"INSERT INTO {self.table}"

        try:
            if not self._implemented and data is not None:
                LOGGER.warning("New Table format: %s", self.uri)
                LOGGER.warning("Table: %s", self.table)
                LOGGER.warning("Columns: %s", list(data))
                LOGGER.warning("Please Report")
                return

            # Select only known columns
            full_data: dict[str, str | None] = {col: data.get(col, "") for col in self._columns}

            # A row sent without an id is stored with NULL, which never collides: with ""
            # only the first such row was kept. 0 is an id.
            primary_key = self._columns[0]
            if full_data[primary_key] == "" and self._keep_rows_without_id:
                full_data[primary_key] = None

            new_columns = []
            for key in data:
                if key not in self._columns:
                    new_columns.append(key)

            # Warn if new column found in iq2meid database
            if new_columns and self._report_new_columns:
                LOGGER.warning("New column found in iq2meid database")
                LOGGER.warning("Table: %s", self.table)
                LOGGER.warning("New Columns: %s", new_columns)
                LOGGER.warning("Please Report")

            if live and self._update_same_thing(data):
                return

            col_str = ", ".join(full_data.keys())
            placeholder_str = ", ".join([f":{key}" for key in full_data])

            # A row that is already there takes the columns received and keeps the others
            received = ", ".join(f"{col} = excluded.{col}" for col in self._columns[1:] if col in data)
            on_conflict = f"DO UPDATE SET {received}" if received and full_data[primary_key] != "" else "DO NOTHING"

            query = (
                f"INSERT INTO {self.table} ({col_str}) VALUES ({placeholder_str}) ON CONFLICT({primary_key}) {on_conflict}"
            )
            self._cursor.execute(query, full_data)
            if full_data[primary_key] is None:
                self._cursor.execute(
                    f"DELETE FROM {self.table} WHERE {primary_key} IS NULL AND rowid <= "
                    f"(SELECT rowid FROM {self.table} WHERE {primary_key} IS NULL "
                    f"ORDER BY rowid DESC LIMIT 1 OFFSET {MAX_ROWS_WITHOUT_ID})"
                )

        except sqlite3.Error as err:
            error = QolsysSqlError(
                {
                    "table": self.table,
                    "query": query,
                    "columns": self._columns,
                    "content_value": data,
                }
            )

            if self._abort_on_error:
                raise error from err

    def update(
        self, selection: str | None, selection_argument: list[str] | str | None, content_value: dict[str, str] | None
    ) -> None:
        arguments = self._selection_arguments(selection, selection_argument)

        try:
            full_data = {}
            new_columns = []

            # Separate valid and unknown columns
            if content_value is not None:
                for key, value in content_value.items():
                    if key in self._columns:
                        full_data[key] = value
                    else:
                        new_columns.append(key)

            # Warn for unknown columns
            if new_columns and self._report_new_columns:
                LOGGER.warning("New column found in iq2meid database")
                LOGGER.warning("Table: %s", self.table)
                LOGGER.warning("New Columns: %s", new_columns)
                LOGGER.warning("Please Report")

            if not full_data:
                LOGGER.debug("Table %s: update without a known column, skipped", self.table)
                return

            set_clause = ", ".join([f"{key} = ?" for key in full_data])
            set_values = list(full_data.values())

            if selection:
                query = f"UPDATE {self.table} SET {set_clause} WHERE {selection}"
                params = set_values + arguments
            else:
                query = f"UPDATE {self.table} SET {set_clause}"
                params = set_values

            try:
                self._cursor.execute(query, params)
            except sqlite3.IntegrityError:
                # The id belongs to another row: the rest of the message still counts, or a
                # zone's new status is lost and the next resync brings the old one back
                self.update(selection, selection_argument, {k: v for k, v in full_data.items() if k != self._columns[0]})

        except sqlite3.Error as err:
            error = QolsysSqlError(
                {
                    "table": self.table,
                    "query": query,
                    "columns": self._columns,
                    "content_value": content_value,
                    "selection": selection,
                    "selection_argument": selection_argument,
                }
            )

            if self._abort_on_error:
                raise error from err

    def delete(self, selection: str | None, selection_argument: list[str] | str | None) -> None:
        try:
            if selection:
                query = f"DELETE FROM {self.table} WHERE {selection}"
                self._cursor.execute(query, self._selection_arguments(selection, selection_argument))
            else:
                self.clear()

        except sqlite3.Error as err:
            error = QolsysSqlError(
                {
                    "table": self.table,
                    "query": query,
                    "columns": self._columns,
                    "selection": selection,
                    "selection_argument": selection_argument,
                }
            )

            if self._abort_on_error:
                raise error from err
