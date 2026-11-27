"""Starlette Web Backend, Telegram Bot Host, Google Drive Sync & Daily 18:35 Scheduler."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import os
import threading
import time
from typing import Any

from dotenv import load_dotenv
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .config import (
    COST_PER_POINT,
    compute_code_version,
    DEFAULT_INITIAL_BALANCE,
    HISTORY_WINDOW_DAYS,
    PAYOUT_PER_HIT,
    PRIZE_LABELS,
    ROOT_DIR,
    STATIC_DIR,
)
from .data_sync import load_local_history, sync_history
from .drive_sync import DriveSyncManager
from .game_db import GameDB
from .stats_engine import (
    HOUSE_EDGE_PCT,
    P_HIT_DAY,
    analyze_numbers,
    build_daily_budget_plan,
    build_strategy_advisor,
    compute_bet_slip_analytics,
    recommend_numbers,
    run_monte_carlo_strategies,
    run_randomness_audit,
    run_walk_forward_backtest,
)
from .telegram_bot import TelegramBotService

# Load .env when running locally (no-op on Cloud where env vars are injected directly)
load_dotenv(ROOT_DIR / ".env")

VN_TZ = timezone(timedelta(hours=7))
CODE_VERSION = compute_code_version()


class AppContext:
    def __init__(self, db: GameDB | None = None, drive: DriveSyncManager | None = None):
        self.drive = drive or DriveSyncManager()
        self.db = db or GameDB()
        self.history_payload: dict[str, Any] = load_local_history()
        self.draws: list[dict[str, Any]] = self.history_payload.get("draws", [])
        self.draws_by_date: dict[str, dict[str, Any]] = {d["date"]: d for d in self.draws}
        self.last_settled_count: int = 0
        self.bot: TelegramBotService | None = None

    def refresh_data_with_events(self, online: bool = True) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if online or not self.draws:
            self.history_payload = sync_history(window_days=HISTORY_WINDOW_DAYS)
        else:
            self.history_payload = load_local_history()
        self.draws = self.history_payload.get("draws", [])
        self.draws_by_date = {d["date"]: d for d in self.draws}
        events = self.db.auto_settle_live_bets_detailed(self.draws_by_date)
        self.last_settled_count = len(events)
        return self.meta(), events

    def refresh_data(self, online: bool = True) -> dict[str, Any]:
        meta, _ = self.refresh_data_with_events(online=online)
        return meta

    def next_live_date(self) -> str:
        now_vn = datetime.now(VN_TZ)
        today_str = now_vn.strftime("%Y-%m-%d")
        last_date = self.draws[-1]["date"] if self.draws else ""
        if today_str > last_date:
            return today_str
        return (now_vn + timedelta(days=1)).strftime("%Y-%m-%d")

    def meta(self) -> dict[str, Any]:
        return {
            "count": len(self.draws),
            "first_date": self.draws[0]["date"] if self.draws else None,
            "last_date": self.draws[-1]["date"] if self.draws else None,
            "updated_at": self.history_payload.get("updated_at"),
            "sources": self.history_payload.get("sources", []),
            "online_synced": self.history_payload.get("online_synced", False),
            "sync_errors": self.history_payload.get("sync_errors", []),
            "next_live_date": self.next_live_date(),
            "auto_settled_live_bets": self.last_settled_count,
            "is_local_mode": "PORT" not in os.environ,
            "drive": self.drive.status(),
            "telegram": self.bot.status() if self.bot else {"enabled": False, "mode": "disabled"},
            "rules": {
                "cost_per_point": COST_PER_POINT,
                "payout_per_hit": PAYOUT_PER_HIT,
                "default_initial_balance": DEFAULT_INITIAL_BALANCE,
                "p_hit_day_pct": round(P_HIT_DAY * 100.0, 2),
                "house_edge_pct": round(HOUSE_EDGE_PCT, 2),
            },
            "prize_labels": PRIZE_LABELS,
        }


def create_app(
    db: GameDB | None = None,
    drive: DriveSyncManager | None = None,
    auto_sync_on_startup: bool = True,
    enable_telegram: bool = True,
) -> Starlette:
    ctx = AppContext(db=db, drive=drive)
    if enable_telegram:
        ctx.bot = TelegramBotService(ctx)

    async def _daily_draw_scheduler() -> None:
        """Auto-sync XSMB, settle live bets, notify Telegram & backup Drive at 18:35 VN."""
        notified_dates: set[str] = set()
        if ctx.draws:
            notified_dates.add(ctx.draws[-1]["date"])

        while True:
            try:
                await asyncio.sleep(30)
                now_vn = datetime.now(VN_TZ)
                today_str = now_vn.strftime("%Y-%m-%d")
                if today_str in notified_dates:
                    continue
                if (now_vn.hour > 18) or (now_vn.hour == 18 and now_vn.minute >= 35):
                    meta, events = await asyncio.to_thread(ctx.refresh_data_with_events, True)
                    if meta.get("last_date") == today_str:
                        notified_dates.add(today_str)
                        await asyncio.to_thread(ctx.drive.backup_to_drive)
                        if ctx.bot and ctx.bot.app is not None:
                            await ctx.bot.notify_settled_events(events, latest_draw=ctx.draws[-1])
            except asyncio.CancelledError:
                break
            except Exception:
                await asyncio.sleep(60)

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        if ctx.drive.enabled:
            # On Cloud (ephemeral disk), ALWAYS restore authoritative DB from Google Drive
            # because GameDB() creates an empty schema file during import before lifespan runs.
            force_restore = "PORT" in os.environ
            res = await asyncio.to_thread(ctx.drive.restore_from_drive, force_restore)
            if "game.db" in res.get("restored", []):
                ctx.db = GameDB(db_path=ctx.drive.db_path)
            if "xsmb_500.json" in res.get("restored", []):
                ctx.history_payload = load_local_history()
                ctx.draws = ctx.history_payload.get("draws", [])
                ctx.draws_by_date = {d["date"]: d for d in ctx.draws}

        ctx.db.ensure_default_player()

        if auto_sync_on_startup:
            _, startup_events = await asyncio.to_thread(ctx.refresh_data_with_events, True)
            if ctx.drive.enabled:
                ctx.drive.backup_async()
        else:
            startup_events = []
            if not ctx.draws:
                ctx.refresh_data(online=False)

        scheduler_task: asyncio.Task | None = None
        if ctx.bot and ctx.bot.enabled:
            await ctx.bot.start()
            if startup_events and ctx.bot.app is not None:
                await ctx.bot.notify_settled_events(startup_events, latest_draw=None)

        if auto_sync_on_startup:
            scheduler_task = asyncio.create_task(_daily_draw_scheduler())

        try:
            yield
        finally:
            if scheduler_task is not None:
                scheduler_task.cancel()
            if ctx.bot:
                await ctx.bot.stop()
            if ctx.drive.enabled:
                ctx.drive.backup_to_drive()

    # ---------------- Route Handlers ----------------
    async def index(_request: Request):
        return FileResponse(STATIC_DIR / "index.html")

    async def health(_request: Request):
        return JSONResponse({"status": "ok", "code_version": CODE_VERSION, "meta": ctx.meta()})

    async def api_sync(_request: Request):
        meta, events = await asyncio.to_thread(ctx.refresh_data_with_events, True)
        if ctx.bot and ctx.bot.app is not None and events:
            await ctx.bot.notify_settled_events(events, latest_draw=None)
        if ctx.drive.enabled:
            await asyncio.to_thread(ctx.drive.backup_to_drive)
            meta = ctx.meta()
        return JSONResponse({"status": "ok", "meta": meta})

    async def api_drive_backup(_request: Request):
        res = await asyncio.to_thread(ctx.drive.backup_to_drive)
        return JSONResponse(res)

    async def telegram_webhook(request: Request):
        secret = request.path_params.get("secret", "")
        if not ctx.bot or not ctx.bot.enabled or secret != ctx.bot.webhook_secret:
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        payload = await request.json()
        await ctx.bot.process_webhook_update(payload)
        return JSONResponse({"ok": True})

    async def api_list_players(_request: Request):
        ctx.db.ensure_default_player()
        return JSONResponse({"players": ctx.db.list_players()})

    async def api_create_player(request: Request):
        try:
            body = await request.json()
            name = str(body.get("name", "")).strip()
            init_bal = int(body.get("initial_balance", DEFAULT_INITIAL_BALANCE))
            password = body.get("password")
            player = ctx.db.create_player(
                name,
                init_bal,
                password=str(password) if password else None,
            )
            ctx.drive.backup_async()
            return JSONResponse({"player": player, "players": ctx.db.list_players()})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_set_player_password(request: Request):
        try:
            player_id = int(request.path_params["player_id"])
            body = await request.json()
            new_pw = str(body.get("new_password", ""))
            cur_pw = body.get("current_password")
            player = ctx.db.set_player_password(
                player_id=player_id,
                new_password=new_pw,
                current_password=str(cur_pw) if cur_pw else None,
            )
            ctx.drive.backup_async()
            return JSONResponse({"player": player, "players": ctx.db.list_players()})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_auth_login(request: Request):
        try:
            body = await request.json()
            player = ctx.db.authenticate_player(
                username=str(body.get("name", "")),
                password=str(body.get("password", "")),
            )
            return JSONResponse({"player": player})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=401)

    async def api_delete_player(request: Request):
        try:
            player_id = int(request.path_params["player_id"])
            res = ctx.db.delete_player(player_id)
            ctx.drive.backup_async()
            return JSONResponse(res)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_recommend(request: Request):
        try:
            mode = request.query_params.get("mode", "replay")
            count = int(request.query_params.get("count", "10"))
            method = request.query_params.get("method", "composite")
            player_id_param = request.query_params.get("player_id")
            visible_draws = ctx.draws
            if mode == "replay" and len(ctx.draws) >= 35:
                player = (
                    ctx.db.get_player(int(player_id_param))
                    if player_id_param
                    else ctx.db.ensure_default_player()
                ) or ctx.db.ensure_default_player()
                sess = ctx.db.get_or_create_active_replay(player["id"], len(ctx.draws))
                visible_draws = ctx.draws[: int(sess["current_index"])]
            return JSONResponse(recommend_numbers(visible_draws, count=count, method=method))
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_strategy_advisor(request: Request):
        try:
            body = await request.json() if await request.body() else {}
            mode = str(body.get("mode", "live"))
            player_id = body.get("player_id")
            player = (
                ctx.db.get_player(int(player_id))
                if player_id is not None
                else ctx.db.ensure_default_player()
            ) or ctx.db.ensure_default_player()

            visible_draws = ctx.draws
            default_bal = int(player["live_balance"])
            if mode == "replay" and len(ctx.draws) >= 35:
                sess = ctx.db.get_or_create_active_replay(player["id"], len(ctx.draws))
                visible_draws = ctx.draws[: int(sess["current_index"])]
                default_bal = int(sess["balance"])

            balance = int(body.get("balance") or default_bal)
            target_balance = body.get("target_balance")
            horizon_days = int(body.get("horizon_days", 30))
            stop_loss_pct = float(body.get("stop_loss_pct", 30.0))
            risk_profile = str(body.get("risk_profile", "balanced"))

            res = build_strategy_advisor(
                draws=visible_draws,
                balance=balance,
                target_balance=int(target_balance) if target_balance else None,
                horizon_days=horizon_days,
                stop_loss_pct=stop_loss_pct,
                risk_profile=risk_profile,
            )
            return JSONResponse(res)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_daily_budget_plan(request: Request):
        try:
            body = await request.json() if await request.body() else {}
            mode = str(body.get("mode", "live"))
            player_id = body.get("player_id")
            daily_points = int(body.get("daily_points", 30))
            method = str(body.get("method", "composite"))

            visible_draws = ctx.draws
            if mode == "replay" and len(ctx.draws) >= 35:
                player = (
                    ctx.db.get_player(int(player_id))
                    if player_id is not None
                    else ctx.db.ensure_default_player()
                ) or ctx.db.ensure_default_player()
                sess = ctx.db.get_or_create_active_replay(player["id"], len(ctx.draws))
                visible_draws = ctx.draws[: int(sess["current_index"])]

            return JSONResponse(
                build_daily_budget_plan(
                    draws=visible_draws,
                    daily_points=daily_points,
                    method=method,
                )
            )
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_reset_live(request: Request):
        try:
            player_id = int(request.path_params["player_id"])
            body = await request.json() if await request.body() else {}
            init_bal = int(body.get("initial_balance", DEFAULT_INITIAL_BALANCE))
            player = ctx.db.reset_live_wallet(player_id, init_bal)
            return JSONResponse({"player": player})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_state(request: Request):
        try:
            mode = request.query_params.get("mode", "replay")
            if mode not in ("replay", "live"):
                mode = "replay"

            player_id_param = request.query_params.get("player_id")
            if player_id_param:
                player = ctx.db.get_player(int(player_id_param))
                if not player:
                    player = ctx.db.ensure_default_player()
            else:
                player = ctx.db.ensure_default_player()

            draws = ctx.draws
            session = None
            target_draw_date = ctx.next_live_date()
            visible_draws = draws
            latest_draw = draws[-1] if draws else None

            if mode == "replay" and len(draws) >= 35:
                session = ctx.db.get_or_create_active_replay(
                    player_id=player["id"],
                    total_draws=len(draws),
                )
                cur_idx = int(session["current_index"])
                visible_draws = draws[:cur_idx]
                latest_draw = draws[cur_idx - 1] if cur_idx > 0 else None
                target_draw_date = draws[cur_idx]["date"] if cur_idx < len(draws) else None

            analysis = analyze_numbers(visible_draws)
            financial = ctx.db.get_financial_summary(
                player_id=player["id"],
                mode=mode,
                session_id=session["id"] if session else None,
            )

            return JSONResponse({
                "mode": mode,
                "player": player,
                "meta": ctx.meta(),
                "session": session,
                "target_draw_date": target_draw_date,
                "latest_draw": latest_draw,
                "analysis": analysis,
                "financial": financial,
            })
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_replay_new(request: Request):
        try:
            body = await request.json()
            player_id = int(body["player_id"])
            start_index = body.get("start_index")
            initial_balance = body.get("initial_balance")
            sess = ctx.db.start_new_replay(
                player_id=player_id,
                total_draws=len(ctx.draws),
                start_index=int(start_index) if start_index is not None else None,
                initial_balance=int(initial_balance) if initial_balance is not None else None,
            )
            return JSONResponse({"session": sess})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_replay_play(request: Request):
        try:
            body = await request.json()
            session_id = int(body["session_id"])
            bets = body.get("bets", [])
            strategy_tag = str(body.get("strategy_tag", "manual"))
            skip_day = bool(body.get("skip_day", False))

            outcome = ctx.db.play_replay_day(
                session_id=session_id,
                bets=bets,
                draws=ctx.draws,
                strategy_tag=strategy_tag,
                skip_day=skip_day,
            )
            sess = outcome["session"]
            cur_idx = int(sess["current_index"])
            visible_draws = ctx.draws[:cur_idx]
            analysis = analyze_numbers(visible_draws)
            financial = ctx.db.get_financial_summary(
                player_id=sess["player_id"],
                mode="replay",
                session_id=sess["id"],
            )
            target_draw_date = ctx.draws[cur_idx]["date"] if cur_idx < len(ctx.draws) else None

            return JSONResponse({
                "outcome": outcome,
                "session": sess,
                "target_draw_date": target_draw_date,
                "latest_draw": outcome["revealed_draw"],
                "analysis": analysis,
                "financial": financial,
            })
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_live_bet(request: Request):
        try:
            body = await request.json()
            player_id = int(body["player_id"])
            draw_date = str(body.get("draw_date") or ctx.next_live_date())
            bets = body.get("bets", [])
            strategy_tag = str(body.get("strategy_tag", "manual"))
            bet = ctx.db.place_live_bet(
                player_id=player_id,
                draw_date=draw_date,
                bets=bets,
                draws_by_date=ctx.draws_by_date,
                strategy_tag=strategy_tag,
            )
            financial = ctx.db.get_financial_summary(player_id=player_id, mode="live")
            player = ctx.db.get_player(player_id)
            ctx.drive.backup_async()
            return JSONResponse({"bet": bet, "player": player, "financial": financial})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_live_cancel(request: Request):
        try:
            body = await request.json()
            player_id = int(body["player_id"])
            bet_id = int(body["bet_id"])
            res = ctx.db.cancel_live_bet(bet_id=bet_id, player_id=player_id)
            financial = ctx.db.get_financial_summary(player_id=player_id, mode="live")
            player = ctx.db.get_player(player_id)
            ctx.drive.backup_async()
            return JSONResponse({"result": res, "player": player, "financial": financial})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_bet_analytics(request: Request):
        try:
            body = await request.json()
            bets = body.get("bets", [])
            return JSONResponse(compute_bet_slip_analytics(bets))
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_audit(request: Request):
        try:
            window = int(request.query_params.get("window", str(len(ctx.draws) or HISTORY_WINDOW_DAYS)))
            window = max(30, min(len(ctx.draws), window)) if ctx.draws else 0
            subset = ctx.draws[-window:] if window > 0 else []
            return JSONResponse(run_randomness_audit(subset))
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_backtest(request: Request):
        try:
            body = await request.json() if await request.body() else {}
            res = run_walk_forward_backtest(
                draws=ctx.draws,
                warmup_days=int(body.get("warmup_days", 100)),
                numbers_per_day=int(body.get("numbers_per_day", 3)),
                points_per_number=int(body.get("points_per_number", 10)),
                initial_balance=int(body.get("initial_balance", DEFAULT_INITIAL_BALANCE)),
                seed=int(body.get("seed", 42)),
            )
            return JSONResponse(res)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_montecarlo(request: Request):
        try:
            body = await request.json() if await request.body() else {}
            res = run_monte_carlo_strategies(
                initial_balance=int(body.get("initial_balance", DEFAULT_INITIAL_BALANCE)),
                target_balance=int(body.get("target_balance", DEFAULT_INITIAL_BALANCE * 2)),
                max_days=int(body.get("max_days", 120)),
                n_sims=int(body.get("n_sims", 2000)),
                seed=int(body.get("seed", 42)),
            )
            return JSONResponse(res)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_leaderboard(request: Request):
        mode = request.query_params.get("mode", "replay")
        if mode not in ("replay", "live"):
            mode = "replay"
        return JSONResponse({"mode": mode, "leaderboard": ctx.db.get_leaderboard(mode=mode)})

    async def api_draws(request: Request):
        limit = max(1, min(500, int(request.query_params.get("limit", "30"))))
        return JSONResponse({"draws": list(reversed(ctx.draws[-limit:]))})

    async def api_shutdown(request: Request):
        if "PORT" in os.environ:
            return JSONResponse({"error": "Shutdown chỉ khả dụng khi chạy local."}, status_code=403)
        client_host = request.client.host if request.client else ""
        if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
            return JSONResponse({"error": "Forbidden"}, status_code=403)

        def _stop():
            time.sleep(0.35)
            os._exit(0)

        threading.Thread(target=_stop, daemon=True).start()
        return JSONResponse({"status": "shutting_down"})

    routes = [
        Route("/", index, methods=["GET"]),
        Route("/api/health", health, methods=["GET"]),
        Route("/api/shutdown", api_shutdown, methods=["POST"]),
        Route("/api/sync", api_sync, methods=["POST"]),
        Route("/api/drive/backup", api_drive_backup, methods=["POST"]),
        Route("/telegram/webhook/{secret:str}", telegram_webhook, methods=["POST"]),
        Route("/api/players", api_list_players, methods=["GET"]),
        Route("/api/players", api_create_player, methods=["POST"]),
        Route("/api/players/{player_id:int}", api_delete_player, methods=["DELETE"]),
        Route("/api/players/{player_id:int}/password", api_set_player_password, methods=["POST"]),
        Route("/api/players/{player_id:int}/reset-live", api_reset_live, methods=["POST"]),
        Route("/api/auth/login", api_auth_login, methods=["POST"]),
        Route("/api/recommend", api_recommend, methods=["GET"]),
        Route("/api/daily-budget-plan", api_daily_budget_plan, methods=["POST"]),
        Route("/api/strategy-advisor", api_strategy_advisor, methods=["POST"]),
        Route("/api/state", api_state, methods=["GET"]),
        Route("/api/replay/new", api_replay_new, methods=["POST"]),
        Route("/api/replay/play", api_replay_play, methods=["POST"]),
        Route("/api/live/bet", api_live_bet, methods=["POST"]),
        Route("/api/live/cancel", api_live_cancel, methods=["POST"]),
        Route("/api/bet-analytics", api_bet_analytics, methods=["POST"]),
        Route("/api/audit", api_audit, methods=["GET"]),
        Route("/api/backtest", api_backtest, methods=["POST"]),
        Route("/api/montecarlo", api_montecarlo, methods=["POST"]),
        Route("/api/leaderboard", api_leaderboard, methods=["GET"]),
        Route("/api/draws", api_draws, methods=["GET"]),
        Mount("/static", app=StaticFiles(directory=str(STATIC_DIR)), name="static"),
    ]

    app = Starlette(
        routes=routes,
        lifespan=lifespan,
        middleware=[
            Middleware(
                CORSMiddleware,
                allow_origins=["*"],
                allow_methods=["*"],
                allow_headers=["*"],
            )
        ],
    )
    app.state.ctx = ctx
    return app


app = create_app()
