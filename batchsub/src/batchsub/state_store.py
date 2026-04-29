"""状态持久化模块（SQLite）。"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
import uuid
from pathlib import Path
from typing import Optional


def build_fingerprint(video_path: Path, size: int, mtime_ns: int) -> str:
    """基于路径+大小+修改时间生成文件指纹。"""

    try:
        normalized = str(Path(video_path).expanduser().resolve())
    except OSError:
        normalized = str(video_path)

    raw = f"{normalized}|{size}|{mtime_ns}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class StateStore:
    """SQLite 状态仓库（线程安全）。"""

    def __init__(self, db_path: Path):
        """初始化状态库路径并准备 schema。"""

        self._db_path = Path(db_path).expanduser()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._init_schema()

    @property
    def db_path(self) -> Path:
        """返回状态库文件路径。"""

        return self._db_path

    def _get_conn(self) -> sqlite3.Connection:
        """为当前线程延迟创建 SQLite 连接。"""

        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self._db_path), timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            self._local.conn = conn
        return conn

    def _init_schema(self) -> None:
        """创建运行记录与文件记录表。"""

        conn = self._get_conn()
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                started_at TEXT NOT NULL DEFAULT (datetime('now')),
                ended_at TEXT,
                config_hash TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'running'
            );
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                video_path TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempt INTEGER NOT NULL DEFAULT 1,
                output_path TEXT,
                error_message TEXT,
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (run_id) REFERENCES runs(run_id)
            );
            CREATE INDEX IF NOT EXISTS idx_files_video_fp
                ON files(video_path, fingerprint);
            CREATE INDEX IF NOT EXISTS idx_files_run_status
                ON files(run_id, status);
            """
        )
        conn.commit()

    def start_run(self, config_hash: str) -> str:
        """创建一条新的批处理运行记录并返回 `run_id`。"""

        run_id = uuid.uuid4().hex
        conn = self._get_conn()
        conn.execute(
            "INSERT INTO runs (run_id, config_hash, status) VALUES (?, ?, 'running')",
            (run_id, config_hash),
        )
        conn.commit()
        return run_id

    def finish_run(self, run_id: str, status: str) -> None:
        """标记一轮批处理已结束并写入最终状态。"""

        conn = self._get_conn()
        conn.execute(
            "UPDATE runs SET ended_at=datetime('now'), status=? WHERE run_id=?",
            (status, run_id),
        )
        conn.commit()

    def upsert_file(
        self,
        *,
        run_id: str,
        video_path: str,
        fingerprint: str,
        status: str,
        attempt: int = 1,
        output_path: str | None = None,
        error_message: str | None = None,
    ) -> None:
        """追加一条文件状态记录。

        当前实现采用追加式写入而不是原地更新，便于保留每次重试的状态轨迹。
        """

        conn = self._get_conn()
        conn.execute(
            """
            INSERT INTO files (
                run_id, video_path, fingerprint, status, attempt, output_path, error_message, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'))
            """,
            (
                run_id,
                video_path,
                fingerprint,
                status,
                attempt,
                output_path,
                error_message,
            ),
        )
        conn.commit()

    def get_latest_file(self, video_path: str, fingerprint: str) -> Optional[dict]:
        """查询指定文件指纹的最新状态记录。"""

        conn = self._get_conn()
        row = conn.execute(
            """
            SELECT * FROM files
            WHERE video_path = ? AND fingerprint = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (video_path, fingerprint),
        ).fetchone()
        return dict(row) if row else None

    def get_run_files(self, run_id: str, status: str | None = None) -> list[dict]:
        """返回某次运行下的全部文件记录，可按状态过滤。"""

        conn = self._get_conn()
        if status is None:
            rows = conn.execute("SELECT * FROM files WHERE run_id = ? ORDER BY id ASC", (run_id,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM files WHERE run_id = ? AND status = ? ORDER BY id ASC",
                (run_id, status),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_latest_files(self) -> list[dict]:
        """返回每个 (video_path, fingerprint) 的最新状态记录。"""

        conn = self._get_conn()
        rows = conn.execute(
            """
            WITH latest AS (
                SELECT video_path, fingerprint, MAX(id) AS max_id
                FROM files
                GROUP BY video_path, fingerprint
            )
            SELECT f.*
            FROM files f
            JOIN latest l ON l.max_id = f.id
            ORDER BY f.updated_at DESC, f.id DESC
            """
        ).fetchall()
        return [dict(row) for row in rows]

    def clear_latest_succeeded(self) -> int:
        """
        清理“最新状态为 succeeded”的记录，保留未成功记录用于续传。

        Returns:
            实际删除的记录条数。
        """

        conn = self._get_conn()
        rows = conn.execute(
            """
            WITH latest AS (
                SELECT video_path, fingerprint, MAX(id) AS max_id
                FROM files
                GROUP BY video_path, fingerprint
            )
            SELECT f.id
            FROM files f
            JOIN latest l ON l.max_id = f.id
            WHERE f.status = 'succeeded'
            """
        ).fetchall()

        target_ids = [int(row["id"]) for row in rows]
        if not target_ids:
            return 0

        placeholders = ",".join("?" for _ in target_ids)
        conn.execute(f"DELETE FROM files WHERE id IN ({placeholders})", target_ids)
        conn.commit()
        return len(target_ids)

    def clear_all_files(self) -> int:
        """清空全部文件状态记录，返回删除条数。"""

        conn = self._get_conn()
        row = conn.execute("SELECT COUNT(*) AS c FROM files").fetchone()
        total = int(row["c"]) if row else 0
        if total <= 0:
            return 0
        conn.execute("DELETE FROM files")
        conn.commit()
        return total

    def close(self) -> None:
        """关闭当前线程持有的 SQLite 连接。"""

        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None
