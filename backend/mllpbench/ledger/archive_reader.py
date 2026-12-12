"""只读归档册读取（封存册，严禁与在途落地册同一视图混读）。"""

from __future__ import annotations

from mllpbench.store.sqlite_store import SqliteStore


class ArchiveReader:
    def __init__(self, store: SqliteStore) -> None:
        self.store = store

    def list_archived(self, limit: int = 40) -> list[dict]:
        return self.store.fetchall(
            """
            SELECT id, control_id, message_type, ledger_class, archived_at, byte_size
            FROM archive_ledger
            WHERE ledger_class = 'sealed'
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        )

    def get_payload(self, archive_id: int) -> str | None:
        row = self.store.fetchone(
            "SELECT payload_text FROM archive_ledger WHERE id = ?",
            (archive_id,),
        )
        if row is None:
            return None
        return str(row["payload_text"])
