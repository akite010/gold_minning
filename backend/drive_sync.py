"""Google Drive v3 persistence & CSV financial export (zero heavy client deps).

Uses `google-auth` + `requests` directly against Google Drive REST API v3:
- Restores `game.db` and `xsmb_500.json` on Cloud container startup (survives ephemeral disks!).
- Safely snapshots SQLite via `conn.backup()` before uploading so DB is never corrupted.
- Exports a human-readable `tai_chinh_xstk.csv` ledger to the same Drive folder.

Configuration via environment variables:
- GDRIVE_FOLDER_ID: Target Google Drive folder ID (shared with the service account email)
- GDRIVE_SERVICE_ACCOUNT_JSON: Raw JSON string OR base64-encoded JSON of service account key
- GDRIVE_SERVICE_ACCOUNT_FILE: Optional local path to service account JSON file
"""

from __future__ import annotations

import base64
import csv
import io
import json
import os
import sqlite3
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import DATA_DIR, DB_FILE, HISTORY_FILE

VN_TZ = timezone(timedelta(hours=7))
DRIVE_SCOPE = ["https://www.googleapis.com/auth/drive"]
DRIVE_API_FILES = "https://www.googleapis.com/drive/v3/files"
DRIVE_UPLOAD_FILES = "https://www.googleapis.com/upload/drive/v3/files"


def _load_service_account_info() -> dict[str, Any] | None:
    raw = os.environ.get("GDRIVE_SERVICE_ACCOUNT_JSON", "").strip()
    if raw:
        if raw.startswith("{"):
            return json.loads(raw)
        decoded = base64.b64decode(raw).decode("utf-8")
        return json.loads(decoded)

    key_file = os.environ.get("GDRIVE_SERVICE_ACCOUNT_FILE", "").strip()
    if key_file and Path(key_file).exists():
        return json.loads(Path(key_file).read_text(encoding="utf-8"))

    default_local = DATA_DIR / "gdrive_service_account.json"
    if default_local.exists():
        return json.loads(default_local.read_text(encoding="utf-8"))
    return None


