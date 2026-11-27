"""Interactive Telegram Bot for XSTK Lô Tô Lab (24/7 Cloud + Webhook/Polling dual mode).

Shares 100% of the same SQLite database, 500-day XSMB dataset, exact DP point optimizer,
Strategy Advisor, and Google Drive backup pipeline as the Web App.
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
        # Secret path segment derived from token (never exposes raw token in URL)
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
        # Ephemeral per-user action cache for 1-tap inline buttons
        self._pending_proposals: dict[tuple[int, str], dict[str, Any]] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def _is_allowed(self, user_id: int) -> bool:
        return (not self.allowed_ids) or (user_id in self.allowed_ids)

    def _get_player(self, tg_user: Any) -> dict[str, Any]:
        name = tg_user.full_name or tg_user.username or f"TG {tg_user.id}"
        return self.ctx.db.get_or_create_telegram_player(
            telegram_id=tg_user.id,
            display_name=name,
            initial_balance=DEFAULT_INITIAL_BALANCE,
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
        ])

    async def start(self) -> None:
        if not self.enabled:
            self.mode = "disabled"
            return
        try:
            from telegram.ext import (
                Application,
                CallbackQueryHandler,
                CommandHandler,
            )

            builder = Application.builder().token(self.token)
            if self.webhook_base:
                builder = builder.updater(None)
            self.app = builder.build()

            self.app.add_handler(CommandHandler(["start", "menu", "help"], self._cmd_start))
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

            await self.app.initialize()
            await self.app.start()

            try:
                from telegram import BotCommand

                await self.app.bot.set_my_commands([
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
                    BotCommand("reset", "Đặt lại ví về 10.000k"),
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
        """Push automated 18:35 settlement results to Telegram users."""
        if self.app is None:
            return
        notified_tg_ids: set[int] = set()
        for ev in settled_events:
            tg_id = ev.get("telegram_id")
            if not tg_id:
                continue
            notified_tg_ids.add(int(tg_id))
            is_win = ev["net_pnl"] > 0
            header = "🎉 <b>CÓ LÃI HÔM NAY!</b>" if is_win else "📉 <b>KẾT QUẢ QUYẾT TOÁN HÔM NAY</b>"
            items_line = ", ".join(
                f"<b>{it['label']}</b>({it['points']}đ·x{it['hits']})"
                if it["hits"] > 0
                else f"{it['label']}({it['points']}đ)"
                for it in ev["items"]
            )
            msg = (
                f"{header}\n"
                f"📅 Kỳ quay: <b>{ev['draw_date']}</b>\n"
                f"🎯 Số đã đánh: {items_line}\n"
                f"💸 Bỏ ra: <code>{_fmt_k(ev['total_stake'])}</code> → Ăn: <code>{_fmt_k(ev['total_payout'])}</code>\n"
                f"📊 Lãi / Lỗ: <b>{_fmt_signed_k(ev['net_pnl'])}</b>\n"
                f"💰 Tiền hiện có: <b>{_fmt_k(ev['balance_after'])}</b>"
            )
            try:
                await self.app.bot.send_message(
                    chat_id=int(tg_id),
                    text=msg,
                    parse_mode="HTML",
                    reply_markup=self._main_menu_markup(),
                )
            except Exception:
                pass

        # Also notify other Telegram players who didn't have a bet today with latest draw board
        if latest_draw:
            board_text = format_draw_board_text(latest_draw) + "\n\nBấm nút bên dưới để xem gợi ý cho kỳ tiếp theo:"
            for p in self.ctx.db.list_telegram_players():
                tg_id = int(p["telegram_id"])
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

    # ---------------- Command Handlers ----------------
    async def _guard(self, update: Any) -> dict[str, Any] | None:
        user = update.effective_user
        if user is None or not self._is_allowed(user.id):
            if update.effective_message:
                await update.effective_message.reply_text("⛔ Bot này đang ở chế độ riêng tư.")
            return None
        return self._get_player(user)

    async def _cmd_start(self, update: Any, _context: Any) -> None:
        player = await self._guard(update)
        if not player:
            return
        meta = self.ctx.meta()
        drive_st = "Đã kết nối ✅" if self.ctx.drive.enabled else "Chưa cấu hình"
        text = (
            f"👋 Chào <b>{player['name']}</b> đến với <b>XSTK Lô Tô Lab</b>!\n"
            f"Luật chơi: <b>23 ăn 80</b> (1 điểm = 23k → 1 nháy ăn 80k)\n"
            f"📅 Dữ liệu: <b>{meta['count']} ngày</b> (mới nhất: <code>{meta['last_date']}</code>)\n"
            f"💰 Tiền hiện có: <b>{_fmt_k(player['live_balance'])}</b>\n"
            f"☁️ Google Drive Backup: <i>{drive_st}</i>\n\n"
            "<b>Các lệnh nhanh:</b>\n"
            "• <code>/kq</code> — Kết quả 27 giải mới nhất\n"
            "• <code>/goiy 10</code> — Gợi ý Top 10 số hôm nay\n"
            "• <code>/chia 30</code> — Chia tối ưu 30 điểm/ngày (9-9-9-3)\n"
            "• <code>/chienthuat 15000 30</code> — Mục tiêu 15.000k trong 30 ngày\n"
            "• <code>/cuoc 27:10 62:5</code> — Đặt cược nhanh\n"
            "• <code>/ve</code> · <code>/vi</code> · <code>/bxh</code> · <code>/sync</code>"
        )
        await update.effective_message.reply_text(
            text, parse_mode="HTML", reply_markup=self._main_menu_markup()
        )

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
        player = await self._guard(update)
        if not player:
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
        self._pending_proposals[(tg_id, "goiy")] = {
            "numbers": nums,
            "tag": rec["method"],
        }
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
                f"✅ <b>ĐÃ CHỐT VÉ #{bet['id']} CHO KỲ {draw_date}</b>\n"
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
                "🎫 Bạn chưa có vé nào đang chờ mở thưởng.",
                reply_markup=self._main_menu_markup(),
            )
            return
        lines = ["🎫 <b>VÉ ĐANG CHỜ MỞ THƯỞNG</b>\n"]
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
        player = self._get_player(user)
        data = q.data or ""

        if data == "menu:home":
            await self._cmd_start(update, None)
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
