"""SQLite persistence for players, Replay sessions, Live bets, and Financial Ledger."""

from __future__ import annotations

import json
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
                    created_at TEXT NOT NULL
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
            # Safe migration for existing databases created before telegram_id existed
            cols = [r["name"] for r in conn.execute("PRAGMA table_info(players)").fetchall()]
            if "telegram_id" not in cols:
                conn.execute("ALTER TABLE players ADD COLUMN telegram_id INTEGER;")
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_players_tg_id ON players(telegram_id);")

    # ---------------- Players ----------------
    def ensure_default_player(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM players ORDER BY id ASC LIMIT 1").fetchone()
            if row:
                return dict(row)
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
            players = [dict(r) for r in remaining]
            active_player = players[0]

        return {
            "deleted_id": player_id,
            "deleted_name": deleted_name,
            "active_player": active_player,
            "players": players,
        }

    def create_player(self, name: str, initial_balance: int = DEFAULT_INITIAL_BALANCE) -> dict[str, Any]:
        clean = name.strip()[:32]
        if not clean:
            raise ValueError("Tên người chơi không được để trống.")
        bal = max(COST_PER_POINT * 10, int(initial_balance))
        now = _now_iso()
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM players WHERE lower(name) = lower(?)", (clean,)).fetchone()
            if existing:
                return dict(existing)
            cur = conn.execute(
                "INSERT INTO players (name, initial_balance, live_balance, created_at) VALUES (?, ?, ?, ?)",
                (clean, bal, bal, now),
            )
            row = conn.execute("SELECT * FROM players WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def list_players(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM players ORDER BY id ASC").fetchall()
            return [dict(r) for r in rows]

    def get_player(self, player_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
            return dict(row) if row else None

    def get_or_create_telegram_player(
        self,
        telegram_id: int,
        display_name: str,
        initial_balance: int = DEFAULT_INITIAL_BALANCE,
    ) -> dict[str, Any]:
        """Find or create a player account bound to a Telegram user ID."""
        tg_id = int(telegram_id)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM players WHERE telegram_id = ?", (tg_id,)).fetchone()
            if row:
                return dict(row)

            # Avoid name collision with existing web players
            base = (display_name or f"TG {tg_id}").strip()[:28] or f"TG {tg_id}"
            candidate = base
            suffix = 2
            while conn.execute("SELECT 1 FROM players WHERE lower(name) = lower(?)", (candidate,)).fetchone():
                candidate = f"{base[:24]} #{suffix}"
                suffix += 1

            bal = max(COST_PER_POINT * 10, int(initial_balance))
            cur = conn.execute(
                """
                INSERT INTO players (name, initial_balance, live_balance, telegram_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (candidate, bal, bal, tg_id, _now_iso()),
            )
            created = conn.execute("SELECT * FROM players WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(created)

    def list_telegram_players(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM players WHERE telegram_id IS NOT NULL ORDER BY id ASC"
            ).fetchall()
            return [dict(r) for r in rows]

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
            return dict(row)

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
                    "SELECT id, name, live_balance, telegram_id FROM players WHERE id = ?",
                    (row["player_id"],),
                ).fetchone()
                if not player:
                    continue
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
                    "telegram_id": player["telegram_id"],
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