class DriveSyncManager:
    """Thread-safe Google Drive backup & restore manager."""

    def __init__(
        self,
        folder_id: str | None = None,
        db_path: Path = DB_FILE,
        history_path: Path = HISTORY_FILE,
    ):
        raw_fid = os.environ.get("GDRIVE_FOLDER_ID", "") if folder_id is None else folder_id
        self.folder_id = raw_fid.strip()
        self.db_path = Path(db_path)
        self.history_path = Path(history_path)
        self._lock = threading.Lock()
        self._session: Any = None
        self.last_backup_at: str | None = None
        self.last_restore_at: str | None = None
        self.last_error: str | None = None
        self._file_id_cache: dict[str, str] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.folder_id and _load_service_account_info() is not None)

    def _get_session(self):
        if self._session is not None:
            return self._session
        info = _load_service_account_info()
        if not info or not self.folder_id:
            return None
        from google.oauth2 import service_account
        from google.auth.transport.requests import AuthorizedSession

        creds = service_account.Credentials.from_service_account_info(info, scopes=DRIVE_SCOPE)
        self._session = AuthorizedSession(creds)
        return self._session

    def _find_file_id(self, name: str) -> str | None:
        if name in self._file_id_cache:
            return self._file_id_cache[name]
        sess = self._get_session()
        if sess is None:
            return None
        safe_name = name.replace("'", "\\'")
        q = f"name = '{safe_name}' and '{self.folder_id}' in parents and trashed = false"
        resp = sess.get(
            DRIVE_API_FILES,
            params={
                "q": q,
                "fields": "files(id, name, modifiedTime)",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            },
            timeout=15,
        )
        resp.raise_for_status()
        files = resp.json().get("files", [])
        if files:
            fid = files[0]["id"]
            self._file_id_cache[name] = fid
            return fid
        return None

    def _upload_bytes(self, name: str, data: bytes, mime_type: str) -> str | None:
        sess = self._get_session()
        if sess is None:
            return None

        existing_id = self._find_file_id(name)
        boundary = "xstk_drive_boundary_928374"
        meta: dict[str, Any] = {"name": name}
        if not existing_id:
            meta["parents"] = [self.folder_id]

        body = (
            f"--{boundary}\r\n"
            f"Content-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(meta)}\r\n"
            f"--{boundary}\r\n"
            f"Content-Type: {mime_type}\r\n\r\n"
        ).encode("utf-8") + data + f"\r\n--{boundary}--\r\n".encode("utf-8")

        headers = {"Content-Type": f"multipart/related; boundary={boundary}"}
        params = {"uploadType": "multipart", "supportsAllDrives": "true"}

        if existing_id:
            # Updating an existing file owned by the user uses the user's Drive quota
            resp = sess.patch(
                f"{DRIVE_UPLOAD_FILES}/{existing_id}",
                params={"uploadType": "media", "supportsAllDrives": "true"},
                headers={"Content-Type": mime_type},
                data=data,
                timeout=30,
            )
        else:
            resp = sess.post(
                DRIVE_UPLOAD_FILES,
                params=params,
                headers=headers,
                data=body,
                timeout=30,
            )
        resp.raise_for_status()
        fid = resp.json().get("id")
        if fid:
            self._file_id_cache[name] = fid
        return fid

    def _download_bytes(self, name: str) -> bytes | None:
        sess = self._get_session()
        if sess is None:
            return None
        fid = self._find_file_id(name)
        if not fid:
            return None
        resp = sess.get(
            f"{DRIVE_API_FILES}/{fid}",
            params={"alt": "media", "supportsAllDrives": "true"},
            timeout=30,
        )
        resp.raise_for_status()
        return resp.content

    def _snapshot_sqlite_bytes(self) -> bytes | None:
        """Create a consistent SQLite binary snapshot using sqlite3.Connection.backup()."""
        if not self.db_path.exists():
            return None
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
            tmp_path = Path(tf.name)
        try:
            src_conn = sqlite3.connect(self.db_path, timeout=15)
            dst_conn = sqlite3.connect(tmp_path)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()
            return tmp_path.read_bytes()
        finally:
            tmp_path.unlink(missing_ok=True)

    def export_financial_csv_bytes(self) -> bytes:
        """Export settled & pending bet ledger into UTF-8 BOM CSV for Google Sheets/Excel."""
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "ID", "Nguoi_Choi", "Che_Do", "Ngay_Quay", "Trang_Thai",
            "Chien_Thuat", "Tong_Diem", "Tien_Cuoc_k", "Tien_An_k",
            "Lai_Lo_k", "So_Du_Sau_k", "Chi_Tiet_So", "Thoi_Gian",
        ])
        if self.db_path.exists():
            conn = sqlite3.connect(self.db_path, timeout=15)
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    """
                    SELECT b.*, p.name AS player_name
                    FROM bets b
                    JOIN players p ON p.id = b.player_id
                    WHERE b.status != 'cancelled'
                    ORDER BY b.id DESC
                    """
                ).fetchall()
                for r in rows:
                    items = json.loads(r["items_json"])
                    detail = " | ".join(
                        f"{it.get('label', it.get('number'))}:{it['points']}d"
                        + (f"(x{it['hits']})" if it.get("hits") is not None else "")
                        for it in items
                    )
                    writer.writerow([
                        r["id"],
                        r["player_name"],
                        r["mode"],
                        r["draw_date"],
                        r["status"],
                        r["strategy_tag"],
                        r["total_points"],
                        round((r["total_stake"] or 0) / 1000),
                        "" if r["total_payout"] is None else round(r["total_payout"] / 1000),
                        "" if r["net_pnl"] is None else round(r["net_pnl"] / 1000),
                        round((r["balance_after"] or 0) / 1000),
                        detail,
                        r["settled_at"] or r["created_at"],
                    ])
            finally:
                conn.close()
        return ("\ufeff" + buf.getvalue()).encode("utf-8")

    def restore_from_drive(self, force: bool = False) -> dict[str, Any]:
        """Download persisted game.db and xsmb_500.json from Drive (used on Cloud boot)."""
        if not self.enabled:
            return {"enabled": False, "restored": []}
        restored: list[str] = []
        with self._lock:
            try:
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
                if force or not self.db_path.exists() or self.db_path.stat().st_size == 0:
                    db_bytes = self._download_bytes("game.db")
                    if db_bytes and db_bytes.startswith(b"SQLite format 3"):
                        tmp = self.db_path.with_suffix(".db.restore")
                        tmp.write_bytes(db_bytes)
                        tmp.replace(self.db_path)
                        restored.append("game.db")

                if force or not self.history_path.exists():
                    hist_bytes = self._download_bytes("xsmb_500.json")
                    if hist_bytes:
                        json.loads(hist_bytes.decode("utf-8"))  # validate JSON
                        tmp_h = self.history_path.with_suffix(".json.restore")
                        tmp_h.write_bytes(hist_bytes)
                        tmp_h.replace(self.history_path)
                        restored.append("xsmb_500.json")

                self.last_restore_at = datetime.now(VN_TZ).isoformat(timespec="seconds")
                self.last_error = None
            except Exception as exc:
                self.last_error = f"restore: {exc}"
        return {"enabled": True, "restored": restored, "error": self.last_error}

    def backup_to_drive(self) -> dict[str, Any]:
        """Synchronously upload SQLite snapshot, xsmb_500.json, and CSV ledger to Drive."""
        if not self.enabled:
            return {"enabled": False, "uploaded": []}
        uploaded: list[str] = []
        with self._lock:
            try:
                db_bytes = self._snapshot_sqlite_bytes()
                if db_bytes:
                    self._upload_bytes("game.db", db_bytes, "application/x-sqlite3")
                    uploaded.append("game.db")

                if self.history_path.exists():
                    self._upload_bytes(
                        "xsmb_500.json",
                        self.history_path.read_bytes(),
                        "application/json",
                    )
                    uploaded.append("xsmb_500.json")

                csv_bytes = self.export_financial_csv_bytes()
                self._upload_bytes("tai_chinh_xstk.csv", csv_bytes, "text/csv")
                uploaded.append("tai_chinh_xstk.csv")

                self.last_backup_at = datetime.now(VN_TZ).isoformat(timespec="seconds")
                self.last_error = None
            except Exception as exc:
                self.last_error = f"backup: {exc}"
        return {
            "enabled": True,
            "uploaded": uploaded,
            "last_backup_at": self.last_backup_at,
            "error": self.last_error,
        }

    def backup_async(self) -> None:
        """Fire-and-forget background Drive backup (never slows down API or Bot replies)."""
        if not self.enabled:
            return
        threading.Thread(target=self.backup_to_drive, daemon=True).start()

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "folder_id": self.folder_id if self.enabled else None,
            "last_backup_at": self.last_backup_at,
            "last_restore_at": self.last_restore_at,
            "last_error": self.last_error,
        }
