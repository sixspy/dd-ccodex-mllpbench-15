"""仓储层。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from mllpbench.store.sqlite_store import SqliteStore


class OperatorRepo:
    def __init__(self, store: SqliteStore) -> None:
        self.store = store

    def by_login(self, login: str) -> dict | None:
        return self.store.fetchone("SELECT * FROM operators WHERE login = ?", (login,))


class SessionRepo:
    def __init__(self, store: SqliteStore) -> None:
        self.store = store

    def save(self, token: str, operator_id: int, expires_at: str) -> None:
        self.store.execute(
            "INSERT INTO sessions(token, operator_id, expires_at) VALUES (?,?,?)",
            (token, operator_id, expires_at),
        )

    def get(self, token: str) -> dict | None:
        return self.store.fetchone("SELECT * FROM sessions WHERE token = ?", (token,))

    def delete(self, token: str) -> None:
        self.store.execute("DELETE FROM sessions WHERE token = ?", (token,))


class PatientRepo:
    def __init__(self, store: SqliteStore) -> None:
        self.store = store

    def all_ids(self) -> set[str]:
        rows = self.store.fetchall("SELECT patient_id FROM patients")
        return {str(r["patient_id"]) for r in rows}

    def list(self, limit: int = 100) -> list[dict]:
        return self.store.fetchall("SELECT * FROM patients ORDER BY id LIMIT ?", (limit,))


class MessageRepo:
    def __init__(self, store: SqliteStore) -> None:
        self.store = store

    def insert(self, row: dict) -> int:
        cur = self.store.execute(
            """
            INSERT INTO messages (
                control_id, message_type, payload_text, route_profile,
                status, issues_json, byte_size, ledger_class, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                row["control_id"],
                row["message_type"],
                row["payload_text"],
                row["route_profile"],
                row["status"],
                row.get("issues_json", "[]"),
                row.get("byte_size", 0),
                row.get("ledger_class", "live"),
                row["created_at"],
                row["updated_at"],
            ),
        )
        return int(cur.lastrowid)

    def update_status(self, message_id: int, status: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self.store.execute(
            "UPDATE messages SET status = ?, updated_at = ? WHERE id = ?",
            (status, now, message_id),
        )

    def list_by_status(self, status: str, limit: int = 50) -> list[dict]:
        return self.store.fetchall(
            "SELECT * FROM messages WHERE status = ? AND ledger_class = 'live' "
            "ORDER BY id DESC LIMIT ?",
            (status, limit),
        )

    def by_control_id(self, control_id: str) -> dict | None:
        return self.store.fetchone(
            "SELECT * FROM messages WHERE control_id = ? ORDER BY id DESC LIMIT 1",
            (control_id,),
        )

    def count_in_transit(self) -> int:
        row = self.store.fetchone(
            "SELECT COUNT(*) AS c FROM messages WHERE status = 'in_transit'"
        )
        return int(row["c"]) if row else 0


class QueueStatsRepo:
    def __init__(self, store: SqliteStore) -> None:
        self.store = store

    def snapshot(self) -> dict:
        row = self.store.fetchone("SELECT * FROM queue_stats WHERE id = 1")
        if row is None:
            return {"depth": 0, "soft_limit": 500, "hard_limit": 800}
        return dict(row)

    def bump_depth(self, depth: int) -> None:
        self.store.execute(
            "INSERT INTO queue_stats(id, depth, soft_limit, hard_limit) VALUES (1,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET depth = excluded.depth",
            (depth, 500, 800),
        )


class RejectRepo:
    def __init__(self, store: SqliteStore) -> None:
        self.store = store

    def add(self, control_id: str, reason: str, detail: str = "") -> int:
        now = datetime.now(timezone.utc).isoformat()
        cur = self.store.execute(
            "INSERT INTO reject_corridor(control_id, reason, detail, created_at) VALUES (?,?,?,?)",
            (control_id, reason, detail, now),
        )
        return int(cur.lastrowid)

    def recent(self, limit: int = 40) -> list[dict]:
        return self.store.fetchall(
            "SELECT * FROM reject_corridor ORDER BY id DESC LIMIT ?",
            (limit,),
        )


QUARANTINE_PENDING = "pending"
QUARANTINE_RESIGNED = "resigned"
QUARANTINE_REJECTED = "rejected"


class QuarantineRepo:
    """切口 15 · 混列帧拆解廊：先归独立版本，待核明归属再重签。"""

    def __init__(self, store: SqliteStore) -> None:
        self.store = store

    def add(self, *, control_id: str, reason: str, raw_bytes: bytes, detail: str = "") -> int:
        now = datetime.now(timezone.utc).isoformat()
        cur = self.store.execute(
            """
            INSERT INTO quarantine (
                control_id, reason, raw_bytes, detail, state, version, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?)
            """,
            (control_id, reason, raw_bytes, detail, QUARANTINE_PENDING, 1, now, now),
        )
        return int(cur.lastrowid)

    def by_id(self, item_id: int) -> dict | None:
        return self.store.fetchone("SELECT * FROM quarantine WHERE id = ?", (item_id,))

    def list_pending(self, limit: int = 40) -> list[dict]:
        return self.store.fetchall(
            "SELECT id, control_id, reason, detail, state, version, created_at, updated_at "
            "FROM quarantine WHERE state = ? ORDER BY id DESC LIMIT ?",
            (QUARANTINE_PENDING, limit),
        )

    def list(self, limit: int = 40) -> list[dict]:
        return self.store.fetchall(
            "SELECT id, control_id, reason, detail, state, version, created_at, updated_at "
            "FROM quarantine ORDER BY id DESC LIMIT ?",
            (limit,),
        )

    def resign(self, item_id: int, detail: str = "") -> None:
        """核明归属后重签新版本（version 自增），原始字节仍留档。"""
        now = datetime.now(timezone.utc).isoformat()
        self.store.execute(
            "UPDATE quarantine SET state = ?, version = version + 1, detail = ?, updated_at = ? "
            "WHERE id = ?",
            (QUARANTINE_RESIGNED, detail, now, item_id),
        )

    def claim_pending(self, item_id: int) -> bool:
        """原子认领：仅当仍为 pending 时置为 resigned 并 version+1。

        并发重签同一混列帧时，只有第一路 CAS 成功，其余返回 False，避免重复落册
        造成封存/在途双写。
        """
        now = datetime.now(timezone.utc).isoformat()
        cur = self.store.execute(
            "UPDATE quarantine SET state = ?, version = version + 1, updated_at = ? "
            "WHERE id = ? AND state = ?",
            (QUARANTINE_RESIGNED, now, item_id, QUARANTINE_PENDING),
        )
        return cur.rowcount == 1

    def release_pending(self, item_id: int, detail: str = "") -> None:
        """认领后解析不通过：退回 pending 并把版本减回，保留在拆解廊。"""
        now = datetime.now(timezone.utc).isoformat()
        self.store.execute(
            "UPDATE quarantine SET state = ?, version = MAX(version - 1, 1), detail = ?, "
            "updated_at = ? WHERE id = ?",
            (QUARANTINE_PENDING, detail, now, item_id),
        )

    def stamp_detail(self, item_id: int, detail: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self.store.execute(
            "UPDATE quarantine SET detail = ?, updated_at = ? WHERE id = ?",
            (detail, now, item_id),
        )


class ArchiveBookRepo:
    """切口 15 · 封存册写入（与在途落地册严格分表）。"""

    def __init__(self, store: SqliteStore) -> None:
        self.store = store

    def add(
        self,
        *,
        control_id: str,
        message_type: str,
        payload_text: str,
        archived_at: str,
        ledger_class: str = "sealed",
    ) -> int:
        cur = self.store.execute(
            "INSERT INTO archive_ledger(control_id, message_type, payload_text, byte_size, ledger_class, archived_at) "
            "VALUES (?,?,?,?,?,?)",
            (
                control_id,
                message_type,
                payload_text,
                len(payload_text.encode("utf-8")),
                ledger_class,
                archived_at,
            ),
        )
        return int(cur.lastrowid)


class SplitIntegrityRepo:
    """切口 15 · 分列齐套读数（同源快照）。

    三处读数（封存台账、在途落地册、分列标签）都从**同一条 SQL** 计算，任何一处
    若发现对侧册里混入了本册类目（例如封存陈单出现在 messages 的 live 册），
    即判该处「假绿」并令整张分列灯熄灭。三处必须同源一致，缺一处仍绿即失败。
    """

    def __init__(self, store: SqliteStore) -> None:
        self.store = store

    def snapshot(self) -> dict:
        with self.store.read_snapshot():
            sealed_rows = self.store.fetchall(
                "SELECT COUNT(*) AS c FROM archive_ledger WHERE ledger_class = 'sealed'"
            )
            live_rows = self.store.fetchall(
                "SELECT COUNT(*) AS c FROM messages WHERE status IN ('in_transit', 'landed')"
            )
            # 混册污染：封存册里混进了活单，或 live 在途册里混进了封存类目。
            sealed_leak = self.store.fetchone(
                "SELECT COUNT(*) AS c FROM archive_ledger WHERE ledger_class = 'live'"
            )
            live_leak = self.store.fetchone(
                "SELECT COUNT(*) AS c FROM messages WHERE ledger_class = 'sealed'"
            )
            pending_q = self.store.fetchone(
                "SELECT COUNT(*) AS c FROM quarantine WHERE state = 'pending'"
            )
        sealed_count = int(sealed_rows[0]["c"]) if sealed_rows else 0
        live_count = int(live_rows[0]["c"]) if live_rows else 0
        sealed_leak_n = int(sealed_leak["c"]) if sealed_leak else 0
        live_leak_n = int(live_leak["c"]) if live_leak else 0
        pending_n = int(pending_q["c"]) if pending_q else 0

        # 归属未明的混列帧会污染任一册的可能性，故只要拆解廊尚有 pending，
        # 封存台账与在途落地册都不能宣称为齐套；三处读数同源、同步熄灭。
        unresolved = pending_n > 0
        sealed_ok = sealed_leak_n == 0 and not unresolved
        live_ok = live_leak_n == 0 and not unresolved
        split_ok = sealed_ok and live_ok and not unresolved
        return {
            "sealed": {"green": sealed_ok, "count": sealed_count, "leak": sealed_leak_n},
            "live": {"green": live_ok, "count": live_count, "leak": live_leak_n},
            "split": {
                "green": split_ok,
                "pending_quarantine": pending_n,
            },
            "quarantine_pending": pending_n,
            "unresolved": unresolved,
        }


def dumps_issues(issues: list[str]) -> str:
    return json.dumps(issues, ensure_ascii=False)