"""SQLite persistence for players, Replay sessions, Live bets, and Financial Ledger."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from .config import (
    COST_PER_POINT,
    DB_FILE,
    DEFAULT_INITIAL_BALANCE,
    PAYOUT_PER_HIT,
)
from .stats_engine import EXPECTED_PNL_PER_POINT

VN_TZ = timezone(timedelta(hours=7))


def _now_iso() -> str:
    return datetime.now(VN_TZ).isoformat(timespec="seconds")


def hash_password(password: str, min_length: int = 6) -> str:
    """Hash a password securely using PBKDF2-HMAC-SHA256 with a random 16-byte salt."""
    clean = password.strip()
    if len(clean) < min_length:
        raise ValueError(f"Mật khẩu phải có ít nhất {min_length} ký tự.")
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", clean.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"pbkdf2_sha256${salt}${dk.hex()}"


def password_fingerprint(stored_hash: str | None) -> str:
    """Short stable fingerprint of password_hash used to invalidate sessions on password change."""
    if not stored_hash:
        return "none"
    return hashlib.sha256(stored_hash.encode("utf-8")).hexdigest()[:16]


def verify_password(password: str, stored_hash: str | None) -> bool:
    if not stored_hash or not password:
        return False
    try:
        scheme, salt, hex_digest = stored_hash.split("$", 2)
        if scheme != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.strip().encode("utf-8"), salt.encode("utf-8"), 120_000
        )
        return hmac.compare_digest(dk.hex(), hex_digest)
    except Exception:
        return False


def _sanitize_player(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    pw_hash = d.pop("password_hash", None)
    d["has_password"] = bool(pw_hash)
    d["is_admin"] = bool(d.get("is_admin", 0))
    d["is_active"] = bool(d.get("is_active", 1))
    return d


class GameDB:
    def __init__(self, db_path: Path = DB_FILE):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS players (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT UNIQUE NOT NULL,
                    initial_balance INTEGER NOT NULL,
                    live_balance INTEGER NOT NULL,
                    telegram_id INTEGER UNIQUE,
                    password_hash TEXT,
                    is_admin INTEGER NOT NULL DEFAULT 0,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS telegram_sessions (
                    telegram_id INTEGER PRIMARY KEY,
                    player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
                    logged_in_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bot_push_log (
                    push_type TEXT NOT NULL,
                    draw_date TEXT NOT NULL,
                    telegram_id INTEGER NOT NULL,
                    sent_at TEXT NOT NULL,
                    PRIMARY KEY (push_type, draw_date, telegram_id)
                );

                CREATE TABLE IF NOT EXISTS replay_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
                    start_index INTEGER NOT NULL,
                    current_index INTEGER NOT NULL,
                    end_index INTEGER NOT NULL,
                    initial_balance INTEGER NOT NULL,
                    balance INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
                    mode TEXT NOT NULL,
                    session_id INTEGER,
                    draw_date TEXT NOT NULL,
                    items_json TEXT NOT NULL,
                    total_points INTEGER NOT NULL,
                    total_stake INTEGER NOT NULL,
                    total_hits INTEGER,
                    total_payout INTEGER,
                    net_pnl INTEGER,
                    balance_before INTEGER NOT NULL,
                    balance_after INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    strategy_tag TEXT NOT NULL DEFAULT 'manual',
                    created_at TEXT NOT NULL,
                    settled_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_bets_player_mode ON bets(player_id, mode, session_id);
                CREATE INDEX IF NOT EXISTS idx_bets_status_date ON bets(status, draw_date);
                """
            )
            # Safe migration for existing databases
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(players)").fetchall()]
            if "telegram_id" not in cols:
                conn.execute("ALTER TABLE players ADD COLUMN telegram_id INTEGER;")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_players_tg_id ON players(telegram_id);")
            if "password_hash" not in cols:
                conn.execute("ALTER TABLE players ADD COLUMN password_hash TEXT;")
            if "is_admin" not in cols:
                conn.execute("ALTER TABLE players ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0;")
            if "is_active" not in cols:
                conn.execute("ALTER TABLE players ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1;")

    # ---------------- Players & Auth ----------------
    def ensure_default_player(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM players ORDER BY id ASC LIMIT 1").fetchone()
            if row:
                return _sanitize_player(row)
        return self.create_player("Người chơi 1", DEFAULT_INITIAL_BALANCE)

    def delete_player(self, player_id: int) -> dict[str, Any]:
        """Delete a player and all their sessions/bets; ensure at least 1 player remains."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
            if not row:
                raise ValueError("Không tìm thấy người chơi cần xóa.")
            deleted_name = row["name"]
            conn.execute("DELETE FROM players WHERE id = ?", (player_id,))
            remaining = conn.execute("SELECT * FROM players ORDER BY id ASC").fetchall()

        if not remaining:
            fallback = self.create_player("Người chơi 1", DEFAULT_INITIAL_BALANCE)
            players = [fallback]
            active_player = fallback
        else:
            players = [_sanitize_player(r) for r in remaining]
            active_player = players[0]

        return {
            "deleted_id": player_id,
            "deleted_name": deleted_name,
            "active_player": active_player,
            "players": players,
        }

    def create_player(
        self,
        name: str,
        initial_balance: int = DEFAULT_INITIAL_BALANCE,
        password: str | None = None,
        allow_existing: bool = True,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        clean = name.strip()[:32]
        if not clean:
            raise ValueError("Tên người chơi không được để trống.")
        bal = max(COST_PER_POINT * 10, int(initial_balance))
        pw_hash = hash_password(password) if (password and password.strip()) else None
        now = _now_iso()
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM players WHERE lower(name) = lower(?)", (clean,)).fetchone()
            if existing:
                if not allow_existing:
                    raise ValueError(f"Tên tài khoản \"{clean}\" đã tồn tại. Hãy chọn tên khác!")
                return _sanitize_player(existing)
            cur = conn.execute(
                """
                INSERT INTO players
                    (name, initial_balance, live_balance, password_hash, is_admin, is_active, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (clean, bal, bal, pw_hash, 1 if is_admin else 0, now),
            )
            row = conn.execute("SELECT * FROM players WHERE id = ?", (cur.lastrowid,)).fetchone()
            return _sanitize_player(row)

    def ensure_admin_account(
        self,
        username: str,
        password: str,
        initial_balance: int = DEFAULT_INITIAL_BALANCE,
    ) -> dict[str, Any]:
        """Ensure the configured admin account exists, is active, has admin role & current env password."""
        clean = (username or "").strip()[:32]
        if not clean:
            raise ValueError("ADMIN_USERNAME không được để trống.")
        if not password or len(password.strip()) < 6:
            raise ValueError("ADMIN_PASSWORD phải có ít nhất 6 ký tự.")

        now = _now_iso()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM players WHERE lower(name) = lower(?)", (clean,)).fetchone()
            if row:
                needs_pw_update = not verify_password(password, row["password_hash"])
                new_hash = hash_password(password) if needs_pw_update else row["password_hash"]
                conn.execute(
                    "UPDATE players SET is_admin = 1, is_active = 1, password_hash = ? WHERE id = ?",
                    (new_hash, row["id"]),
                )
                updated = conn.execute("SELECT * FROM players WHERE id = ?", (row["id"],)).fetchone()
                return _sanitize_player(updated)

            bal = max(COST_PER_POINT * 10, int(initial_balance))
            pw_hash = hash_password(password)
            cur = conn.execute(
                """
                INSERT INTO players
                    (name, initial_balance, live_balance, password_hash, is_admin, is_active, created_at)
                VALUES (?, ?, ?, ?, 1, 1, ?)
                """,
                (clean, bal, bal, pw_hash, now),
            )
            created = conn.execute("SELECT * FROM players WHERE id = ?", (cur.lastrowid,)).fetchone()
            return _sanitize_player(created)

    def list_players(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM players ORDER BY is_admin DESC, id ASC").fetchall()
            return [_sanitize_player(r) for r in rows]

    def get_player(self, player_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
            return _sanitize_player(row) if row else None

    def get_player_auth_record(self, player_id: int) -> tuple[dict[str, Any], str] | None:
        """Internal: return (sanitized_player, password_fingerprint) for session validation."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
            if not row:
                return None
            fp = password_fingerprint(row["password_hash"])
            return _sanitize_player(row), fp

    def set_player_password(
        self,
        player_id: int,
        new_password: str,
        current_password: str | None = None,
    ) -> dict[str, Any]:
        """Set initial password or change existing password for a player."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
            if not row:
                raise ValueError("Không tìm thấy tài khoản.")
            if row["password_hash"]:
                if not current_password or not verify_password(current_password, row["password_hash"]):
                    raise ValueError("Mật khẩu hiện tại không đúng.")
            new_hash = hash_password(new_password)
            conn.execute("UPDATE players SET password_hash = ? WHERE id = ?", (new_hash, player_id))
            updated = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
            return _sanitize_player(updated)

    def admin_reset_password(self, player_id: int, new_password: str) -> dict[str, Any]:
        """Admin-only: reset a user's password and log out their Telegram sessions."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
            if not row:
                raise ValueError("Không tìm thấy tài khoản.")
            new_hash = hash_password(new_password)
            conn.execute("UPDATE players SET password_hash = ? WHERE id = ?", (new_hash, player_id))
            conn.execute("DELETE FROM telegram_sessions WHERE player_id = ?", (player_id,))
            updated = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
            return _sanitize_player(updated)

    def set_player_active(self, player_id: int, is_active: bool) -> dict[str, Any]:
        """Admin-only: lock or unlock a user account (locking immediately kicks Telegram too)."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
            if not row:
                raise ValueError("Không tìm thấy tài khoản.")
            active_val = 1 if is_active else 0
            conn.execute("UPDATE players SET is_active = ? WHERE id = ?", (active_val, player_id))
            if not is_active:
                conn.execute("DELETE FROM telegram_sessions WHERE player_id = ?", (player_id,))
            updated = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
            return _sanitize_player(updated)

    def authenticate_player(self, username: str, password: str) -> dict[str, Any]:
        """Verify username + password and return sanitized player record."""
        clean = (username or "").strip()
        if not clean or not password:
            raise ValueError("Vui lòng nhập đầy đủ tên tài khoản và mật khẩu.")
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM players WHERE lower(name) = lower(?)", (clean,)).fetchone()
            if not row or not row["password_hash"] or not verify_password(password, row["password_hash"]):
                raise ValueError("Sai tên tài khoản hoặc mật khẩu.")
            if not bool(row["is_active"]):
                raise ValueError("Tài khoản này đã bị tạm khóa. Vui lòng liên hệ quản trị viên.")
            return _sanitize_player(row)

    # ---------------- Telegram Login Sessions ----------------
    def login_telegram_session(self, telegram_id: int, username: str, password: str) -> dict[str, Any]:
        player = self.authenticate_player(username, password)
        return self.bind_telegram_session(telegram_id, player["id"])

    def bind_telegram_session(self, telegram_id: int, player_id: int) -> dict[str, Any]:
        tg_id = int(telegram_id)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
            if not row:
                raise ValueError("Không tìm thấy tài khoản.")
            conn.execute(
                """
                INSERT INTO telegram_sessions (telegram_id, player_id, logged_in_at)
                VALUES (?, ?, ?)
                ON CONFLICT(telegram_id) DO UPDATE SET
                    player_id = excluded.player_id,
                    logged_in_at = excluded.logged_in_at
                """,
                (tg_id, player_id, _now_iso()),
            )
            return _sanitize_player(row)

    def logout_telegram_session(self, telegram_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM telegram_sessions WHERE telegram_id = ?", (int(telegram_id),))
            return cur.rowcount > 0

    def get_telegram_session_player(self, telegram_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT p.*
                FROM telegram_sessions ts
                JOIN players p ON p.id = ts.player_id
                WHERE ts.telegram_id = ? AND COALESCE(p.is_active, 1) = 1
                """,
                (int(telegram_id),),
            ).fetchone()
            return _sanitize_player(row) if row else None

    def list_telegram_sessions(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT ts.telegram_id, p.id AS player_id, p.name, p.live_balance
                FROM telegram_sessions ts
                JOIN players p ON p.id = ts.player_id
                WHERE COALESCE(p.is_active, 1) = 1
                ORDER BY ts.logged_in_at ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def has_bot_push_sent(self, push_type: str, draw_date: str, telegram_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM bot_push_log
                WHERE push_type = ? AND draw_date = ? AND telegram_id = ?
                """,
                (push_type, draw_date, int(telegram_id)),
            ).fetchone()
            return row is not None

    def record_bot_push_sent(self, push_type: str, draw_date: str, telegram_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO bot_push_log (push_type, draw_date, telegram_id, sent_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(push_type, draw_date, telegram_id) DO UPDATE SET
                    sent_at = excluded.sent_at
                """,
                (push_type, draw_date, int(telegram_id), _now_iso()),
            )

    def count_pending_live_bets_for_date(self, player_id: int, draw_date: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM bets
                WHERE player_id = ? AND mode = 'live' AND status = 'pending' AND draw_date = ?
                """,
                (int(player_id), draw_date),
            ).fetchone()
            return int(row["cnt"]) if row else 0

    def reset_live_wallet(self, player_id: int, initial_balance: int = DEFAULT_INITIAL_BALANCE) -> dict[str, Any]:
        bal = max(COST_PER_POINT * 10, int(initial_balance))
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM bets WHERE player_id = ? AND mode = 'live'",
                (player_id,),
            )
            conn.execute(
                "UPDATE players SET initial_balance = ?, live_balance = ? WHERE id = ?",
                (bal, bal, player_id),
            )
            row = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
            if not row:
                raise ValueError("Không tìm thấy người chơi.")
            return _sanitize_player(row)

    # ---------------- Replay Sessions ----------------
    def get_or_create_active_replay(
        self,
        player_id: int,
        total_draws: int,
        start_index: int | None = None,
        initial_balance: int | None = None,
    ) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM replay_sessions WHERE player_id = ? ORDER BY id DESC LIMIT 1",
                (player_id,),
            ).fetchone()
            if row:
                sess = dict(row)
                # Keep end_index up to date if new real days arrived
                if sess["end_index"] < total_draws - 1:
                    conn.execute(
                        "UPDATE replay_sessions SET end_index = ? WHERE id = ?",
                        (total_draws - 1, sess["id"]),
                    )
                    sess["end_index"] = total_draws - 1
                    if sess["status"] == "completed" and sess["current_index"] <= sess["end_index"]:
                        conn.execute(
                            "UPDATE replay_sessions SET status = 'active' WHERE id = ?",
                            (sess["id"],),
                        )
                        sess["status"] = "active"
                return sess

        return self.start_new_replay(
            player_id=player_id,
            total_draws=total_draws,
            start_index=start_index,
            initial_balance=initial_balance,
        )

    def start_new_replay(
        self,
        player_id: int,
        total_draws: int,
        start_index: int | None = None,
        initial_balance: int | None = None,
    ) -> dict[str, Any]:
        if total_draws < 35:
            raise ValueError("Cần ít nhất 35 ngày dữ liệu lịch sử để bắt đầu chế độ Replay.")
        player = self.get_player(player_id)
        if not player:
            raise ValueError("Không tìm thấy người chơi.")

        bal = max(COST_PER_POINT * 10, int(initial_balance or player["initial_balance"]))
        default_start = max(30, total_draws - 30)
        s_idx = default_start if start_index is None else int(start_index)
        s_idx = max(30, min(total_draws - 1, s_idx))

        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO replay_sessions
                    (player_id, start_index, current_index, end_index, initial_balance, balance, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'active', ?)
                """,
                (player_id, s_idx, s_idx, total_draws - 1, bal, bal, _now_iso()),
            )
            row = conn.execute("SELECT * FROM replay_sessions WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def get_replay_session(self, session_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM replay_sessions WHERE id = ?", (session_id,)).fetchone()
            return dict(row) if row else None

    # ---------------- Settlement Helpers ----------------
    @staticmethod
    def _normalize_bets(bets: list[dict[str, Any]]) -> list[dict[str, int]]:
        merged: dict[int, int] = {}
        for item in bets:
            num = int(item["number"])
            pts = int(item["points"])
            if not (0 <= num <= 99):
                raise ValueError(f"Số không hợp lệ: {num} (phải từ 00 đến 99).")
            if pts <= 0:
                raise ValueError("Số điểm cược phải lớn hơn 0.")
            merged[num] = merged.get(num, 0) + pts
        return [{"number": n, "points": p} for n, p in sorted(merged.items())]

    @staticmethod
    def _evaluate_items(
        clean_bets: list[dict[str, int]],
        draw_numbers: list[int],
    ) -> tuple[list[dict[str, Any]], int, int, int, int, int]:
        counts: dict[int, int] = {}
        for num in draw_numbers:
            k = int(num) % 100
            counts[k] = counts.get(k, 0) + 1

        evaluated: list[dict[str, Any]] = []
        total_points = 0
        total_stake = 0
        total_hits = 0
        total_payout = 0
        for b in clean_bets:
            n = b["number"]
            pts = b["points"]
            hits = counts.get(n, 0)
            stake = pts * COST_PER_POINT
            payout = hits * pts * PAYOUT_PER_HIT
            net = payout - stake
            evaluated.append({
                "number": n,
                "label": f"{n:02d}",
                "points": pts,
                "hits": hits,
                "stake": stake,
                "payout": payout,
                "net_pnl": net,
            })
            total_points += pts
            total_stake += stake
            total_hits += hits * pts  # weighted nháy? No, keep actual nháy count for clarity!
            total_payout += payout

        # total_hits = sum of actual nháy across chosen numbers
        raw_hits = sum(item["hits"] for item in evaluated)
        net_pnl = total_payout - total_stake
        return evaluated, total_points, total_stake, raw_hits, total_payout, net_pnl

    # ---------------- Replay Play Action ----------------
    def play_replay_day(
        self,
        session_id: int,
        bets: list[dict[str, Any]],
        draws: list[dict[str, Any]],
        strategy_tag: str = "manual",
        skip_day: bool = False,
    ) -> dict[str, Any]:
        sess = self.get_replay_session(session_id)
        if not sess:
            raise ValueError("Không tìm thấy phiên Replay.")
        if sess["status"] != "active":
            raise ValueError("Phiên Replay đã kết thúc. Hãy tạo phiên mới để chơi tiếp.")

        cur_idx = int(sess["current_index"])
        if cur_idx >= len(draws):
            raise ValueError("Đã chơi hết dữ liệu lịch sử.")

        actual_draw = draws[cur_idx]
        bal_before = int(sess["balance"])
        now = _now_iso()

        bet_record: dict[str, Any] | None = None
        if skip_day or not bets:
            bal_after = bal_before
            evaluated: list[dict[str, Any]] = []
            total_stake = 0
            total_payout = 0
            net_pnl = 0
            raw_hits = 0
        else:
            clean = self._normalize_bets(bets)
            evaluated, total_points, total_stake, raw_hits, total_payout, net_pnl = self._evaluate_items(
                clean, actual_draw["numbers"]
            )
            if total_stake > bal_before:
                raise ValueError(
                    f"Số dư không đủ! Cần {total_stake // 1000:,}k nhưng chỉ còn {bal_before // 1000:,}k."
                )
            bal_after = bal_before + net_pnl
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO bets (
                        player_id, mode, session_id, draw_date, items_json,
                        total_points, total_stake, total_hits, total_payout, net_pnl,
                        balance_before, balance_after, status, strategy_tag, created_at, settled_at
                    ) VALUES (?, 'replay', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'settled', ?, ?, ?)
                    """,
                    (
                        sess["player_id"], session_id, actual_draw["date"],
                        json.dumps(evaluated, ensure_ascii=False),
                        total_points, total_stake, raw_hits, total_payout, net_pnl,
                        bal_before, bal_after, strategy_tag, now, now,
                    ),
                )
                bet_record = dict(conn.execute("SELECT * FROM bets WHERE id = ?", (cur.lastrowid,)).fetchone())
                bet_record["items"] = evaluated

        next_idx = cur_idx + 1
        new_status = "active"
        if bal_after < COST_PER_POINT:
            new_status = "busted"
        elif next_idx >= len(draws):
            new_status = "completed"

        with self._connect() as conn:
            conn.execute(
                "UPDATE replay_sessions SET current_index = ?, balance = ?, status = ? WHERE id = ?",
                (next_idx, bal_after, new_status, session_id),
            )
            updated_sess = dict(
                conn.execute("SELECT * FROM replay_sessions WHERE id = ?", (session_id,)).fetchone()
            )

        return {
            "session": updated_sess,
            "revealed_draw": actual_draw,
            "skipped": skip_day or not bets,
            "bet": bet_record,
            "summary": {
                "draw_date": actual_draw["date"],
                "total_stake": total_stake,
                "total_hits": raw_hits,
                "total_payout": total_payout,
                "net_pnl": net_pnl,
                "balance_before": bal_before,
                "balance_after": bal_after,
                "items": evaluated,
            },
        }

    # ---------------- Live Daily Mode ----------------
    def place_live_bet(
        self,
        player_id: int,
        draw_date: str,
        bets: list[dict[str, Any]],
        draws_by_date: dict[str, dict[str, Any]],
        strategy_tag: str = "manual",
    ) -> dict[str, Any]:
        if draw_date in draws_by_date:
            raise ValueError(f"Ngày {draw_date} đã có kết quả mở thưởng. Hãy đặt cược cho ngày tiếp theo!")

        player = self.get_player(player_id)
        if not player:
            raise ValueError("Không tìm thấy người chơi.")

        clean = self._normalize_bets(bets)
        if not clean:
            raise ValueError("Vui lòng chọn ít nhất 1 số để đặt cược.")

        items = [
            {
                "number": b["number"],
                "label": f"{b['number']:02d}",
                "points": b["points"],
                "hits": None,
                "stake": b["points"] * COST_PER_POINT,
                "payout": None,
                "net_pnl": None,
            }
            for b in clean
        ]
        total_points = sum(b["points"] for b in clean)
        total_stake = total_points * COST_PER_POINT
        bal_before = int(player["live_balance"])
        if total_stake > bal_before:
            raise ValueError(
                f"Số dư không đủ! Cần {total_stake // 1000:,}k nhưng chỉ còn {bal_before // 1000:,}k."
            )

        bal_after = bal_before - total_stake
        now = _now_iso()
        with self._connect() as conn:
            conn.execute("UPDATE players SET live_balance = ? WHERE id = ?", (bal_after, player_id))
            cur = conn.execute(
                """
                INSERT INTO bets (
                    player_id, mode, session_id, draw_date, items_json,
                    total_points, total_stake, total_hits, total_payout, net_pnl,
                    balance_before, balance_after, status, strategy_tag, created_at, settled_at
                ) VALUES (?, 'live', NULL, ?, ?, ?, ?, NULL, NULL, NULL, ?, ?, 'pending', ?, ?, NULL)
                """,
                (
                    player_id, draw_date, json.dumps(items, ensure_ascii=False),
                    total_points, total_stake, bal_before, bal_after, strategy_tag, now,
                ),
            )
            row = dict(conn.execute("SELECT * FROM bets WHERE id = ?", (cur.lastrowid,)).fetchone())
            row["items"] = items
        return row

    def cancel_live_bet(self, bet_id: int, player_id: int) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM bets WHERE id = ? AND player_id = ? AND mode = 'live' AND status = 'pending'",
                (bet_id, player_id),
            ).fetchone()
            if not row:
                raise ValueError("Không tìm thấy vé cược đang chờ để hủy.")
            stake = int(row["total_stake"])
            conn.execute(
                "UPDATE players SET live_balance = live_balance + ? WHERE id = ?",
                (stake, player_id),
            )
            conn.execute(
                "UPDATE bets SET status = 'cancelled', settled_at = ? WHERE id = ?",
                (_now_iso(), bet_id),
            )
            player = dict(conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone())
        return {"cancelled_bet_id": bet_id, "refunded": stake, "live_balance": player["live_balance"]}

    def auto_settle_live_bets_detailed(
        self,
        draws_by_date: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Automatically settle all pending live bets once official results arrive, returning details."""
        settled_events: list[dict[str, Any]] = []
        now = _now_iso()
        with self._connect() as conn:
            pending_rows = conn.execute(
                "SELECT * FROM bets WHERE mode = 'live' AND status = 'pending' ORDER BY id ASC"
            ).fetchall()
            for row in pending_rows:
                draw = draws_by_date.get(row["draw_date"])
                if not draw:
                    continue
                raw_items = json.loads(row["items_json"])
                clean = [{"number": int(x["number"]), "points": int(x["points"])} for x in raw_items]
                evaluated, _, _, raw_hits, total_payout, net_pnl = self._evaluate_items(
                    clean, draw["numbers"]
                )
                player = conn.execute(
                    "SELECT id, name, live_balance FROM players WHERE id = ?",
                    (row["player_id"],),
                ).fetchone()
                if not player:
                    continue
                tg_rows = conn.execute(
                    "SELECT telegram_id FROM telegram_sessions WHERE player_id = ?",
                    (row["player_id"],),
                ).fetchall()
                tg_ids = [int(tr["telegram_id"]) for tr in tg_rows]
                new_bal = int(player["live_balance"]) + total_payout
                conn.execute(
                    "UPDATE players SET live_balance = ? WHERE id = ?",
                    (new_bal, row["player_id"]),
                )
                conn.execute(
                    """
                    UPDATE bets
                    SET items_json = ?, total_hits = ?, total_payout = ?, net_pnl = ?,
                        balance_after = ?, status = 'settled', settled_at = ?
                    WHERE id = ?
                    """,
                    (
                        json.dumps(evaluated, ensure_ascii=False),
                        raw_hits, total_payout, net_pnl, new_bal, now, row["id"],
                    ),
                )
                settled_events.append({
                    "bet_id": row["id"],
                    "player_id": player["id"],
                    "player_name": player["name"],
                    "telegram_ids": tg_ids,
                    "telegram_id": tg_ids[0] if tg_ids else None,
                    "draw_date": row["draw_date"],
                    "total_stake": int(row["total_stake"]),
                    "total_payout": total_payout,
                    "net_pnl": net_pnl,
                    "total_hits": raw_hits,
                    "balance_after": new_bal,
                    "items": evaluated,
                })
        return settled_events

    def auto_settle_live_bets(self, draws_by_date: dict[str, dict[str, Any]]) -> int:
        """Automatically settle all pending live bets once official results arrive."""
        return len(self.auto_settle_live_bets_detailed(draws_by_date))

    # ---------------- Financial Ledger & Analytics ----------------
    def get_financial_summary(
        self,
        player_id: int,
        mode: str = "replay",
        session_id: int | None = None,
    ) -> dict[str, Any]:
        player = self.get_player(player_id)
        if not player:
            raise ValueError("Không tìm thấy người chơi.")

        with self._connect() as conn:
            if mode == "replay":
                if session_id is None:
                    sess_row = conn.execute(
                        "SELECT * FROM replay_sessions WHERE player_id = ? ORDER BY id DESC LIMIT 1",
                        (player_id,),
                    ).fetchone()
                else:
                    sess_row = conn.execute(
                        "SELECT * FROM replay_sessions WHERE id = ? AND player_id = ?",
                        (session_id, player_id),
                    ).fetchone()
                if not sess_row:
                    initial_balance = int(player["initial_balance"])
                    current_balance = initial_balance
                    rows = []
                else:
                    initial_balance = int(sess_row["initial_balance"])
                    current_balance = int(sess_row["balance"])
                    rows = conn.execute(
                        """
                        SELECT * FROM bets
                        WHERE player_id = ? AND mode = 'replay' AND session_id = ? AND status = 'settled'
                        ORDER BY id ASC
                        """,
                        (player_id, sess_row["id"]),
                    ).fetchall()
                pending_rows = []
            else:
                initial_balance = int(player["initial_balance"])
                current_balance = int(player["live_balance"])
                rows = conn.execute(
                    """
                    SELECT * FROM bets
                    WHERE player_id = ? AND mode = 'live' AND status = 'settled'
                    ORDER BY id ASC
                    """,
                    (player_id,),
                ).fetchall()
                pending_rows = conn.execute(
                    """
                    SELECT * FROM bets
                    WHERE player_id = ? AND mode = 'live' AND status = 'pending'
                    ORDER BY id DESC
                    """,
                    (player_id,),
                ).fetchall()

        total_staked = 0
        total_returned = 0
        total_points = 0
        total_hits = 0
        total_numbers_bet = 0
        winning_days = 0
        cur_win = 0
        cur_loss = 0
        max_win_streak = 0
        max_loss_streak = 0

        running_bal = initial_balance
        peak_bal = initial_balance
        max_dd_vnd = 0
        max_dd_pct = 0.0
        cum_ev_pnl = 0.0

        equity_curve = [
            {
                "step": 0,
                "date": "Khởi điểm",
                "balance": initial_balance,
                "ev_balance": initial_balance,
                "daily_pnl": 0,
            }
        ]
        history = []

        for idx, r in enumerate(rows, start=1):
            d = dict(r)
            items = json.loads(d["items_json"])
            d["items"] = items
            stake = int(d["total_stake"])
            payout = int(d["total_payout"] or 0)
            pnl = int(d["net_pnl"] or 0)
            pts = int(d["total_points"])

            total_staked += stake
            total_returned += payout
            total_points += pts
            total_hits += int(d["total_hits"] or 0)
            total_numbers_bet += len(items)

            if pnl > 0:
                winning_days += 1
                cur_win += 1
                cur_loss = 0
                max_win_streak = max(max_win_streak, cur_win)
            elif pnl < 0:
                cur_loss += 1
                cur_win = 0
                max_loss_streak = max(max_loss_streak, cur_loss)

            running_bal += pnl
            cum_ev_pnl += pts * EXPECTED_PNL_PER_POINT

            if running_bal > peak_bal:
                peak_bal = running_bal
            dd_vnd = peak_bal - running_bal
            dd_pct = (dd_vnd / peak_bal * 100.0) if peak_bal > 0 else 0.0
            if dd_vnd > max_dd_vnd:
                max_dd_vnd = dd_vnd
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct

            equity_curve.append({
                "step": idx,
                "date": d["draw_date"],
                "balance": running_bal,
                "ev_balance": round(initial_balance + cum_ev_pnl, 0),
                "daily_pnl": pnl,
            })
            history.append(d)

        pending_bets = []
        pending_stake = 0
        for pr in pending_rows:
            pd = dict(pr)
            pd["items"] = json.loads(pd["items_json"])
            pending_stake += int(pd["total_stake"])
            pending_bets.append(pd)

        settled_net_pnl = total_returned - total_staked
        roi_pct = (settled_net_pnl / total_staked * 100.0) if total_staked > 0 else 0.0
        expected_net_pnl = round(cum_ev_pnl, 0)
        luck_alpha = round(settled_net_pnl - expected_net_pnl, 0)
        days_bet = len(rows)

        return {
            "mode": mode,
            "initial_balance": initial_balance,
            "current_balance": current_balance,
            "pending_stake": pending_stake,
            "net_worth": current_balance + pending_stake,
            "net_pnl": settled_net_pnl,
            "roi_pct": round(roi_pct, 2),
            "total_staked": total_staked,
            "total_returned": total_returned,
            "total_points": total_points,
            "expected_net_pnl": expected_net_pnl,
            "luck_alpha": luck_alpha,
            "days_bet": days_bet,
            "winning_days": winning_days,
            "win_day_rate_pct": round(winning_days / days_bet * 100.0, 2) if days_bet else 0.0,
            "total_numbers_bet": total_numbers_bet,
            "total_hits": total_hits,
            "avg_hits_per_number": round(total_hits / total_numbers_bet, 3) if total_numbers_bet else 0.0,
            "max_drawdown_vnd": max_dd_vnd,
            "max_drawdown_pct": round(max_dd_pct, 2),
            "max_win_streak": max_win_streak,
            "max_loss_streak": max_loss_streak,
            "equity_curve": equity_curve,
            "pending_bets": pending_bets,
            "history": list(reversed(history[-100:])),
        }

    def get_leaderboard(self, mode: str = "replay") -> list[dict[str, Any]]:
        """Return multi-player leaderboard sorted by Net P&L & ROI%."""
        players = self.list_players()
        board = []
        for p in players:
            fin = self.get_financial_summary(p["id"], mode=mode)
            board.append({
                "player_id": p["id"],
                "name": p["name"],
                "initial_balance": fin["initial_balance"],
                "current_balance": fin["current_balance"],
                "net_pnl": fin["net_pnl"],
                "roi_pct": fin["roi_pct"],
                "days_bet": fin["days_bet"],
                "win_day_rate_pct": fin["win_day_rate_pct"],
                "luck_alpha": fin["luck_alpha"],
            })
        board.sort(key=lambda x: (-x["net_pnl"], -x["roi_pct"], x["player_id"]))
        return board
