"""Interactive Telegram Bot for XSTK Lô Tô Lab with Username/Password Login Gate.

Users MUST authenticate via `/login <username> <password>` or `/register <username> <password> [vốn_k]`
before accessing any features. Once logged in, their Telegram session binds directly to that
exact Player account in SQLite (100% synced with Web App & Google Drive!).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
from typing import Any, TYPE_CHECKING

from .config import COST_PER_POINT, DEFAULT_INITIAL_BALANCE, PRIZE_LABELS
from .stats_engine import (
    _fmt_k,
    build_daily_budget_plan,
    build_strategy_advisor,
    recommend_numbers,
)

if TYPE_CHECKING:
    from .server import AppContext


def _fmt_signed_k(vnd: float | int) -> str:
    k = int(round(float(vnd) / 1000.0))
    if k == 0:
        return "0k"
    prefix = "+" if k > 0 else ""
    return prefix + f"{k:,}".replace(",", ".") + "k"


def parse_manual_bet_args(args: list[str], default_points: int = 10) -> list[dict[str, int]]:
    """Parse Telegram `/cuoc` arguments like `27:10 62:5` or `27 62 88`."""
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
    lines = [f"📊 <b>KẾT QUẢ 27 GIẢI XSMB · {draw['date']}</b>", "<pre>"]
    for tier, keys in PRIZE_LABELS:
        vals = "  ".join(draw["prizes"].get(k, "--") for k in keys)
        lines.append(f"{tier:<3}: {vals}")
    lines.append("</pre>")
    return "\n".join(lines)


class TelegramBotService:
    """Manages python-telegram-bot lifecycle (Webhook on Cloud or Polling locally)."""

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
        self.last_error: str | None = None
        self._pending_proposals: dict[tuple[int, str], dict[str, Any]] = {}
        # Interactive step-by-step login/register wizard state per Telegram user ID
        self._auth_flows: dict[int, dict[str, Any]] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def _is_allowed(self, user_id: int) -> bool:
        return (not self.allowed_ids) or (user_id in self.allowed_ids)

    def _auth_menu_markup(self):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🔑 Đăng Nhập", callback_data="auth:login"),
                InlineKeyboardButton("🆕 Đăng Ký Mới", callback_data="auth:register"),
            ]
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

    def _login_prompt_text(self) -> str:
        return (
            "👋 Chào mừng bạn đến với <b>XSTK Lô Tô Lab</b> (Luật 23 ăn 80)!\n\n"
            "🔒 Vui lòng <b>Đăng nhập</b> vào tài khoản đã có (đồng bộ 100% số dư &amp; lịch sử từ Web App) "
            "hoặc <b>Đăng ký mới</b> bằng 2 nút bên dưới:\n\n"
            "<i>Hoặc gõ nhanh:</i> <code>/login tên mật_khẩu</code> · <code>/register tên mật_khẩu [vốn_k]</code>"
        )

    def _main_menu_markup(self):
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton("📊 KQ Mới Nhất", callback_data="menu:kq"),
                InlineKeyboardButton("✨ Gợi Ý 5 Số", callback_data="menu:goiy:5"),
            ],
            [
                InlineKeyboardButton("🎯 Chia 30 Điểm", callback_data="menu:chia:30"),
                InlineKeyboardButton("🧠 Chiến Thuật", callback_data="menu:chienthuat"),
            ],
            [
                InlineKeyboardButton("💰 Ví & Lãi/Lỗ", callback_data="menu:vi"),
                InlineKeyboardButton("🎫 Vé Đang Chờ", callback_data="menu:ve"),
            ],
            [
                InlineKeyboardButton("🏆 Bảng Xếp Hạng", callback_data="menu:bxh"),
                InlineKeyboardButton("↻ Cập Nhật & Drive", callback_data="menu:sync"),
            ],
            [
                InlineKeyboardButton("🚪 Đăng Xuất / Đổi Tài Khoản", callback_data="menu:logout"),
            ],
        ])

    async def _try_delete_sensitive_msg(self, update: Any) -> None:
        """Delete user's /login or /register message so plaintext password isn't left in chat."""
        try:
            if update.effective_message:
                await update.effective_message.delete()
        except Exception:
            pass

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
            self.app.add_handler(CommandHandler("doimatkhau", self._cmd_change_password))
            self.app.add_handler(CommandHandler("kq", self._cmd_kq))
            self.app.add_handler(CommandHandler("goiy", self._cmd_goiy))
            self.app.add_handler(CommandHandler("chia", self._cmd_chia))
            self.app.add_handler(CommandHandler("chienthuat", self._cmd_chienthuat))
            self.app.add_handler(CommandHandler("cuoc", self._cmd_cuoc))
            self.app.add_handler(CommandHandler("ve", self._cmd_ve))
            self.app.add_handler(CommandHandler("vi", self._cmd_vi))
            self.app.add_handler(CommandHandler("bxh", self._cmd_bxh))
            self.app.add_handler(CommandHandler("sync", self._cmd_sync))
            self.app.add_handler(CommandHandler("reset", self._cmd_reset))
            self.app.add_handler(CallbackQueryHandler(self._on_callback))
            self.app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self._on_text_input))

            await self.app.initialize()
            await self.app.start()

            try:
                await self.app.bot.set_my_commands([
                    BotCommand("login", "Đăng nhập tài khoản (/login tên mật_khẩu)"),
                    BotCommand("register", "Đăng ký tài khoản mới (/register tên mk [vốn_k])"),
                    BotCommand("start", "Mở bảng điều khiển chính"),
                    BotCommand("kq", "Xem kết quả 27 giải XSMB mới nhất"),
                    BotCommand("goiy", "Gợi ý Top N số hôm nay (VD: /goiy 10)"),
                    BotCommand("chia", "Chia tối ưu X điểm/ngày (VD: /chia 30)"),
                    BotCommand("chienthuat", "Gợi ý chiến thuật theo mục tiêu & số ngày"),
                    BotCommand("cuoc", "Đặt cược nhanh (VD: /cuoc 27:10 62:5)"),
                    BotCommand("ve", "Xem hoặc hủy vé đang chờ mở thưởng"),
                    BotCommand("vi", "Xem số dư, lãi/lỗ & lịch sử gần nhất"),
                    BotCommand("bxh", "Bảng xếp hạng người chơi"),
                    BotCommand("sync", "Cập nhật KQXS mới nhất & backup Drive"),
                    BotCommand("doimatkhau", "Đổi mật khẩu (/doimatkhau mk_cũ mk_mới)"),
                    BotCommand("logout", "Đăng xuất / đổi tài khoản khác"),
                ])
            except Exception:
                pass

            if self.webhook_base:
                wh_url = f"{self.webhook_base}/telegram/webhook/{self.webhook_secret}"
                await self.app.bot.set_webhook(url=wh_url, drop_pending_updates=False)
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

    async def notify_settled_events(
        self,
        settled_events: list[dict[str, Any]],
        latest_draw: dict[str, Any] | None = None,
    ) -> None:
        """Push automated 18:35 settlement results to all logged-in Telegram users."""
        if self.app is None:
            return
        notified_tg_ids: set[int] = set()
        for ev in settled_events:
            tg_ids = ev.get("telegram_ids") or ([ev["telegram_id"]] if ev.get("telegram_id") else [])
            if not tg_ids:
                continue
            is_win = ev["net_pnl"] > 0
            header = "🎉 <b>CÓ LÃI HÔM NAY!</b>" if is_win else "📉 <b>KẾT QUẢ QUYẾT TOÁN HÔM NAY</b>"
            items_line = ", ".join(
                f"<b>{it['label']}</b>({it['points']}đ·x{it['hits']})"
                if it["hits"] > 0
                else f"{it['label']}({it['points']}đ)"
                for it in ev["items"]
            )
            msg = (
                f"{header} · <b>{ev['player_name']}</b>\n"
                f"📅 Kỳ quay: <b>{ev['draw_date']}</b>\n"
                f"🎯 Số đã đánh: {items_line}\n"
                f"💸 Bỏ ra: <code>{_fmt_k(ev['total_stake'])}</code> → Ăn: <code>{_fmt_k(ev['total_payout'])}</code>\n"
                f"📊 Lãi / Lỗ: <b>{_fmt_signed_k(ev['net_pnl'])}</b>\n"
                f"💰 Tiền hiện có: <b>{_fmt_k(ev['balance_after'])}</b>"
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
            board_text = (
                format_draw_board_text(latest_draw)
                + "\n\nBấm nút bên dưới để xem gợi ý cho kỳ tiếp theo:"
            )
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

    async def _send_dashboard(self, chat_id: int, player: dict[str, Any], prefix_banner: str = "") -> None:
        meta = self.ctx.meta()
        fin = self.ctx.db.get_financial_summary(player["id"], mode="live")
        drive_st = "Đã kết nối ✅" if self.ctx.drive.enabled else "Chưa bật"
        pending_line = (
            f"\n🎫 Đang có <b>{len(fin['pending_bets'])} vé</b> chờ mở thưởng ({_fmt_k(fin['pending_stake'])})"
            if fin["pending_bets"]
            else ""
        )
        text = (
            (f"{prefix_banner}\n\n" if prefix_banner else "")
            + f"👤 Tài khoản: <b>{player['name']}</b>\n"
            f"💰 Tiền hiện có: <b>{_fmt_k(fin['current_balance'])}</b> (vốn gốc {_fmt_k(fin['initial_balance'])})\n"
            f"📊 Tổng Lãi / Lỗ: <b>{_fmt_signed_k(fin['net_pnl'])}</b> ({fin['roi_pct']:+.2f}%) · Đã chơi <b>{fin['days_bet']} ngày</b>"
            f"{pending_line}\n"
            f"📅 KQXS mới nhất: <code>{meta['last_date']}</code> ({meta['count']} ngày) · ☁️ Drive: <i>{drive_st}</i>\n\n"
            "Chọn thao tác nhanh bên dưới hoặc dùng lệnh <code>/kq</code> · <code>/goiy 10</code> · <code>/chia 30</code> · <code>/cuoc 27:10</code>:"
        )
        await self.app.bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode="HTML",
            reply_markup=self._main_menu_markup(),
        )

    # ---------------- Auth Commands ----------------
    async def _cmd_start(self, update: Any, _context: Any) -> None:
        player = await self._guard(update)
        if not player:
            return
        await self._send_dashboard(update.effective_chat.id, player)

    async def _cmd_login(self, update: Any, context: Any) -> None:
        user = update.effective_user
        chat_id = update.effective_chat.id
        if user is None or not self._is_allowed(user.id):
            await update.effective_message.reply_text("⛔ Bot này đang ở chế độ riêng tư.")
            return

        args = context.args or []
        await self._try_delete_sensitive_msg(update)
        if len(args) < 2:
            await self.app.bot.send_message(
                chat_id=chat_id,
                text="Cú pháp đăng nhập: <code>/login tên_tài_khoản mật_khẩu</code>\nVD: <code>/login Ken 123456</code>",
                parse_mode="HTML",
            )
            return

        password = args[-1]
        username = " ".join(args[:-1]).strip()
        try:
            player = self.ctx.db.login_telegram_session(user.id, username, password)
            self.ctx.drive.backup_async()
            await self._send_dashboard(
                chat_id,
                player,
                prefix_banner=f"✅ <b>ĐĂNG NHẬP THÀNH CÔNG!</b> Chào mừng <b>{player['name']}</b> quay lại.",
            )
        except Exception as exc:
            await self.app.bot.send_message(
                chat_id=chat_id,
                text=f"⚠️ {exc}",
            )

    async def _cmd_register(self, update: Any, context: Any) -> None:
        user = update.effective_user
        chat_id = update.effective_chat.id
        if user is None or not self._is_allowed(user.id):
            await update.effective_message.reply_text("⛔ Bot này đang ở chế độ riêng tư.")
            return

        args = context.args or []
        await self._try_delete_sensitive_msg(update)
        if len(args) < 2:
            await self.app.bot.send_message(
                chat_id=chat_id,
                text=(
                    "Cú pháp đăng ký: <code>/register tên_tài_khoản mật_khẩu [vốn_k]</code>\n"
                    "VD: <code>/register Minh 123456 5000</code> (tạo tài khoản Minh vốn 5.000k)"
                ),
                parse_mode="HTML",
            )
            return

        init_bal = DEFAULT_INITIAL_BALANCE
        if len(args) >= 3 and args[-1].isdigit():
            init_bal = int(args[-1]) * 1000
            password = args[-2]
            username = " ".join(args[:-2]).strip()
        else:
            password = args[-1]
            username = " ".join(args[:-1]).strip()

        try:
            player = self.ctx.db.create_player(
                name=username,
                initial_balance=init_bal,
                password=password,
                allow_existing=False,
            )
            self.ctx.db.bind_telegram_session(user.id, player["id"])
            self.ctx.drive.backup_async()
            await self._send_dashboard(
                chat_id,
                player,
                prefix_banner=f"🎉 <b>ĐĂNG KÝ &amp; ĐĂNG NHẬP THÀNH CÔNG!</b> Tài khoản mới: <b>{player['name']}</b>",
            )
        except Exception as exc:
            await self.app.bot.send_message(chat_id=chat_id, text=f"⚠️ {exc}")

    async def _cmd_logout(self, update: Any, _context: Any) -> None:
        user = update.effective_user
        if user is None:
            return
        self._auth_flows.pop(user.id, None)
        self.ctx.db.logout_telegram_session(user.id)
        for k in [k for k in self._pending_proposals if k[0] == user.id]:
            self._pending_proposals.pop(k, None)
        self.ctx.drive.backup_async()
        await update.effective_message.reply_text(
            "🚪 <b>Đã đăng xuất!</b>\n\n" + self._login_prompt_text(),
            parse_mode="HTML",
            reply_markup=self._auth_menu_markup(),
        )

    async def _on_text_input(self, update: Any, _context: Any) -> None:
        """Handle interactive step-by-step Login / Register text replies."""
        user = update.effective_user
        msg = update.effective_message
        if user is None or msg is None or not self._is_allowed(user.id):
            return

        flow = self._auth_flows.get(user.id)
        if not flow:
            # If user is not logged in and types random text, politely show Login/Register buttons
            if not self.ctx.db.get_telegram_session_player(user.id):
                await msg.reply_text(
                    self._login_prompt_text(),
                    parse_mode="HTML",
                    reply_markup=self._auth_menu_markup(),
                )
            return

        text = (msg.text or "").strip()
        chat_id = update.effective_chat.id
        action = flow.get("action")
        step = flow.get("step")

        if action == "login":
            if step == "username":
                if not text:
                    await msg.reply_text("Tên tài khoản không được để trống. Nhập lại nhé:", reply_markup=self._auth_cancel_markup())
                    return
                flow["username"] = text
                flow["step"] = "password"
                await msg.reply_text(
                    f"🔑 Nhập <b>mật khẩu</b> cho tài khoản <b>{text}</b>:\n"
                    "<i>(Tin nhắn mật khẩu sẽ tự động được xóa ngay sau khi gửi)</i>",
                    parse_mode="HTML",
                    reply_markup=self._auth_cancel_markup(),
                )
                return
            if step == "password":
                await self._try_delete_sensitive_msg(update)
                self._auth_flows.pop(user.id, None)
                try:
                    player = self.ctx.db.login_telegram_session(user.id, flow["username"], text)
                    self.ctx.drive.backup_async()
                    await self._send_dashboard(
                        chat_id,
                        player,
                        prefix_banner=f"✅ <b>ĐĂNG NHẬP THÀNH CÔNG!</b> Chào mừng <b>{player['name']}</b>.",
                    )
                except Exception as exc:
                    await self.app.bot.send_message(
                        chat_id=chat_id,
                        text=f"⚠️ {exc}",
                        reply_markup=self._auth_menu_markup(),
                    )
                return

        if action == "register":
            if step == "username":
                if len(text) < 1 or len(text) > 32:
                    await msg.reply_text("Tên tài khoản phải từ 1–32 ký tự. Nhập lại nhé:", reply_markup=self._auth_cancel_markup())
                    return
                flow["username"] = text
                flow["step"] = "password"
                await msg.reply_text(
                    f"🔑 Tạo <b>mật khẩu</b> cho tài khoản <b>{text}</b> (tối thiểu 3 ký tự):\n"
                    "<i>(Tin nhắn mật khẩu sẽ tự động được xóa ngay sau khi gửi)</i>",
                    parse_mode="HTML",
                    reply_markup=self._auth_cancel_markup(),
                )
                return
            if step == "password":
                await self._try_delete_sensitive_msg(update)
                if len(text) < 3:
                    await self.app.bot.send_message(
                        chat_id=chat_id,
                        text="⚠️ Mật khẩu phải có ít nhất 3 ký tự. Hãy nhập lại mật khẩu:",
                        reply_markup=self._auth_cancel_markup(),
                    )
                    return
                flow["password"] = text
                flow["step"] = "capital"
                await self.app.bot.send_message(
                    chat_id=chat_id,
                    text=(
                        f"💰 Chọn <b>vốn ban đầu</b> cho tài khoản <b>{flow['username']}</b> "
                        "(hoặc gõ số <code>k</code> bất kỳ, VD: <code>1500</code> = 1.500k):"
                    ),
                    parse_mode="HTML",
                    reply_markup=self._register_capital_markup(),
                )
                return
            if step == "capital":
                digits = re.sub(r"[^\d]", "", text)
                if not digits or int(digits) < 230:
                    await msg.reply_text(
                        "⚠️ Vốn ban đầu tối thiểu là <code>230</code> (230k). Chọn nút hoặc gõ số <code>k</code>:",
                        parse_mode="HTML",
                        reply_markup=self._register_capital_markup(),
                    )
                    return
                await self._finish_register_flow(chat_id, user.id, int(digits) * 1000)

    async def _finish_register_flow(self, chat_id: int, tg_id: int, initial_balance_vnd: int) -> None:
        flow = self._auth_flows.pop(tg_id, None)
        if not flow or "username" not in flow or "password" not in flow:
            await self.app.bot.send_message(
                chat_id=chat_id,
                text="Phiên đăng ký đã hết hạn, bấm nút bên dưới để thử lại nhé.",
                reply_markup=self._auth_menu_markup(),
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
            await self._send_dashboard(
                chat_id,
                player,
                prefix_banner=f"🎉 <b>ĐĂNG KÝ &amp; ĐĂNG NHẬP THÀNH CÔNG!</b> Tài khoản mới: <b>{player['name']}</b>",
            )
        except Exception as exc:
            await self.app.bot.send_message(
                chat_id=chat_id,
                text=f"⚠️ {exc}",
                reply_markup=self._auth_menu_markup(),
            )

    async def _cmd_change_password(self, update: Any, context: Any) -> None:
        player = await self._guard(update)
        if not player:
            return
        chat_id = update.effective_chat.id
        args = context.args or []
        await self._try_delete_sensitive_msg(update)
        if len(args) != 2:
            await self.app.bot.send_message(
                chat_id=chat_id,
                text="Cú pháp: <code>/doimatkhau mật_khẩu_cũ mật_khẩu_mới</code>",
                parse_mode="HTML",
            )
            return
        try:
            self.ctx.db.set_player_password(
                player_id=player["id"],
                current_password=args[0],
                new_password=args[1],
            )
            self.ctx.drive.backup_async()
            await self.app.bot.send_message(
                chat_id=chat_id,
                text=f"✅ Đã đổi mật khẩu thành công cho tài khoản <b>{player['name']}</b>!",
                parse_mode="HTML",
            )
        except Exception as exc:
            await self.app.bot.send_message(chat_id=chat_id, text=f"⚠️ {exc}")

    # ---------------- Feature Commands (Protected by _guard) ----------------
    async def _cmd_kq(self, update: Any, _context: Any) -> None:
        if not await self._guard(update):
            return
        await self._send_latest_draw(update.effective_message)

    async def _send_latest_draw(self, target_msg: Any) -> None:
        if not self.ctx.draws:
            await target_msg.reply_text("Chưa có dữ liệu KQXS.")
            return
        draw = self.ctx.draws[-1]
        text = (
            format_draw_board_text(draw)
            + f"\n🎯 Kỳ đặt cược tiếp theo: <b>{self.ctx.next_live_date()}</b>"
        )
        await target_msg.reply_text(text, parse_mode="HTML", reply_markup=self._main_menu_markup())

    async def _cmd_goiy(self, update: Any, context: Any) -> None:
        if not await self._guard(update):
            return
        count = 5
        method = "composite"
        args = context.args or []
        if args and args[0].isdigit():
            count = max(1, min(30, int(args[0])))
        if len(args) >= 2:
            m_map = {"gan": "lo_gan", "roi": "lo_roi", "hot": "hot", "nhieu": "hot", "rand": "random"}
            method = m_map.get(args[1].lower(), "composite")
        await self._send_recommendations(update.effective_message, update.effective_user.id, count, method)

    async def _send_recommendations(self, target_msg: Any, tg_id: int, count: int, method: str) -> None:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        rec = recommend_numbers(self.ctx.draws, count=count, method=method)
        lines = [
            f"✨ <b>TOP {rec['count']} SỐ HÔM NAY ({rec['method_label']})</b>",
            f"📅 Cho kỳ quay: <b>{self.ctx.next_live_date()}</b>\n",
        ]
        for it in rec["items"]:
            lines.append(
                f"#{it['rank']} · <b><code>{it['label']}</code></b> ({it['est_hit_prob_pct']}%) — {it['reason']}"
            )

        nums = [it["number"] for it in rec["items"]]
        self._pending_proposals[(tg_id, "goiy")] = {"numbers": nums, "tag": rec["method"]}
        buttons = [
            [
                InlineKeyboardButton(f"⚡ Cược {count} số × 5đ ({_fmt_k(count*5*COST_PER_POINT)})", callback_data="bet_goiy:5"),
                InlineKeyboardButton(f"⚡ × 10đ ({_fmt_k(count*10*COST_PER_POINT)})", callback_data="bet_goiy:10"),
            ],
            [
                InlineKeyboardButton("🎯 Xem Chia 30đ", callback_data="menu:chia:30"),
                InlineKeyboardButton("🏠 Menu", callback_data="menu:home"),
            ],
        ]
        await target_msg.reply_text(
            "\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(buttons)
        )

    async def _cmd_chia(self, update: Any, context: Any) -> None:
        if not await self._guard(update):
            return
        pts = 30
        if context.args and context.args[0].isdigit():
            pts = max(1, min(5000, int(context.args[0])))
        await self._send_daily_plan(update.effective_message, update.effective_user.id, pts)

    async def _send_daily_plan(self, target_msg: Any, tg_id: int, pts: int) -> None:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        res = build_daily_budget_plan(self.ctx.draws, daily_points=pts, method="composite")
        lines = [
            f"🎯 <b>PHÂN BỔ TỐI ƯU {res['daily_points']} ĐIỂM ({res['daily_stake_k']}/ngày)</b>",
            f"📅 Kỳ quay: <b>{self.ctx.next_live_date()}</b>\n",
        ]
        kb_rows = []
        for idx, p in enumerate(res["plans"]):
            picks_str = ", ".join(
                f"<b>{pk['label']}</b>({pk['points']}đ{'·lót' if pk['role']=='hedge' else ''})"
                for pk in p["picks"]
            )
            lines.append(
                f"<b>{idx+1}. {p['title']}</b>\n"
                f"   Số: {picks_str}\n"
                f"   ✅ Cơ hội LÃI: <b>{p['prob_profit_pct']}%</b> · Có số về: <b>{p['prob_any_hit_pct']}%</b> · Trắng tay: {p['prob_wipeout_pct']}%\n"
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
        kb_rows.append([InlineKeyboardButton("🏠 Menu chính", callback_data="menu:home")])
        await target_msg.reply_text(
            "\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb_rows)
        )

    async def _cmd_chienthuat(self, update: Any, context: Any) -> None:
        player = await self._guard(update)
        if not player:
            return
        bal = int(player["live_balance"])
        target = int(bal * 1.5)
        days = 30
        if context.args:
            if context.args[0].isdigit():
                target = int(context.args[0]) * 1000
            if len(context.args) >= 2 and context.args[1].isdigit():
                days = max(1, min(365, int(context.args[1])))
        await self._send_strategy(update.effective_message, update.effective_user.id, bal, target, days)

    async def _send_strategy(self, target_msg: Any, tg_id: int, bal: int, target: int, days: int) -> None:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        res = build_strategy_advisor(
            self.ctx.draws, balance=bal, target_balance=target, horizon_days=days
        )
        f = res["feasibility"]
        lines = [
            f"🧠 <b>CHIẾN THUẬT: {_fmt_k(res['balance'])} → {_fmt_k(res['target_balance'])} ({res['horizon_days']} ngày)</b>",
            f"💡 <i>{f['note']}</i>\n",
        ]
        kb_rows = []
        for idx, s in enumerate(res["strategies"]):
            hz = s["horizon"]
            picks_str = ", ".join(f"<b>{pk['label']}</b>({pk['points']}đ)" for pk in s["picks"])
            avg_d = f"~{hz['avg_days_to_target']} ngày" if hz["avg_days_to_target"] else "Hiếm đạt"
            lines.append(
                f"<b>{idx+1}. {s['title']}</b>\n"
                f"   Hôm nay: {picks_str} ({_fmt_k(s['today_stake'])})\n"
                f"   🎯 Đạt đích {res['horizon_days']}d: <b>{hz['prob_reach_target_pct']}%</b> ({avg_d}) · Lãi hôm nay: {s['prob_profit_today_pct']}%\n"
            )
            key = f"st_{idx}"
            self._pending_proposals[(tg_id, key)] = {
                "bets": [{"number": pk["number"], "points": pk["points"]} for pk in s["picks"]],
                "tag": s["id"],
                "title": s["title"],
            }
            kb_rows.append([
                InlineKeyboardButton(
                    f"⚡ Áp dụng: {s['title']} ({_fmt_k(s['today_stake'])})",
                    callback_data=f"apply:{key}",
                )
            ])
        kb_rows.append([InlineKeyboardButton("🏠 Menu chính", callback_data="menu:home")])
        await target_msg.reply_text(
            "\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb_rows)
        )

    async def _cmd_cuoc(self, update: Any, context: Any) -> None:
        player = await self._guard(update)
        if not player:
            return
        bets = parse_manual_bet_args(context.args or [])
        if not bets:
            await update.effective_message.reply_text(
                "Cú pháp: <code>/cuoc 27:10 62:5</code> (số:điểm) hoặc <code>/cuoc 27 62</code> (mặc định 10đ/số).",
                parse_mode="HTML",
            )
            return
        await self._place_bet_and_reply(update.effective_message, player, bets, "manual")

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
                f"✅ <b>ĐÃ CHỐT VÉ #{bet['id']} ({player['name']}) · KỲ {draw_date}</b>\n"
                f"🎯 Số đánh: {nums_txt}\n"
                f"💸 Tổng tiền cược: <b>{_fmt_k(bet['total_stake'])}</b> ({bet['total_points']}đ)\n"
                f"💰 Tiền còn lại: <b>{_fmt_k(updated['live_balance'])}</b>\n"
                f"⏰ Tự động tính tiền sau 18:35 khi có KQXS!",
                parse_mode="HTML",
                reply_markup=self._main_menu_markup(),
            )
        except Exception as exc:
            await target_msg.reply_text(f"⚠️ Không chốt được vé: {exc}")

    async def _cmd_ve(self, update: Any, _context: Any) -> None:
        player = await self._guard(update)
        if not player:
            return
        await self._send_pending_bets(update.effective_message, player)

    async def _send_pending_bets(self, target_msg: Any, player: dict[str, Any]) -> None:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        fin = self.ctx.db.get_financial_summary(player["id"], mode="live")
        pending = fin["pending_bets"]
        if not pending:
            await target_msg.reply_text(
                f"🎫 Tài khoản <b>{player['name']}</b> chưa có vé nào đang chờ mở thưởng.",
                parse_mode="HTML",
                reply_markup=self._main_menu_markup(),
            )
            return
        lines = [f"🎫 <b>VÉ ĐANG CHỜ MỞ THƯỞNG · {player['name']}</b>\n"]
        kb = []
        for b in pending:
            nums = ", ".join(f"{it['label']}({it['points']}đ)" for it in b["items"])
            lines.append(
                f"• Vé <b>#{b['id']}</b> · Kỳ <code>{b['draw_date']}</code>: {nums} — <b>{_fmt_k(b['total_stake'])}</b>"
            )
            kb.append([InlineKeyboardButton(f"❌ Hủy vé #{b['id']} (hoàn {_fmt_k(b['total_stake'])})", callback_data=f"cancel:{b['id']}")])
        kb.append([InlineKeyboardButton("🏠 Menu chính", callback_data="menu:home")])
        await target_msg.reply_text("\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb))

    async def _cmd_vi(self, update: Any, _context: Any) -> None:
        player = await self._guard(update)
        if not player:
            return
        await self._send_wallet(update.effective_message, player)

    async def _send_wallet(self, target_msg: Any, player: dict[str, Any]) -> None:
        fin = self.ctx.db.get_financial_summary(player["id"], mode="live")
        lines = [
            f"💰 <b>SỔ TÀI CHÍNH · {player['name']}</b>",
            f"• Tiền hiện có: <b>{_fmt_k(fin['current_balance'])}</b>"
            + (f" (đang chờ quay: {_fmt_k(fin['pending_stake'])})" if fin["pending_stake"] else ""),
            f"• Vốn ban đầu: <code>{_fmt_k(fin['initial_balance'])}</code>",
            f"• Tổng Lãi / Lỗ: <b>{_fmt_signed_k(fin['net_pnl'])}</b> ({fin['roi_pct']:+.2f}%)",
            f"• Tổng đã cược: <code>{_fmt_k(fin['total_staked'])}</code> → Tổng ăn: <code>{_fmt_k(fin['total_returned'])}</code>",
            f"• Số ngày có lãi: <b>{fin['winning_days']}/{fin['days_bet']}</b> ({fin['win_day_rate_pct']}%)",
            f"• Tụt vốn sâu nhất: <code>-{fin['max_drawdown_pct']}%</code>",
        ]
        hist = fin["history"][:5]
        if hist:
            lines.append("\n<b>5 phiên gần nhất:</b>")
            for h in hist:
                icon = "🟢" if h["net_pnl"] > 0 else "🔴"
                lines.append(
                    f"{icon} <code>{h['draw_date']}</code> · Cược {_fmt_k(h['total_stake'])} → <b>{_fmt_signed_k(h['net_pnl'])}</b>"
                )
        await target_msg.reply_text("\n".join(lines), parse_mode="HTML", reply_markup=self._main_menu_markup())

    async def _cmd_bxh(self, update: Any, _context: Any) -> None:
        if not await self._guard(update):
            return
        await self._send_leaderboard(update.effective_message)

    async def _send_leaderboard(self, target_msg: Any) -> None:
        board = self.ctx.db.get_leaderboard(mode="live")
        lines = ["🏆 <b>BẢNG XẾP HẠNG NGƯỜI CHƠI</b>\n"]
        for i, row in enumerate(board[:15], start=1):
            medal = ["🥇", "🥈", "🥉"][i - 1] if i <= 3 else f"{i}."
            lines.append(
                f"{medal} <b>{row['name']}</b> · Ví: <code>{_fmt_k(row['current_balance'])}</code> · "
                f"Lãi/Lỗ: <b>{_fmt_signed_k(row['net_pnl'])}</b> ({row['days_bet']} ngày)"
            )
        await target_msg.reply_text("\n".join(lines), parse_mode="HTML", reply_markup=self._main_menu_markup())

    async def _cmd_sync(self, update: Any, _context: Any) -> None:
        if not await self._guard(update):
            return
        await self._run_manual_sync(update.effective_message)

    async def _run_manual_sync(self, target_msg: Any) -> None:
        meta, settled_events = await asyncio.to_thread(self.ctx.refresh_data_with_events, True)
        drive_res = await asyncio.to_thread(self.ctx.drive.backup_to_drive)
        if settled_events:
            await self.notify_settled_events(settled_events, latest_draw=None)
        drive_txt = (
            f"☁️ Google Drive: đã lưu {', '.join(drive_res['uploaded'])}"
            if drive_res.get("enabled") and not drive_res.get("error")
            else (f"☁️ Google Drive lỗi: {drive_res.get('error')}" if drive_res.get("error") else "☁️ Google Drive: chưa bật")
        )
        await target_msg.reply_text(
            f"↻ <b>ĐÃ CẬP NHẬT DỮ LIỆU</b>\n"
            f"• Kho XSMB: <b>{meta['count']} ngày</b> (mới nhất: <code>{meta['last_date']}</code>)\n"
            f"• Vé vừa tự động quyết toán: <b>{len(settled_events)}</b>\n"
            f"• {drive_txt}",
            parse_mode="HTML",
            reply_markup=self._main_menu_markup(),
        )

    async def _cmd_reset(self, update: Any, _context: Any) -> None:
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        player = await self._guard(update)
        if not player:
            return
        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("✅ Xác nhận Reset về 10.000k", callback_data="confirm_reset"),
                InlineKeyboardButton("Hủy", callback_data="menu:home"),
            ]
        ])
        await update.effective_message.reply_text(
            f"⚠️ Xóa toàn bộ lịch sử Live của <b>{player['name']}</b> và đặt lại ví về <b>10.000k</b>?",
            parse_mode="HTML",
            reply_markup=kb,
        )

    async def _on_callback(self, update: Any, _context: Any) -> None:
        q = update.callback_query
        await q.answer()
        user = update.effective_user
        if user is None or not self._is_allowed(user.id):
            return

        data = q.data or ""

        # Handle unauthenticated Login / Register wizard buttons first
        if data == "auth:login":
            self._auth_flows[user.id] = {"action": "login", "step": "username"}
            await q.message.reply_text(
                "👤 <b>ĐĂNG NHẬP</b>\nNhập <b>tên tài khoản</b> của bạn (VD: <code>Ken</code>):",
                parse_mode="HTML",
                reply_markup=self._auth_cancel_markup(),
            )
            return
        if data == "auth:register":
            self._auth_flows[user.id] = {"action": "register", "step": "username"}
            await q.message.reply_text(
                "🆕 <b>ĐĂNG KÝ TÀI KHOẢN MỚI</b>\nNhập <b>tên tài khoản</b> bạn muốn đặt (VD: <code>Minh</code>):",
                parse_mode="HTML",
                reply_markup=self._auth_cancel_markup(),
            )
            return
        if data == "auth:cancel":
            self._auth_flows.pop(user.id, None)
            await q.message.reply_text(
                self._login_prompt_text(),
                parse_mode="HTML",
                reply_markup=self._auth_menu_markup(),
            )
            return
        if data.startswith("auth:cap:"):
            cap_k = int(data.split(":")[2])
            await self._finish_register_flow(q.message.chat_id, user.id, cap_k * 1000)
            return

        player = self.ctx.db.get_telegram_session_player(user.id)
        if not player:
            await q.message.reply_text(
                self._login_prompt_text(),
                parse_mode="HTML",
                reply_markup=self._auth_menu_markup(),
            )
            return

        if data == "menu:logout":
            self._auth_flows.pop(user.id, None)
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
            await self._send_dashboard(q.message.chat_id, player)
        elif data == "menu:kq":
            await self._send_latest_draw(q.message)
        elif data.startswith("menu:goiy:"):
            n = int(data.split(":")[2])
            await self._send_recommendations(q.message, user.id, n, "composite")
        elif data.startswith("menu:chia:"):
            pts = int(data.split(":")[2])
            await self._send_daily_plan(q.message, user.id, pts)
        elif data == "menu:chienthuat":
            bal = int(player["live_balance"])
            await self._send_strategy(q.message, user.id, bal, int(bal * 1.5), 30)
        elif data == "menu:vi":
            await self._send_wallet(q.message, player)
        elif data == "menu:ve":
            await self._send_pending_bets(q.message, player)
        elif data == "menu:bxh":
            await self._send_leaderboard(q.message)
        elif data == "menu:sync":
            await self._run_manual_sync(q.message)
        elif data.startswith("bet_goiy:"):
            pts_each = int(data.split(":")[1])
            prop = self._pending_proposals.get((user.id, "goiy"))
            if not prop:
                await q.message.reply_text("Gợi ý đã cũ, vui lòng bấm /goiy lại nhé.")
                return
            bets = [{"number": n, "points": pts_each} for n in prop["numbers"]]
            await self._place_bet_and_reply(q.message, player, bets, prop["tag"])
        elif data.startswith("apply:"):
            key = data.split(":", 1)[1]
            prop = self._pending_proposals.get((user.id, key))
            if not prop:
                await q.message.reply_text("Phương án đã cũ, vui lòng gọi lại /chia hoặc /chienthuat nhé.")
                return
            await self._place_bet_and_reply(q.message, player, prop["bets"], prop["tag"])
        elif data.startswith("cancel:"):
            bet_id = int(data.split(":")[1])
            try:
                res = self.ctx.db.cancel_live_bet(bet_id=bet_id, player_id=player["id"])
                self.ctx.drive.backup_async()
                await q.message.reply_text(
                    f"✅ Đã hủy vé <b>#{bet_id}</b> và hoàn <b>{_fmt_k(res['refunded'])}</b>.\n"
                    f"💰 Số dư hiện tại: <b>{_fmt_k(res['live_balance'])}</b>",
                    parse_mode="HTML",
                    reply_markup=self._main_menu_markup(),
                )
            except Exception as exc:
                await q.message.reply_text(f"⚠️ {exc}")
        elif data == "confirm_reset":
            self.ctx.db.reset_live_wallet(player["id"], DEFAULT_INITIAL_BALANCE)
            self.ctx.drive.backup_async()
            await q.message.reply_text(
                "✅ Đã đặt lại ví về <b>10.000k</b>!",
                parse_mode="HTML",
                reply_markup=self._main_menu_markup(),
            )

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "mode": self.mode,
            "webhook_configured": bool(self.webhook_base),
            "last_error": self.last_error,
        }
