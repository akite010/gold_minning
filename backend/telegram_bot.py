"""Minimalist, clean Telegram Bot for XSTK Lô Tô Lab (24/7 Cloud + Google Drive).

Focused strictly on 3 core actions after Login/Signup:
1. 📊 Xem Kết Quả (auto-refreshes if today's 18:30 draw is ready)
2. 🎯 Gợi Ý Theo Điểm (input daily points X -> optimal allocations -> 1-tap bet & auto wallet update)
3. 💰 Tình Trạng Ví (balance, profit/loss, days played, pending bets with 1-tap cancel)
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import html
import os
import re
from typing import Any, TYPE_CHECKING

from .config import (
    COST_PER_POINT,
    DAILY_SUGGESTION_HOUR,
    DAILY_SUGGESTION_MINUTE,
    DEFAULT_INITIAL_BALANCE,
    PRIZE_LABELS,
)
from .stats_engine import _fmt_k, build_daily_budget_plan, recommend_numbers

if TYPE_CHECKING:
    from .server import AppContext

VN_TZ = timezone(timedelta(hours=7))
DAILY_SUGGESTION_PUSH_TYPE = "daily_suggestion_1630"


def _fmt_signed_k(vnd: float | int) -> str:
    k = int(round(float(vnd) / 1000.0))
    if k == 0:
        return "0k"
    prefix = "+" if k > 0 else ""
    return prefix + f"{k:,}".replace(",", ".") + "k"


def parse_manual_bet_args(args: list[str], default_points: int = 10) -> list[dict[str, int]]:
    """Parse optional quick bet args like `27:10 62:5` or `27 62`."""
    bets: list[dict[str, int]] = []
    for raw in args:
        token = raw.strip().replace(",", "")
        if not token:
            continue
        if ":" in token or "=" in token or "x" in token.lower():
            parts = re.split(r"[:=xX]", token, maxsplit=1)
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                num, pts = int(parts[0]), int(parts[1])
                if 0 <= num <= 99 and pts > 0:
                    bets.append({"number": num, "points": pts})
        elif token.isdigit():
            num = int(token)
            if 0 <= num <= 99:
                bets.append({"number": num, "points": default_points})
    return bets


def format_draw_board_text(draw: dict[str, Any]) -> str:
    lines = [f"📊 <b>KẾT QUẢ XSMB · {draw['date']}</b>", "<pre>"]
    for tier, keys in PRIZE_LABELS:
        vals = "  ".join(draw["prizes"].get(k, "--") for k in keys)
        lines.append(f"{tier:<3}: {vals}")
    lines.append("</pre>")
    return "\n".join(lines)


class TelegramBotService:
    """Clean, minimalist Telegram Bot (Webhook on Cloud / Polling locally)."""

    def __init__(self, ctx: "AppContext"):
        self.ctx = ctx
        self.token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        allowed_raw = os.environ.get("TELEGRAM_ALLOWED_IDS", "").strip()
        self.allowed_ids: set[int] = {
            int(x.strip()) for x in allowed_raw.split(",") if x.strip().isdigit()
        }
        self.webhook_secret = (
            hashlib.sha256(f"xstk-wh:{self.token}".encode("utf-8")).hexdigest()[:24]
            if self.token
            else ""
        )
        self.webhook_base = (
            os.environ.get("TELEGRAM_WEBHOOK_URL", "").strip()
            or os.environ.get("RENDER_EXTERNAL_URL", "").strip()
            or os.environ.get("PUBLIC_URL", "").strip()
        ).rstrip("/")
        self.app: Any = None
        self.mode: str = "disabled"
        self.bot_username: str = os.environ.get("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
        self.last_error: str | None = None
        self._pending_proposals: dict[tuple[int, str], dict[str, Any]] = {}
        # Interactive state per Telegram user: login/register OR awaiting daily points input
        self._flows: dict[int, dict[str, Any]] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def _is_allowed(self, user_id: int) -> bool:
        return (not self.allowed_ids) or (user_id in self.allowed_ids)

    # ---------------- Keyboards ----------------
    def _auth_menu_markup(self):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        return InlineKeyboardMarkup([
            [InlineKeyboardButton("🔑 Đăng Nhập", callback_data="auth:login")]
        ])

    def _auth_cancel_markup(self):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        return InlineKeyboardMarkup([[InlineKeyboardButton("❌ Hủy", callback_data="auth:cancel")]])

    def _register_capital_markup(self):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton("500k", callback_data="auth:cap:500"),
                InlineKeyboardButton("2.000k", callback_data="auth:cap:2000"),
                InlineKeyboardButton("5.000k", callback_data="auth:cap:5000"),
                InlineKeyboardButton("10.000k", callback_data="auth:cap:10000"),
            ],
            [InlineKeyboardButton("❌ Hủy", callback_data="auth:cancel")],
        ])

    def _main_menu_markup(self):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton("📊 Xem Kết Quả", callback_data="menu:kq"),
                InlineKeyboardButton("🎯 Gợi Ý Theo Điểm", callback_data="menu:goiy"),
            ],
            [
                InlineKeyboardButton("💰 Tình Trạng Ví", callback_data="menu:vi"),
                InlineKeyboardButton("🚪 Đăng Xuất", callback_data="menu:logout"),
            ],
        ])

    def _points_picker_markup(self):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton("10đ (230k)", callback_data="pts:10"),
                InlineKeyboardButton("20đ (460k)", callback_data="pts:20"),
                InlineKeyboardButton("30đ (690k)", callback_data="pts:30"),
            ],
            [
                InlineKeyboardButton("50đ (1.150k)", callback_data="pts:50"),
                InlineKeyboardButton("100đ (2.300k)", callback_data="pts:100"),
            ],
            [InlineKeyboardButton("🏠 Menu chính", callback_data="menu:home")],
        ])

    def _daily_reminder_markup(self):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🎯 Chốt 10đ (230k)", callback_data="pts:10"),
                InlineKeyboardButton("🎯 Chốt 20đ (460k)", callback_data="pts:20"),
            ],
            [
                InlineKeyboardButton("🎯 Chốt 30đ (690k)", callback_data="pts:30"),
                InlineKeyboardButton("🎯 Chốt 50đ (1.150k)", callback_data="pts:50"),
            ],
            [
                InlineKeyboardButton("🔢 Nhập điểm khác", callback_data="menu:goiy"),
                InlineKeyboardButton("💰 Tình Trạng Ví", callback_data="menu:vi"),
            ],
        ])

    def _login_prompt_text(self) -> str:
        return (
            "🔒 <b>XSTK Lô Tô Lab · Hệ Thống Riêng Tư</b>\n\n"
            "Bấm <b>Đăng Nhập</b> bằng tài khoản do quản trị viên cấp để dùng ví &amp; lịch sử của bạn.\n"
            "📞 Liên hệ cấp tài khoản: Telegram @leminh0255 · Zalo <code>0898 258 951</code>"
        )

    async def _try_delete_sensitive_msg(self, update: Any) -> None:
        try:
            if update.effective_message:
                await update.effective_message.delete()
        except Exception:
            pass

    # ---------------- Lifecycle ----------------
    async def start(self) -> None:
        if not self.enabled:
            self.mode = "disabled"
            return
        try:
            from telegram import BotCommand
            from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

            builder = Application.builder().token(self.token)
            if self.webhook_base:
                builder = builder.updater(None)
            self.app = builder.build()

            self.app.add_handler(CommandHandler(["start", "menu", "help"], self._cmd_start))
            self.app.add_handler(CommandHandler("login", self._cmd_login))
            self.app.add_handler(CommandHandler("register", self._cmd_register))
            self.app.add_handler(CommandHandler("logout", self._cmd_logout))
            self.app.add_handler(CommandHandler("kq", self._cmd_kq))
            self.app.add_handler(CommandHandler(["goiy", "chia"], self._cmd_goiy))
            self.app.add_handler(CommandHandler("vi", self._cmd_vi))
            self.app.add_handler(CallbackQueryHandler(self._on_callback))
            self.app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self._on_text_input))

            await self.app.initialize()
            await self.app.start()

            try:
                me = await self.app.bot.get_me()
                if me and getattr(me, "username", None):
                    self.bot_username = str(me.username).strip().lstrip("@")
            except Exception:
                pass

            try:
                await self.app.bot.set_my_commands([
                    BotCommand("start", "Menu chính"),
                    BotCommand("kq", "Xem kết quả 27 giải mới nhất"),
                    BotCommand("goiy", "Gợi ý tối ưu theo số điểm trong ngày (VD: /goiy 30)"),
                    BotCommand("vi", "Xem tình trạng ví (lãi/lỗ/số ngày chơi)"),
                    BotCommand("logout", "Đăng xuất / đổi tài khoản"),
                ])
            except Exception:
                pass

            if self.webhook_base:
                wh_url = f"{self.webhook_base}/telegram/webhook/{self.webhook_secret}"
                await self.app.bot.set_webhook(
                    url=wh_url,
                    secret_token=self.webhook_secret,
                    drop_pending_updates=False,
                )
                self.mode = "webhook"
            else:
                await self.app.updater.start_polling(drop_pending_updates=True)
                self.mode = "polling"
            self.last_error = None
        except Exception as exc:
            self.last_error = str(exc)
            self.mode = "error"

    async def stop(self) -> None:
        if self.app is None:
            return
        try:
            if self.mode == "polling" and self.app.updater is not None:
                await self.app.updater.stop()
            await self.app.stop()
            await self.app.shutdown()
        except Exception:
            pass
        finally:
            self.app = None

    async def process_webhook_update(self, data: dict[str, Any]) -> None:
        if self.app is None:
            return
        from telegram import Update

        update = Update.de_json(data, self.app.bot)
        await self.app.process_update(update)

    # ---------------- Auto Refresh & 18:35 Push Notifications ----------------
    async def _auto_refresh_if_needed(self) -> list[dict[str, Any]]:
        """Silently refresh XSMB & auto-settle pending bets when after 18:30 VN and today is missing."""
        now_vn = datetime.now(VN_TZ)
        today_str = now_vn.strftime("%Y-%m-%d")
        last_date = self.ctx.draws[-1]["date"] if self.ctx.draws else ""
        if last_date < today_str and ((now_vn.hour > 18) or (now_vn.hour == 18 and now_vn.minute >= 30)):
            _, events = await asyncio.to_thread(self.ctx.refresh_data_with_events, True)
            if events:
                self.ctx.drive.backup_async()
                await self.notify_settled_events(events, latest_draw=None)
            return events
        return []

    async def notify_settled_events(
        self,
        settled_events: list[dict[str, Any]],
        latest_draw: dict[str, Any] | None = None,
    ) -> None:
        """Auto-push 18:35 settlement results & updated wallet to logged-in Telegram users."""
        if self.app is None:
            return
        notified_tg_ids: set[int] = set()
        for ev in settled_events:
            tg_ids = ev.get("telegram_ids") or ([ev["telegram_id"]] if ev.get("telegram_id") else [])
            if not tg_ids:
                continue
            is_win = ev["net_pnl"] > 0
            title = "🎉 <b>TRÚNG THƯỞNG · CÓ LÃI!</b>" if is_win else "📉 <b>KẾT QUẢ VÉ HÔM NAY</b>"
            items_line = ", ".join(
                f"<b>{it['label']}</b>({it['points']}đ·x{it['hits']})"
                if it["hits"] > 0
                else f"{it['label']}({it['points']}đ)"
                for it in ev["items"]
            )
            msg = (
                f"{title} · <b>{ev['player_name']}</b>\n"
                f"📅 Kỳ <code>{ev['draw_date']}</code>: {items_line}\n"
                f"💸 Bỏ <code>{_fmt_k(ev['total_stake'])}</code> → Ăn <code>{_fmt_k(ev['total_payout'])}</code>\n"
                f"📊 Lãi/Lỗ: <b>{_fmt_signed_k(ev['net_pnl'])}</b> · 💰 Ví: <b>{_fmt_k(ev['balance_after'])}</b>"
            )
            for tg_id in tg_ids:
                notified_tg_ids.add(int(tg_id))
                try:
                    await self.app.bot.send_message(
                        chat_id=int(tg_id),
                        text=msg,
                        parse_mode="HTML",
                        reply_markup=self._main_menu_markup(),
                    )
                except Exception:
                    pass

        if latest_draw:
            board_text = format_draw_board_text(latest_draw)
            for sess in self.ctx.db.list_telegram_sessions():
                tg_id = int(sess["telegram_id"])
                if tg_id in notified_tg_ids:
                    continue
                try:
                    await self.app.bot.send_message(
                        chat_id=tg_id,
                        text=board_text,
                        parse_mode="HTML",
                        reply_markup=self._main_menu_markup(),
                    )
                except Exception:
                    pass

    def has_pending_daily_suggestion_recipients(self, target_date: str) -> bool:
        """Return True if at least one active logged-in Telegram user still needs today's 16:30 push."""
        for sess in self.ctx.db.list_telegram_sessions():
            tg_id = int(sess["telegram_id"])
            if not self._is_allowed(tg_id):
                continue
            if not self.ctx.db.has_bot_push_sent(DAILY_SUGGESTION_PUSH_TYPE, target_date, tg_id):
                return True
        return False

    def build_daily_suggestion_message(
        self,
        target_date: str,
        player_name: str | None = None,
        live_balance: int | None = None,
        pending_count: int = 0,
    ) -> str:
        """Build the 16:30 pre-draw suggestion message with top numbers & optimal hit/profit sets."""
        rec = recommend_numbers(self.ctx.draws, count=5, method="composite")
        items = rec.get("items", [])
        plan_res = build_daily_budget_plan(self.ctx.draws, daily_points=30, method="composite")
        plans_by_id = {p["id"]: p for p in plan_res.get("plans", [])}
        last_date = self.ctx.draws[-1]["date"] if self.ctx.draws else "—"

        lines = [
            f"⏰ <b>NHẮC CHƠI {DAILY_SUGGESTION_HOUR:02d}:{DAILY_SUGGESTION_MINUTE:02d} · GỢI Ý PHIÊN {target_date}</b>",
            "<i>Còn 2 tiếng nữa đến giờ mở thưởng 18:30!</i>\n",
            f"🔥 <b>Top {len(items)} số nổi bật · {rec.get('method_label', 'Tổng hợp')}:</b>",
        ]
        for it in items:
            lines.append(f"{it['rank']}. <b>{it['label']}</b> · {it['reason']}")

        p_3_1 = plans_by_id.get("daily_3_plus_1")
        p_even_3 = plans_by_id.get("daily_even_3")
        if p_3_1 or p_even_3:
            lines.append("\n🎯 <b>Bộ số có tỷ lệ trúng &amp; lãi cao nhất phiên hôm nay:</b>")
            if p_3_1 and len(p_3_1.get("picks", [])) >= 4:
                anchors = ", ".join(f"<b>{pk['label']}</b>" for pk in p_3_1["picks"][:3])
                hedge = p_3_1["picks"][3]["label"]
                lines.append(
                    f"• <b>3 số chính + 1 phụ:</b> {anchors} + phụ <b>{hedge}</b>\n"
                    f"  → Tỷ lệ có số về: <b>{p_3_1['prob_any_hit_pct']}%</b> · Tỷ lệ ngày LÃI: <b>{p_3_1['prob_profit_pct']}%</b>"
                )
            if p_even_3 and len(p_even_3.get("picks", [])) >= 3:
                top3 = ", ".join(f"<b>{pk['label']}</b>" for pk in p_even_3["picks"][:3])
                lines.append(
                    f"• <b>3 số đồng điểm:</b> {top3}\n"
                    f"  → Tỷ lệ có số về &amp; LÃI: <b>{p_even_3['prob_profit_pct']}%</b>"
                )

        if player_name is not None and live_balance is not None:
            safe_name = html.escape(str(player_name))
            ticket_note = (
                f"✅ <i>Đã có {pending_count} vé chờ kỳ hôm nay</i>"
                if pending_count > 0
                else "⏳ <i>Chưa chốt vé kỳ hôm nay</i>"
            )
            lines.append(f"\n💰 Ví <b>{safe_name}</b>: <b>{_fmt_k(live_balance)}</b> · {ticket_note}")

        lines.append(
            f"📅 Dữ liệu đến <code>{last_date}</code> ({rec.get('window_days', 0)} ngày) · "
            "Bấm nhanh số điểm bên dưới để chốt vé 1 chạm:"
        )
        return "\n".join(lines)

    async def push_daily_suggestions(self, target_date: str, force: bool = False) -> int:
        """Auto-push the 16:30 daily number suggestions to every logged-in Telegram user (once/day)."""
        if self.app is None or not self.ctx.draws:
            return 0
        sessions = self.ctx.db.list_telegram_sessions()
        if not sessions:
            return 0

        sent_count = 0
        markup = self._daily_reminder_markup()
        for sess in sessions:
            tg_id = int(sess["telegram_id"])
            if not self._is_allowed(tg_id):
                continue
            if not force and self.ctx.db.has_bot_push_sent(DAILY_SUGGESTION_PUSH_TYPE, target_date, tg_id):
                continue
            player_id = int(sess["player_id"])
            pending_cnt = self.ctx.db.count_pending_live_bets_for_date(player_id, target_date)
            text = self.build_daily_suggestion_message(
                target_date=target_date,
                player_name=sess.get("name"),
                live_balance=sess.get("live_balance"),
                pending_count=pending_cnt,
            )
            try:
                await self.app.bot.send_message(
                    chat_id=tg_id,
                    text=text,
                    parse_mode="HTML",
                    reply_markup=markup,
                )
                self.ctx.db.record_bot_push_sent(DAILY_SUGGESTION_PUSH_TYPE, target_date, tg_id)
                sent_count += 1
            except Exception:
                pass
        return sent_count

    # ---------------- Auth Guard & Dashboard ----------------
    async def _guard(self, update: Any) -> dict[str, Any] | None:
        user = update.effective_user
        if user is None or not self._is_allowed(user.id):
            if update.effective_message:
                await update.effective_message.reply_text("⛔ Bot này đang ở chế độ riêng tư.")
            return None
        player = self.ctx.db.get_telegram_session_player(user.id)
        if not player:
            if update.effective_message:
                await update.effective_message.reply_text(
                    self._login_prompt_text(),
                    parse_mode="HTML",
                    reply_markup=self._auth_menu_markup(),
                )
            return None
        return player

    async def _send_dashboard(self, chat_id: int, player: dict[str, Any], banner: str = "") -> None:
        fin = self.ctx.db.get_financial_summary(player["id"], mode="live")
        last_date = self.ctx.draws[-1]["date"] if self.ctx.draws else "—"
        pending_str = f" · Đang chờ: <code>{_fmt_k(fin['pending_stake'])}</code>" if fin["pending_stake"] else ""
        text = (
            (f"{banner}\n\n" if banner else "")
            + f"👤 <b>{player['name']}</b> · 💰 Ví: <b>{_fmt_k(fin['current_balance'])}</b>{pending_str}\n"
            f"📊 Lãi/Lỗ: <b>{_fmt_signed_k(fin['net_pnl'])}</b> ({fin['roi_pct']:+.1f}%) · Đã chơi: <b>{fin['days_bet']} ngày</b>\n"
            f"📅 KQXS mới nhất: <code>{last_date}</code>\n"
            f"⏰ Tự động: Gợi ý số <b>{DAILY_SUGGESTION_HOUR:02d}:{DAILY_SUGGESTION_MINUTE:02d}</b> · Cập nhật KQ &amp; trả thưởng <b>18:35</b>"
        )
        await self.app.bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode="HTML",
            reply_markup=self._main_menu_markup(),
        )

    # ---------------- Auth Handlers ----------------
    async def _cmd_start(self, update: Any, _context: Any) -> None:
        if update.effective_user:
            self._flows.pop(update.effective_user.id, None)
        player = await self._guard(update)
        if not player:
            return
        await self._auto_refresh_if_needed()
        player = self.ctx.db.get_player(player["id"]) or player
        await self._send_dashboard(update.effective_chat.id, player)

    async def _cmd_login(self, update: Any, context: Any) -> None:
        user = update.effective_user
        chat_id = update.effective_chat.id
        if user is None or not self._is_allowed(user.id):
            return
        args = context.args or []
        await self._try_delete_sensitive_msg(update)
        if len(args) < 2:
            self._flows[user.id] = {"action": "login", "step": "username"}
            await self.app.bot.send_message(
                chat_id=chat_id,
                text="👤 Nhập <b>tên tài khoản</b> của bạn:",
                parse_mode="HTML",
                reply_markup=self._auth_cancel_markup(),
            )
            return
        try:
            player = self.ctx.db.login_telegram_session(user.id, " ".join(args[:-1]), args[-1])
            self.ctx.drive.backup_async()
            await self._send_dashboard(chat_id, player, banner="✅ <b>Đăng nhập thành công!</b>")
        except Exception as exc:
            await self.app.bot.send_message(chat_id=chat_id, text=f"⚠️ {exc}", reply_markup=self._auth_menu_markup())

    async def _cmd_register(self, update: Any, context: Any) -> None:
        user = update.effective_user
        chat_id = update.effective_chat.id
        if user is None or not self._is_allowed(user.id):
            return
        await self._try_delete_sensitive_msg(update)
        await self.app.bot.send_message(
            chat_id=chat_id,
            text=(
                "⛔ <b>Hệ thống không mở tự đăng ký.</b>\n"
                "Vui lòng liên hệ quản trị viên (Telegram @leminh0255 hoặc Zalo <code>0898 258 951</code>) "
                "để được cấp tài khoản, sau đó bấm <b>Đăng Nhập</b>."
            ),
            parse_mode="HTML",
            reply_markup=self._auth_menu_markup(),
        )

    async def _cmd_logout(self, update: Any, _context: Any) -> None:
        user = update.effective_user
        if user is None:
            return
        self._flows.pop(user.id, None)
        self.ctx.db.logout_telegram_session(user.id)
        for k in [k for k in self._pending_proposals if k[0] == user.id]:
            self._pending_proposals.pop(k, None)
        self.ctx.drive.backup_async()
        await update.effective_message.reply_text(
            "🚪 <b>Đã đăng xuất!</b>\n\n" + self._login_prompt_text(),
            parse_mode="HTML",
            reply_markup=self._auth_menu_markup(),
        )

    # ---------------- 3 Core Feature Views ----------------
    async def _cmd_kq(self, update: Any, _context: Any) -> None:
        if not await self._guard(update):
            return
        await self._send_latest_draw(update.effective_message)

    async def _send_latest_draw(self, target_msg: Any) -> None:
        await self._auto_refresh_if_needed()
        if not self.ctx.draws:
            await target_msg.reply_text("Chưa có dữ liệu KQXS.", reply_markup=self._main_menu_markup())
            return
        draw = self.ctx.draws[-1]
        text = (
            format_draw_board_text(draw)
            + f"\n🎯 Kỳ đặt cược tiếp theo: <b>{self.ctx.next_live_date()}</b>"
        )
        await target_msg.reply_text(text, parse_mode="HTML", reply_markup=self._main_menu_markup())

    async def _cmd_goiy(self, update: Any, context: Any) -> None:
        player = await self._guard(update)
        if not player:
            return
        args = context.args or []
        if args and args[0].isdigit():
            pts = max(1, min(5000, int(args[0])))
            await self._send_daily_plan(update.effective_message, update.effective_user.id, pts)
        else:
            await self._ask_daily_points(update.effective_message, update.effective_user.id, player)

    async def _ask_daily_points(self, target_msg: Any, tg_id: int, player: dict[str, Any]) -> None:
        self._flows[tg_id] = {"action": "pick_points"}
        max_pts = int(player["live_balance"]) // COST_PER_POINT
        await target_msg.reply_text(
            f"🎯 <b>Hôm nay bạn muốn đánh bao nhiêu điểm?</b>\n"
            f"💰 Ví hiện có: <b>{_fmt_k(player['live_balance'])}</b> (tối đa ~<code>{max_pts}đ</code>)\n\n"
            "Bấm nút chọn nhanh bên dưới hoặc <b>gõ thẳng số điểm</b> (VD: <code>15</code>):",
            parse_mode="HTML",
            reply_markup=self._points_picker_markup(),
        )

    async def _send_daily_plan(
        self,
        target_msg: Any,
        tg_id: int,
        pts: int,
        method: str = "composite",
    ) -> None:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        self._flows.pop(tg_id, None)
        await self._auto_refresh_if_needed()
        method_names = {
            "composite": "Tổng hợp (14 ngày + 500 ngày)",
            "recent_14": "Về nhiều 14 ngày gần đây",
            "lo_gan": "Lâu chưa về nhất",
            "random": "Ngẫu nhiên mới",
        }
        res = build_daily_budget_plan(self.ctx.draws, daily_points=pts, method=method)
        lines = [
            f"🎯 <b>PHƯƠNG ÁN TỐI ƯU CHO {res['daily_points']} ĐIỂM ({res['daily_stake_k']})</b>",
            f"📅 Kỳ quay: <b>{self.ctx.next_live_date()}</b> · Kiểu số: <i>{method_names.get(method, method)}</i>\n",
        ]
        kb_rows = []
        for idx, p in enumerate(res["plans"]):
            picks_str = ", ".join(
                f"<b>{pk['label']}</b>({pk['points']}đ{'·phụ' if pk['role']=='hedge' else ''})"
                for pk in p["picks"]
            )
            star = " ⭐" if p["recommended"] else ""
            lines.append(
                f"<b>{idx+1}. {p['title']}{star}</b>\n"
                f"   • Số: {picks_str}\n"
                f"   • Tỷ lệ LÃI: <b>{p['prob_profit_pct']}%</b> · Có số về: <b>{p['prob_any_hit_pct']}%</b>\n"
            )
            key = f"dp_{idx}"
            self._pending_proposals[(tg_id, key)] = {
                "bets": [{"number": pk["number"], "points": pk["points"]} for pk in p["picks"]],
                "tag": p["id"],
                "title": p["title"],
            }
            kb_rows.append([
                InlineKeyboardButton(
                    f"⚡ Chốt PA {idx+1}: {p['title']} ({res['daily_stake_k']})",
                    callback_data=f"apply:{key}",
                )
            ])
        # Plain-Vietnamese 1-tap number refresh row (zero lottery slang!)
        kb_rows.append([
            InlineKeyboardButton("🔥 Nhiều 14 ngày", callback_data=f"ptsm:{pts}:recent_14"),
            InlineKeyboardButton("⏳ Lâu chưa về", callback_data=f"ptsm:{pts}:lo_gan"),
            InlineKeyboardButton("🎲 Đổi ngẫu nhiên", callback_data=f"ptsm:{pts}:random"),
        ])
        kb_rows.append([
            InlineKeyboardButton("🔁 Chọn số điểm khác", callback_data="menu:goiy"),
            InlineKeyboardButton("🏠 Menu chính", callback_data="menu:home"),
        ])
        await target_msg.reply_text(
            "\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb_rows)
        )

    async def _cmd_vi(self, update: Any, _context: Any) -> None:
        player = await self._guard(update)
        if not player:
            return
        await self._send_wallet(update.effective_message, player)

    async def _send_wallet(self, target_msg: Any, player: dict[str, Any]) -> None:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        await self._auto_refresh_if_needed()
        player = self.ctx.db.get_player(player["id"]) or player
        fin = self.ctx.db.get_financial_summary(player["id"], mode="live")
        lines = [
            f"💰 <b>TÌNH TRẠNG VÍ · {player['name']}</b>",
            f"• Tiền hiện có: <b>{_fmt_k(fin['current_balance'])}</b>"
            + (f" (đang chờ quay: <code>{_fmt_k(fin['pending_stake'])}</code>)" if fin["pending_stake"] else ""),
            f"• Vốn ban đầu: <code>{_fmt_k(fin['initial_balance'])}</code>",
            f"• Lãi / Lỗ: <b>{_fmt_signed_k(fin['net_pnl'])}</b> ({fin['roi_pct']:+.1f}%)",
            f"• Số ngày đã chơi: <b>{fin['days_bet']} ngày</b> (có lãi: <b>{fin['winning_days']}</b> ngày)",
        ]
        kb_rows = []
        pending = fin["pending_bets"]
        if pending:
            lines.append("\n<b>🎫 Vé đang chờ mở thưởng:</b>")
            for b in pending:
                nums = ", ".join(f"{it['label']}({it['points']}đ)" for it in b["items"])
                lines.append(f"• Kỳ <code>{b['draw_date']}</code>: {nums} (<b>{_fmt_k(b['total_stake'])}</b>)")
                kb_rows.append([
                    InlineKeyboardButton(
                        f"❌ Hủy vé #{b['id']} (hoàn {_fmt_k(b['total_stake'])})",
                        callback_data=f"cancel:{b['id']}",
                    )
                ])

        hist = fin["history"][:5]
        if hist:
            lines.append("\n<b>📜 5 ngày gần nhất:</b>")
            for h in hist:
                icon = "🟢" if h["net_pnl"] > 0 else "🔴"
                lines.append(
                    f"{icon} <code>{h['draw_date']}</code> · Cược {_fmt_k(h['total_stake'])} → <b>{_fmt_signed_k(h['net_pnl'])}</b>"
                )

        kb_rows.append([
            InlineKeyboardButton("🎯 Gợi Ý Theo Điểm", callback_data="menu:goiy"),
            InlineKeyboardButton("🏠 Menu chính", callback_data="menu:home"),
        ])
        await target_msg.reply_text(
            "\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb_rows)
        )

    async def _place_bet_and_reply(
        self,
        target_msg: Any,
        player: dict[str, Any],
        bets: list[dict[str, int]],
        tag: str,
    ) -> None:
        draw_date = self.ctx.next_live_date()
        try:
            bet = self.ctx.db.place_live_bet(
                player_id=player["id"],
                draw_date=draw_date,
                bets=bets,
                draws_by_date=self.ctx.draws_by_date,
                strategy_tag=tag,
            )
            self.ctx.drive.backup_async()
            updated = self.ctx.db.get_player(player["id"])
            nums_txt = ", ".join(f"<b>{it['label']}</b>({it['points']}đ)" for it in bet["items"])
            await target_msg.reply_text(
                f"✅ <b>ĐÃ CHỐT VÉ #{bet['id']} · KỲ {draw_date}</b>\n"
                f"🎯 Số: {nums_txt}\n"
                f"💸 Đã trừ ví: <b>-{_fmt_k(bet['total_stake'])}</b> ({bet['total_points']}đ)\n"
                f"💰 Ví còn lại: <b>{_fmt_k(updated['live_balance'])}</b>\n"
                f"⏰ Tự động đối chiếu &amp; cộng tiền thắng vào ví sau 18:35!",
                parse_mode="HTML",
                reply_markup=self._main_menu_markup(),
            )
        except Exception as exc:
            await target_msg.reply_text(f"⚠️ Không chốt được vé: {exc}", reply_markup=self._main_menu_markup())

    # ---------------- Text & Callback Flows ----------------
    async def _on_text_input(self, update: Any, _context: Any) -> None:
        user = update.effective_user
        msg = update.effective_message
        if user is None or msg is None or not self._is_allowed(user.id):
            return

        text = (msg.text or "").strip()
        chat_id = update.effective_chat.id
        flow = self._flows.get(user.id)

        if not flow:
            player = self.ctx.db.get_telegram_session_player(user.id)
            if not player:
                await msg.reply_text(
                    self._login_prompt_text(),
                    parse_mode="HTML",
                    reply_markup=self._auth_menu_markup(),
                )
            elif text.isdigit():
                # Logged-in user typed a plain number -> treat directly as daily points!
                pts = max(1, min(5000, int(text)))
                await self._send_daily_plan(msg, user.id, pts)
            else:
                await self._send_dashboard(chat_id, player)
            return

        action = flow.get("action")
        step = flow.get("step")

        if action == "pick_points":
            digits = re.sub(r"[^\d]", "", text)
            if not digits or int(digits) < 1 or int(digits) > 5000:
                await msg.reply_text(
                    "⚠️ Nhập số điểm hợp lệ từ <code>1</code> đến <code>5000</code> (VD: <code>25</code>):",
                    parse_mode="HTML",
                    reply_markup=self._points_picker_markup(),
                )
                return
            await self._send_daily_plan(msg, user.id, int(digits))
            return

        if action == "login":
            if step == "username":
                flow["username"] = text
                flow["step"] = "password"
                await msg.reply_text(
                    f"🔑 Nhập <b>mật khẩu</b> cho <b>{text}</b>:\n<i>(Tin nhắn mật khẩu sẽ tự xóa ngay)</i>",
                    parse_mode="HTML",
                    reply_markup=self._auth_cancel_markup(),
                )
                return
            if step == "password":
                await self._try_delete_sensitive_msg(update)
                self._flows.pop(user.id, None)
                try:
                    player = self.ctx.db.login_telegram_session(user.id, flow["username"], text)
                    self.ctx.drive.backup_async()
                    await self._send_dashboard(chat_id, player, banner="✅ <b>Đăng nhập thành công!</b>")
                except Exception as exc:
                    await self.app.bot.send_message(
                        chat_id=chat_id, text=f"⚠️ {exc}", reply_markup=self._auth_menu_markup()
                    )
                return

        if action == "register":
            if step == "username":
                if len(text) < 1 or len(text) > 32:
                    await msg.reply_text("Tên tài khoản phải từ 1–32 ký tự:", reply_markup=self._auth_cancel_markup())
                    return
                flow["username"] = text
                flow["step"] = "password"
                await msg.reply_text(
                    f"🔑 Tạo <b>mật khẩu</b> cho <b>{text}</b> (tối thiểu 3 ký tự):",
                    parse_mode="HTML",
                    reply_markup=self._auth_cancel_markup(),
                )
                return
            if step == "password":
                await self._try_delete_sensitive_msg(update)
                if len(text) < 3:
                    await self.app.bot.send_message(
                        chat_id=chat_id,
                        text="⚠️ Mật khẩu phải có ít nhất 3 ký tự. Nhập lại:",
                        reply_markup=self._auth_cancel_markup(),
                    )
                    return
                flow["password"] = text
                flow["step"] = "capital"
                await self.app.bot.send_message(
                    chat_id=chat_id,
                    text=f"💰 Chọn <b>vốn ban đầu</b> cho <b>{flow['username']}</b> (hoặc gõ số <code>k</code>):",
                    parse_mode="HTML",
                    reply_markup=self._register_capital_markup(),
                )
                return
            if step == "capital":
                digits = re.sub(r"[^\d]", "", text)
                if not digits or int(digits) < 230:
                    await msg.reply_text(
                        "⚠️ Vốn tối thiểu là <code>230</code> (230k). Chọn nút hoặc gõ số <code>k</code>:",
                        parse_mode="HTML",
                        reply_markup=self._register_capital_markup(),
                    )
                    return
                await self._finish_register_flow(chat_id, user.id, int(digits) * 1000)

    async def _finish_register_flow(self, chat_id: int, tg_id: int, initial_balance_vnd: int) -> None:
        flow = self._flows.pop(tg_id, None)
        if not flow or "username" not in flow or "password" not in flow:
            await self.app.bot.send_message(
                chat_id=chat_id, text="Phiên đăng ký đã hết hạn.", reply_markup=self._auth_menu_markup()
            )
            return
        try:
            player = self.ctx.db.create_player(
                name=flow["username"],
                initial_balance=initial_balance_vnd,
                password=flow["password"],
                allow_existing=False,
            )
            self.ctx.db.bind_telegram_session(tg_id, player["id"])
            self.ctx.drive.backup_async()
            await self._send_dashboard(chat_id, player, banner="🎉 <b>Đăng ký thành công!</b>")
        except Exception as exc:
            await self.app.bot.send_message(
                chat_id=chat_id, text=f"⚠️ {exc}", reply_markup=self._auth_menu_markup()
            )

    async def _on_callback(self, update: Any, _context: Any) -> None:
        q = update.callback_query
        await q.answer()
        user = update.effective_user
        if user is None or not self._is_allowed(user.id):
            return

        data = q.data or ""
        if data == "auth:login":
            self._flows[user.id] = {"action": "login", "step": "username"}
            await q.message.reply_text(
                "👤 Nhập <b>tên tài khoản</b> của bạn:",
                parse_mode="HTML",
                reply_markup=self._auth_cancel_markup(),
            )
            return
        if data == "auth:register":
            await q.message.reply_text(
                "⛔ <b>Hệ thống không mở tự đăng ký.</b>\n"
                "Vui lòng liên hệ quản trị viên (Telegram @leminh0255 hoặc Zalo <code>0898 258 951</code>) để được cấp tài khoản.",
                parse_mode="HTML",
                reply_markup=self._auth_menu_markup(),
            )
            return
        if data == "auth:cancel":
            self._flows.pop(user.id, None)
            await q.message.reply_text(
                self._login_prompt_text(), parse_mode="HTML", reply_markup=self._auth_menu_markup()
            )
            return
        if data.startswith("auth:cap:"):
            await self._finish_register_flow(q.message.chat_id, user.id, int(data.split(":")[2]) * 1000)
            return

        player = self.ctx.db.get_telegram_session_player(user.id)
        if not player:
            await q.message.reply_text(
                self._login_prompt_text(), parse_mode="HTML", reply_markup=self._auth_menu_markup()
            )
            return

        if data == "menu:logout":
            self._flows.pop(user.id, None)
            self.ctx.db.logout_telegram_session(user.id)
            for k in [k for k in self._pending_proposals if k[0] == user.id]:
                self._pending_proposals.pop(k, None)
            self.ctx.drive.backup_async()
            await q.message.reply_text(
                "🚪 <b>Đã đăng xuất!</b>\n\n" + self._login_prompt_text(),
                parse_mode="HTML",
                reply_markup=self._auth_menu_markup(),
            )
            return

        if data == "menu:home":
            self._flows.pop(user.id, None)
            await self._send_dashboard(q.message.chat_id, player)
        elif data == "menu:kq":
            self._flows.pop(user.id, None)
            await self._send_latest_draw(q.message)
        elif data == "menu:goiy":
            await self._ask_daily_points(q.message, user.id, player)
        elif data.startswith("pts:"):
            await self._send_daily_plan(q.message, user.id, int(data.split(":")[1]))
        elif data.startswith("ptsm:"):
            _, p_str, m_key = data.split(":", 2)
            await self._send_daily_plan(q.message, user.id, int(p_str), method=m_key)
        elif data == "menu:vi":
            self._flows.pop(user.id, None)
            await self._send_wallet(q.message, player)
        elif data.startswith("apply:"):
            key = data.split(":", 1)[1]
            prop = self._pending_proposals.get((user.id, key))
            if not prop:
                await q.message.reply_text("Phương án đã cũ, bấm 🎯 Gợi Ý Theo Điểm lại nhé.", reply_markup=self._main_menu_markup())
                return
            await self._place_bet_and_reply(q.message, player, prop["bets"], prop["tag"])
        elif data.startswith("cancel:"):
            bet_id = int(data.split(":")[1])
            try:
                res = self.ctx.db.cancel_live_bet(bet_id=bet_id, player_id=player["id"])
                self.ctx.drive.backup_async()
                await q.message.reply_text(
                    f"✅ Đã hủy vé <b>#{bet_id}</b> và hoàn <b>+{_fmt_k(res['refunded'])}</b> về ví.\n"
                    f"💰 Ví hiện có: <b>{_fmt_k(res['live_balance'])}</b>",
                    parse_mode="HTML",
                    reply_markup=self._main_menu_markup(),
                )
            except Exception as exc:
                await q.message.reply_text(f"⚠️ {exc}", reply_markup=self._main_menu_markup())

    def status(self) -> dict[str, Any]:
        uname = self.bot_username.strip().lstrip("@")
        return {
            "enabled": self.enabled,
            "mode": self.mode,
            "webhook_configured": bool(self.webhook_base),
            "username": uname or None,
            "bot_url": f"https://t.me/{uname}" if uname else None,
            "desktop_url": f"tg://resolve?domain={uname}" if uname else None,
            "daily_push_time": f"{DAILY_SUGGESTION_HOUR:02d}:{DAILY_SUGGESTION_MINUTE:02d}",
            "has_error": bool(self.last_error),
        }
