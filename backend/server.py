"""Starlette Web Backend, Closed Admin Auth, Telegram Bot Host, Drive Sync & Daily Scheduler."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hmac
import os
import threading
import time
from typing import Any

from dotenv import load_dotenv
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .config import (
    COST_PER_POINT,
    DAILY_SUGGESTION_HOUR,
    DAILY_SUGGESTION_MINUTE,
    DRAW_CUTOFF_HOUR,
    DRAW_CUTOFF_MINUTE,
    DRAW_RESULT_HOUR,
    DRAW_RESULT_MINUTE,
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
from .security import (
    RateLimiter,
    SESSION_COOKIE_NAME,
    SessionManager,
    apply_security_headers,
    get_client_ip,
)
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

PUBLIC_STATIC_PATHS = {
    "/static/app_icon.png",
    "/static/app_icon.ico",
}


class AppContext:
    def __init__(
        self,
        db: GameDB | None = None,
        drive: DriveSyncManager | None = None,
        auth_required: bool = False,
    ):
        self.drive = drive or DriveSyncManager()
        self.db = db or GameDB()
        self.auth_required = auth_required
        self.history_payload: dict[str, Any] = load_local_history()
        self.draws: list[dict[str, Any]] = self.history_payload.get("draws", [])
        self.draws_by_date: dict[str, dict[str, Any]] = {d["date"]: d for d in self.draws}
        self.last_settled_count: int = 0
        self.last_sync_monotonic: float = 0.0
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
            "online_synced": self.history_payload.get("online_synced", False),
            "next_live_date": self.next_live_date(),
            "auto_settled_live_bets": self.last_settled_count,
            "is_local_mode": "PORT" not in os.environ,
            "auth_required": self.auth_required,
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


def _detect_auth_required() -> bool:
    """Fail-closed on Cloud (PORT in env) or whenever ADMIN_PASSWORD / REQUIRE_AUTH is set."""
    if "PORT" in os.environ:
        return True
    if os.environ.get("REQUIRE_AUTH", "").strip().lower() in ("1", "true", "yes"):
        return True
    if os.environ.get("ADMIN_PASSWORD", "").strip():
        return True
    return False


async def run_daily_scheduler_tick(
    ctx: AppContext,
    now_vn: datetime,
    notified_result_dates: set[str],
) -> dict[str, Any]:
    """Run one tick of the daily VN (UTC+7) schedule:
    1) 16:30–18:29 (2h before 18:30 draw): push daily high-probability suggestions once/day per user.
    2) >= 18:35: auto-sync XSMB results, settle live bets, backup Drive & push settlement results.
    """
    today_str = now_vn.strftime("%Y-%m-%d")
    hm = (now_vn.hour, now_vn.minute)
    result: dict[str, Any] = {
        "date": today_str,
        "suggestions_sent": 0,
        "result_notified": False,
    }

    # 1. Pre-draw 16:30 daily suggestion push
    if (
        (DAILY_SUGGESTION_HOUR, DAILY_SUGGESTION_MINUTE) <= hm < (DRAW_CUTOFF_HOUR, DRAW_CUTOFF_MINUTE)
        and today_str not in ctx.draws_by_date
        and ctx.bot is not None
        and ctx.bot.app is not None
        and ctx.bot.has_pending_daily_suggestion_recipients(today_str)
    ):
        yesterday_str = (now_vn - timedelta(days=1)).strftime("%Y-%m-%d")
        last_date = ctx.draws[-1]["date"] if ctx.draws else ""
        if last_date < yesterday_str:
            _, events = await asyncio.to_thread(ctx.refresh_data_with_events, True)
            if events:
                ctx.drive.backup_async()
                await ctx.bot.notify_settled_events(events, latest_draw=None)

        if today_str not in ctx.draws_by_date and ctx.draws:
            sent = await ctx.bot.push_daily_suggestions(target_date=today_str)
            result["suggestions_sent"] = sent
            if sent > 0 and ctx.drive.enabled:
                ctx.drive.backup_async()

    # 2. Post-draw 18:35 result sync, auto-settle & push
    if today_str not in notified_result_dates and hm >= (DRAW_RESULT_HOUR, DRAW_RESULT_MINUTE):
        meta, events = await asyncio.to_thread(ctx.refresh_data_with_events, True)
        if meta.get("last_date") == today_str:
            notified_result_dates.add(today_str)
            await asyncio.to_thread(ctx.drive.backup_to_drive)
            if ctx.bot and ctx.bot.app is not None:
                await ctx.bot.notify_settled_events(events, latest_draw=ctx.draws[-1])
            result["result_notified"] = True

    return result


def create_app(
    db: GameDB | None = None,
    drive: DriveSyncManager | None = None,
    auto_sync_on_startup: bool = True,
    enable_telegram: bool = True,
    require_auth: bool | None = None,
) -> Starlette:
    auth_required = _detect_auth_required() if require_auth is None else bool(require_auth)
    ctx = AppContext(db=db, drive=drive, auth_required=auth_required)
    sessions = SessionManager()
    limiter = RateLimiter()
    if enable_telegram:
        ctx.bot = TelegramBotService(ctx)

    def _bootstrap_admin_if_configured() -> None:
        admin_pw = os.environ.get("ADMIN_PASSWORD", "").strip()
        if not admin_pw:
            return
        admin_user = os.environ.get("ADMIN_USERNAME", "admin").strip() or "admin"
        try:
            ctx.db.ensure_admin_account(admin_user, admin_pw)
        except Exception as exc:
            print(f"[WARN] Không thể khởi tạo tài khoản quản trị ({admin_user}): {exc}")

    def _resolve_session_user(request: Request) -> dict[str, Any] | None:
        raw_token = request.cookies.get(SESSION_COOKIE_NAME)
        parsed = sessions.verify_token(raw_token)
        if not parsed:
            return None
        rec = ctx.db.get_player_auth_record(parsed["uid"])
        if not rec:
            return None
        player, pw_fp = rec
        if not player.get("is_active", True):
            return None
        if not hmac.compare_digest(pw_fp, parsed["pwv"]):
            return None
        return player

    def _resolve_active_player(request: Request, requested_player_id: int | None = None) -> dict[str, Any]:
        """When auth is active, ALWAYS use the authenticated user (prevents IDOR)."""
        user = getattr(request.state, "user", None)
        if auth_required:
            if user is None:
                raise PermissionError("Vui lòng đăng nhập để tiếp tục.")
            return user
        if requested_player_id is not None:
            found = ctx.db.get_player(int(requested_player_id))
            if found:
                return found
        return ctx.db.ensure_default_player()

    def _require_admin(request: Request) -> JSONResponse | None:
        if not auth_required:
            return None
        user = getattr(request.state, "user", None)
        if user is None:
            return JSONResponse({"error": "Vui lòng đăng nhập để tiếp tục."}, status_code=401)
        if not user.get("is_admin"):
            return JSONResponse(
                {"error": "Chỉ quản trị viên mới có quyền thực hiện thao tác này."},
                status_code=403,
            )
        return None

    class SecurityGateMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request: Request, call_next):
            path = request.url.path
            method = request.method.upper()
            ip = get_client_ip(request)

            # 1. Rate limiting
            if path == "/api/auth/login" and method == "POST":
                ok, retry = limiter.allow("login", ip, limit=8, window_seconds=300)
                if not ok:
                    resp = JSONResponse(
                        {"error": f"Bạn thử đăng nhập quá nhiều lần. Vui lòng chờ {retry} giây rồi thử lại."},
                        status_code=429,
                    )
                    resp.headers["Retry-After"] = str(retry)
                    return apply_security_headers(resp, request)
            elif path in ("/api/sync", "/api/montecarlo", "/api/backtest", "/api/drive/backup") and method == "POST":
                ok, retry = limiter.allow("heavy", ip, limit=15, window_seconds=60)
                if not ok:
                    resp = JSONResponse(
                        {"error": f"Thao tác quá nhanh. Vui lòng chờ {retry} giây rồi thử lại."},
                        status_code=429,
                    )
                    resp.headers["Retry-After"] = str(retry)
                    return apply_security_headers(resp, request)
            elif path.startswith("/api/"):
                ok, retry = limiter.allow("api", ip, limit=180, window_seconds=60)
                if not ok:
                    resp = JSONResponse(
                        {"error": "Quá nhiều yêu cầu trong thời gian ngắn. Vui lòng thử lại sau ít giây."},
                        status_code=429,
                    )
                    resp.headers["Retry-After"] = str(retry)
                    return apply_security_headers(resp, request)

            # 2. Resolve authenticated user from signed HttpOnly cookie
            user = _resolve_session_user(request)
            request.state.user = user

            # 3. Strict private-web gate when auth_required is active
            if auth_required and user is None:
                is_public = (
                    (path in ("/", "/login") and method == "GET")
                    or (path == "/api/health" and method == "GET")
                    or (path == "/api/auth/me" and method == "GET")
                    or (path in ("/api/auth/login", "/api/auth/logout") and method == "POST")
                    or (path.startswith("/telegram/webhook/") and method == "POST")
                    or (path in PUBLIC_STATIC_PATHS and method == "GET")
                )
                if not is_public:
                    if path.startswith("/api/") or path.startswith("/static/"):
                        resp = JSONResponse(
                            {"error": "Vui lòng đăng nhập để truy cập hệ thống."},
                            status_code=401,
                        )
                    else:
                        resp = RedirectResponse(url="/login", status_code=302)
                    return apply_security_headers(resp, request)

            response = await call_next(request)
            return apply_security_headers(response, request)

    async def _daily_draw_scheduler() -> None:
        """Daily VN scheduler: 16:30 pre-draw suggestions & 18:35 result sync/settlement."""
        notified_dates: set[str] = set()
        if ctx.draws:
            notified_dates.add(ctx.draws[-1]["date"])

        first_tick = True
        while True:
            try:
                await asyncio.sleep(2 if first_tick else 30)
                first_tick = False
                await run_daily_scheduler_tick(ctx, datetime.now(VN_TZ), notified_dates)
            except asyncio.CancelledError:
                break
            except Exception:
                await asyncio.sleep(60)

    @asynccontextmanager
    async def lifespan(_app: Starlette):
        if ctx.drive.enabled:
            force_restore = "PORT" in os.environ
            res = await asyncio.to_thread(ctx.drive.restore_from_drive, force_restore)
            if "game.db" in res.get("restored", []):
                ctx.db = GameDB(db_path=ctx.drive.db_path)
            if "xsmb_500.json" in res.get("restored", []):
                ctx.history_payload = load_local_history()
                ctx.draws = ctx.history_payload.get("draws", [])
                ctx.draws_by_date = {d["date"]: d for d in ctx.draws}

        _bootstrap_admin_if_configured()
        if not auth_required:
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
    async def index(request: Request):
        if auth_required and getattr(request.state, "user", None) is None:
            return FileResponse(STATIC_DIR / "login.html")
        return FileResponse(STATIC_DIR / "index.html")

    async def login_page(request: Request):
        if not auth_required or getattr(request.state, "user", None) is not None:
            return RedirectResponse(url="/", status_code=302)
        return FileResponse(STATIC_DIR / "login.html")

    async def health(request: Request):
        # On Cloud / auth mode, expose ONLY minimal status for uptime pingers (zero internal leakage)
        if auth_required and "PORT" in os.environ:
            return JSONResponse({"status": "ok"})
        # Local desktop launcher (app.py) checks `rules` and `code_version` on localhost
        client_host = request.client.host if request.client else ""
        if "PORT" not in os.environ and client_host in ("127.0.0.1", "::1", "localhost", "testclient"):
            return JSONResponse({"status": "ok", "code_version": CODE_VERSION, "meta": ctx.meta()})
        return JSONResponse({"status": "ok"})

    async def api_auth_me(request: Request):
        user = getattr(request.state, "user", None)
        if not auth_required and user is None:
            user = ctx.db.ensure_default_player()
        return JSONResponse({
            "authenticated": bool(user) if auth_required else True,
            "require_auth": auth_required,
            "user": user,
            "admin_configured": bool(os.environ.get("ADMIN_PASSWORD", "").strip()),
        })

    async def api_auth_login(request: Request):
        try:
            body = await request.json()
            player = ctx.db.authenticate_player(
                username=str(body.get("name", "")),
                password=str(body.get("password", "")),
            )
            rec = ctx.db.get_player_auth_record(player["id"])
            if not rec:
                return JSONResponse({"error": "Sai tên tài khoản hoặc mật khẩu."}, status_code=401)
            _, pw_fp = rec
            resp = JSONResponse({"player": player})
            sessions.set_cookie(resp, request, player_id=player["id"], pw_fingerprint=pw_fp)
            return resp
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=401)

    async def api_auth_logout(request: Request):
        resp = JSONResponse({"ok": True})
        sessions.clear_cookie(resp, request)
        return resp

    async def api_sync(request: Request):
        user = getattr(request.state, "user", None)
        is_admin = (not auth_required) or bool(user and user.get("is_admin"))
        now = time.monotonic()
        if auth_required and not is_admin and (now - ctx.last_sync_monotonic) < 30.0:
            wait_s = max(1, int(30.0 - (now - ctx.last_sync_monotonic)))
            return JSONResponse(
                {"error": f"Dữ liệu vừa được cập nhật. Vui lòng thử lại sau {wait_s} giây."},
                status_code=429,
            )
        ctx.last_sync_monotonic = now
        meta, events = await asyncio.to_thread(ctx.refresh_data_with_events, True)
        if ctx.bot and ctx.bot.app is not None and events:
            await ctx.bot.notify_settled_events(events, latest_draw=None)
        if ctx.drive.enabled:
            await asyncio.to_thread(ctx.drive.backup_to_drive)
            meta = ctx.meta()
        return JSONResponse({"status": "ok", "meta": meta})

    async def api_drive_backup(request: Request):
        denied = _require_admin(request)
        if denied:
            return denied
        res = await asyncio.to_thread(ctx.drive.backup_to_drive)
        return JSONResponse(res)

    async def telegram_webhook(request: Request):
        secret = request.path_params.get("secret", "")
        if not ctx.bot or not ctx.bot.enabled or not ctx.bot.webhook_secret:
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        if not hmac.compare_digest(secret, ctx.bot.webhook_secret):
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        header_token = request.headers.get("x-telegram-bot-api-secret-token", "")
        if header_token and not hmac.compare_digest(header_token, ctx.bot.webhook_secret):
            return JSONResponse({"error": "Forbidden"}, status_code=403)
        payload = await request.json()
        await ctx.bot.process_webhook_update(payload)
        return JSONResponse({"ok": True})

    async def api_list_players(request: Request):
        if auth_required:
            user = getattr(request.state, "user", None)
            if user and user.get("is_admin"):
                return JSONResponse({"players": ctx.db.list_players(), "is_admin": True})
            return JSONResponse({"players": [user] if user else [], "is_admin": False})
        ctx.db.ensure_default_player()
        return JSONResponse({"players": ctx.db.list_players(), "is_admin": True})

    async def api_create_player(request: Request):
        denied = _require_admin(request)
        if denied:
            return denied
        try:
            body = await request.json()
            name = str(body.get("name", "")).strip()
            init_bal = int(body.get("initial_balance", DEFAULT_INITIAL_BALANCE))
            password = str(body.get("password") or "").strip()
            if auth_required and len(password) < 6:
                return JSONResponse(
                    {"error": "Bắt buộc đặt mật khẩu tối thiểu 6 ký tự cho tài khoản mới."},
                    status_code=400,
                )
            player = ctx.db.create_player(
                name,
                init_bal,
                password=password if password else None,
                allow_existing=not auth_required,
                is_admin=False,
            )
            ctx.drive.backup_async()
            return JSONResponse({"player": player, "players": ctx.db.list_players()})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_set_player_password(request: Request):
        try:
            player_id = int(request.path_params["player_id"])
            user = getattr(request.state, "user", None)
            if auth_required:
                if user is None:
                    return JSONResponse({"error": "Vui lòng đăng nhập."}, status_code=401)
                if player_id != user["id"] and not user.get("is_admin"):
                    return JSONResponse({"error": "Bạn chỉ có thể đổi mật khẩu của chính mình."}, status_code=403)
            body = await request.json()
            new_pw = str(body.get("new_password", ""))
            cur_pw = body.get("current_password")
            player = ctx.db.set_player_password(
                player_id=player_id,
                new_password=new_pw,
                current_password=str(cur_pw) if cur_pw else None,
            )
            ctx.drive.backup_async()
            players_payload = (
                ctx.db.list_players()
                if (not auth_required or (user and user.get("is_admin")))
                else [player]
            )
            resp = JSONResponse({"player": player, "players": players_payload})
            # Refresh current browser cookie so user stays signed in while old sessions expire
            if auth_required and user and player_id == user["id"]:
                rec = ctx.db.get_player_auth_record(player_id)
                if rec:
                    sessions.set_cookie(resp, request, player_id=player_id, pw_fingerprint=rec[1])
            return resp
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_admin_reset_password(request: Request):
        denied = _require_admin(request)
        if denied:
            return denied
        try:
            player_id = int(request.path_params["player_id"])
            body = await request.json()
            new_pw = str(body.get("new_password", ""))
            player = ctx.db.admin_reset_password(player_id=player_id, new_password=new_pw)
            ctx.drive.backup_async()
            resp = JSONResponse({"player": player, "players": ctx.db.list_players()})
            user = getattr(request.state, "user", None)
            if auth_required and user and player_id == user["id"]:
                rec = ctx.db.get_player_auth_record(player_id)
                if rec:
                    sessions.set_cookie(resp, request, player_id=player_id, pw_fingerprint=rec[1])
            return resp
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_admin_toggle_active(request: Request):
        denied = _require_admin(request)
        if denied:
            return denied
        try:
            player_id = int(request.path_params["player_id"])
            user = getattr(request.state, "user", None)
            if auth_required and user and player_id == user["id"]:
                return JSONResponse(
                    {"error": "Không thể tự khóa tài khoản quản trị đang đăng nhập."},
                    status_code=400,
                )
            body = await request.json()
            is_active = bool(body.get("is_active", True))
            player = ctx.db.set_player_active(player_id=player_id, is_active=is_active)
            ctx.drive.backup_async()
            return JSONResponse({"player": player, "players": ctx.db.list_players()})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_delete_player(request: Request):
        denied = _require_admin(request)
        if denied:
            return denied
        try:
            player_id = int(request.path_params["player_id"])
            user = getattr(request.state, "user", None)
            if auth_required and user and player_id == user["id"]:
                return JSONResponse(
                    {"error": "Không thể tự xóa tài khoản quản trị đang đăng nhập."},
                    status_code=400,
                )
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
                player = _resolve_active_player(
                    request, int(player_id_param) if player_id_param else None
                )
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
            player = _resolve_active_player(
                request, int(player_id) if player_id is not None else None
            )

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
                player = _resolve_active_player(
                    request, int(player_id) if player_id is not None else None
                )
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
            user = getattr(request.state, "user", None)
            if auth_required:
                if user is None:
                    return JSONResponse({"error": "Vui lòng đăng nhập."}, status_code=401)
                if player_id != user["id"] and not user.get("is_admin"):
                    return JSONResponse({"error": "Bạn chỉ có thể đặt lại ví của chính mình."}, status_code=403)
            body = await request.json() if await request.body() else {}
            init_bal = int(body.get("initial_balance", DEFAULT_INITIAL_BALANCE))
            player = ctx.db.reset_live_wallet(player_id, init_bal)
            ctx.drive.backup_async()
            return JSONResponse({"player": player})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_state(request: Request):
        try:
            mode = request.query_params.get("mode", "replay")
            if mode not in ("replay", "live"):
                mode = "replay"

            player_id_param = request.query_params.get("player_id")
            player = _resolve_active_player(
                request, int(player_id_param) if player_id_param else None
            )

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
            requested_pid = body.get("player_id")
            player = _resolve_active_player(
                request, int(requested_pid) if requested_pid is not None else None
            )
            start_index = body.get("start_index")
            initial_balance = body.get("initial_balance")
            sess = ctx.db.start_new_replay(
                player_id=player["id"],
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
            if auth_required:
                user = getattr(request.state, "user", None)
                existing_sess = ctx.db.get_replay_session(session_id)
                if not existing_sess or not user or existing_sess["player_id"] != user["id"]:
                    return JSONResponse(
                        {"error": "Bạn không có quyền thao tác trên phiên chơi này."},
                        status_code=403,
                    )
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
            requested_pid = body.get("player_id")
            player = _resolve_active_player(
                request, int(requested_pid) if requested_pid is not None else None
            )
            player_id = player["id"]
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
            updated_player = ctx.db.get_player(player_id)
            ctx.drive.backup_async()
            return JSONResponse({"bet": bet, "player": updated_player, "financial": financial})
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    async def api_live_cancel(request: Request):
        try:
            body = await request.json()
            requested_pid = body.get("player_id")
            player = _resolve_active_player(
                request, int(requested_pid) if requested_pid is not None else None
            )
            player_id = player["id"]
            bet_id = int(body["bet_id"])
            res = ctx.db.cancel_live_bet(bet_id=bet_id, player_id=player_id)
            financial = ctx.db.get_financial_summary(player_id=player_id, mode="live")
            updated_player = ctx.db.get_player(player_id)
            ctx.drive.backup_async()
            return JSONResponse({"result": res, "player": updated_player, "financial": financial})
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
        Route("/login", login_page, methods=["GET"]),
        Route("/api/health", health, methods=["GET"]),
        Route("/api/auth/me", api_auth_me, methods=["GET"]),
        Route("/api/auth/login", api_auth_login, methods=["POST"]),
        Route("/api/auth/logout", api_auth_logout, methods=["POST"]),
        Route("/api/shutdown", api_shutdown, methods=["POST"]),
        Route("/api/sync", api_sync, methods=["POST"]),
        Route("/api/drive/backup", api_drive_backup, methods=["POST"]),
        Route("/telegram/webhook/{secret:str}", telegram_webhook, methods=["POST"]),
        Route("/api/players", api_list_players, methods=["GET"]),
        Route("/api/players", api_create_player, methods=["POST"]),
        Route("/api/players/{player_id:int}", api_delete_player, methods=["DELETE"]),
        Route("/api/players/{player_id:int}/password", api_set_player_password, methods=["POST"]),
        Route("/api/players/{player_id:int}/admin-reset-password", api_admin_reset_password, methods=["POST"]),
        Route("/api/players/{player_id:int}/toggle-active", api_admin_toggle_active, methods=["POST"]),
        Route("/api/players/{player_id:int}/reset-live", api_reset_live, methods=["POST"]),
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
        middleware=[Middleware(SecurityGateMiddleware)],
    )
    app.state.ctx = ctx
    return app


app = create_app()
