"""Comprehensive unit & integration tests for XSTK math, 23-for-80 ledger, sync, and API."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
from starlette.testclient import TestClient

from backend.config import COST_PER_POINT, NUM_PRIZES, PAYOUT_PER_HIT
from backend.data_sync import parse_xskt_rss
from backend.game_db import GameDB
from backend.server import create_app
from backend.stats_engine import (
    EXPECTED_PNL_PER_POINT,
    P_HIT_DAY,
    analyze_numbers,
    benjamini_hochberg,
    compute_bet_slip_analytics,
    run_monte_carlo_strategies,
    run_randomness_audit,
    run_walk_forward_backtest,
)


def _make_synthetic_draws(n_days: int = 120, seed: int = 123) -> list[dict]:
    rng = np.random.default_rng(seed)
    draws = []
    for i in range(n_days):
        nums = rng.integers(0, 100, size=NUM_PRIZES).tolist()
        day = f"2025-{(i // 28) + 1:02d}-{(i % 28) + 1:02d}"
        draws.append({
            "date": day,
            "numbers": nums,
            "prizes": {f"k{j}": f"{v:02d}" for j, v in enumerate(nums)},
            "source": "synthetic",
        })
    return draws


def test_bet_slip_exact_math_single_number():
    res = compute_bet_slip_analytics([{"number": 27, "points": 10}])
    assert res["total_stake"] == 230_000
    assert res["expected_payout"] == 216_000
    assert res["expected_net_pnl"] == -14_000
    assert res["prob_any_hit"] == round((1.0 - 0.99 ** 27) * 100.0, 2)
    # 1 number profitable iff K >= 1
    assert res["prob_profitable_day"] == res["prob_any_hit"]
    assert res["breakeven_hits"] == 1
    # Exact std for 1 number with weight w = 800,000: sqrt(27 * 0.01 * 0.99) * 800,000
    expected_std = round(math.sqrt(27 * 0.01 * 0.99) * 800_000, 0)
    assert res["payout_std"] == expected_std


def test_bet_slip_exact_math_multiple_numbers():
    # 4 distinct numbers, 10 points each: stake = 920k, profitable iff K >= floor(4*23/80)+1 = 2 hits
    res = compute_bet_slip_analytics([
        {"number": 1, "points": 10},
        {"number": 2, "points": 10},
        {"number": 3, "points": 10},
        {"number": 4, "points": 10},
    ])
    assert res["total_stake"] == 4 * 10 * COST_PER_POINT
    assert res["expected_net_pnl"] == 4 * 10 * EXPECTED_PNL_PER_POINT
    assert res["breakeven_hits"] == 2
    assert res["prob_any_hit"] == round((1.0 - 0.96 ** 27) * 100.0, 2)
    assert res["prob_profitable_day"] < res["prob_any_hit"]


def test_benjamini_hochberg_monotonicity():
    p = np.array([0.001, 0.01, 0.04, 0.5, 0.9])
    q = benjamini_hochberg(p)
    assert np.all((q >= p) & (q <= 1.0))
    assert q[0] <= q[1] <= q[2] <= q[3] <= q[4]


def test_randomness_audit_and_walk_forward_backtest():
    draws = _make_synthetic_draws(160, seed=7)
    audit = run_randomness_audit(draws)
    assert audit["window_days"] == 160
    assert audit["total_prize_draws"] == 160 * 27
    assert 0.0 <= audit["uniformity"]["chi2_p"] <= 1.0
    assert len(audit["binomial_fit"]["buckets"]) == 5

    bt = run_walk_forward_backtest(draws, warmup_days=60, numbers_per_day=3, points_per_number=5)
    assert bt["test_days"] == 100
    assert len(bt["strategies"]) == 5
    assert len(bt["theory_ev_curve"]) == 101

    # Multiple-comparison correction & pure-luck benchmark
    for s in bt["strategies"]:
        assert s["p_value_bonferroni"] >= s["p_value_vs_fair"]
        assert 0.0 <= s["q_value_bh"] <= 1.0
    lb = bt["luck_benchmark"]
    assert lb["n_strategies"] == 5
    assert 0.0 <= lb["prob_best_positive_pct"] <= 100.0
    assert lb["median_best_roi_pct"] <= lb["p95_best_roi_pct"]


def test_displayed_hit_probability_is_honest():
    """Ranking score must not leak into the displayed probability: every number is 1 - 0.99^27."""
    draws = _make_synthetic_draws(160, seed=11)
    nums = analyze_numbers(draws)["numbers"]
    for r in nums:
        assert r["est_hit_prob_pct"] == pytest.approx(P_HIT_DAY * 100.0, abs=0.01)
    scores = {r["composite_score"] for r in nums}
    assert len(scores) > 1  # ranking still discriminates between numbers


def test_monte_carlo_bold_play_dominates_target_probability():
    # Under negative EV (23 for 80), Dubins-Savage Bold Play should achieve a
    # higher probability of reaching 2x target than Spread-10!
    mc = run_monte_carlo_strategies(
        initial_balance=10_000_000,
        target_balance=20_000_000,
        max_days=120,
        n_sims=2000,
        seed=42,
    )
    by_key = {s["key"]: s for s in mc["strategies"]}
    assert by_key["bold_play"]["prob_reach_target_pct"] > by_key["spread_10"]["prob_reach_target_pct"]
    assert by_key["bold_play"]["prob_reach_target_pct"] > by_key["flat_1"]["prob_reach_target_pct"]


def test_parse_xskt_rss_27_prizes():
    sample_xml = b"""<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0"><channel><item>
      <title>K\xe1\xba\xbeT QU\xe1\xba\xa2 X\xe1\xbb\x94 S\xe1\xbb\x90 MI\xe1\xbb\x80N B\xe1\xba\xaeC NG\xc3\x80Y 26/11 (Th\xe1\xbb\xa9 N\xc4\x83m)</title>
      <link>https://xskt.com.vn/xsmb/ngay-26-11-2026</link>
      <description>
\xc4\x90B: 09621
1: 94511
2: 45861 - 12148
3: 71783 - 78735 - 51470 - 65528 - 40137 - 81658
4: 4313 - 7769 - 7940 - 7024
5: 2664 - 3366 - 7276 - 1676 - 5651 - 4129
6: 150 - 831 - 685
7: 82 - 54 - 95 - 34
      </description>
    </item></channel></rss>"""
    parsed = parse_xskt_rss(sample_xml, reference_year=2026)
    assert len(parsed) == 1
    assert parsed[0]["date"] == "2026-11-26"
    assert len(parsed[0]["numbers"]) == 27
    assert parsed[0]["prizes"]["special"] == "21"
    assert parsed[0]["prizes"]["prize7_4"] == "34"


def test_game_db_replay_and_live_auto_settle(tmp_path: Path):
    db = GameDB(db_path=tmp_path / "test_game.db")
    player = db.create_player("Tester", 10_000_000)

    # Construct deterministic draws where day 30 has two hits of number 76
    draws = _make_synthetic_draws(40, seed=1)
    draws[30]["numbers"] = [76, 76] + [11] * 25
    draws[30]["date"] = "2026-10-01"

    sess = db.start_new_replay(player["id"], total_draws=len(draws), start_index=30, initial_balance=10_000_000)
    res = db.play_replay_day(
        session_id=sess["id"],
        bets=[{"number": 76, "points": 10}, {"number": 99, "points": 10}],
        draws=draws,
    )
    # Stake = 20 * 23k = 460k; Payout = 2 hits * 10 pts * 80k = 1,600k; Net = +1,140k
    assert res["summary"]["total_stake"] == 460_000
    assert res["summary"]["total_payout"] == 1_600_000
    assert res["summary"]["net_pnl"] == 1_140_000
    assert res["summary"]["balance_after"] == 11_140_000

    fin = db.get_financial_summary(player["id"], mode="replay", session_id=sess["id"])
    assert fin["net_pnl"] == 1_140_000
    assert fin["winning_days"] == 1
    assert fin["days_bet"] == 1

    # Test Live Mode pending -> auto-settle
    live_bet = db.place_live_bet(
        player_id=player["id"],
        draw_date="2026-11-30",
        bets=[{"number": 42, "points": 10}],
        draws_by_date={},
    )
    assert live_bet["status"] == "pending"
    assert db.get_player(player["id"])["live_balance"] == 10_000_000 - 230_000

    settled = db.auto_settle_live_bets({"2026-11-30": {"date": "2026-11-30", "numbers": [42] + [5] * 26}})
    assert settled == 1
    # 1 hit * 10 pts * 80k = 800k credited -> net +570k
    assert db.get_player(player["id"])["live_balance"] == 10_570_000


def test_api_endpoints_end_to_end(tmp_path: Path):
    from backend.drive_sync import DriveSyncManager

    db = GameDB(db_path=tmp_path / "api_test.db")
    app = create_app(
        db=db,
        drive=DriveSyncManager(folder_id="", db_path=tmp_path / "api_test.db"),
        auto_sync_on_startup=False,
        enable_telegram=False,
        require_auth=False,
    )
    app.state.ctx.draws = _make_synthetic_draws(60, seed=99)
    app.state.ctx.draws_by_date = {d["date"]: d for d in app.state.ctx.draws}

    with TestClient(app) as client:
        r = client.get("/api/health")
        assert r.status_code == 200
        assert r.json()["meta"]["count"] == 60

        st = client.get("/api/state?mode=replay")
        assert st.status_code == 200
        body = st.json()
        assert body["session"]["status"] == "active"
        assert len(body["analysis"]["numbers"]) == 100

        play = client.post(
            "/api/replay/play",
            json={
                "session_id": body["session"]["id"],
                "bets": [{"number": 12, "points": 5}],
            },
        )
        assert play.status_code == 200
        assert play.json()["financial"]["days_bet"] == 1

        audit = client.get("/api/audit")
        assert audit.status_code == 200
        assert audit.json()["window_days"] == 60

        # Test top-N recommender API
        rec = client.get("/api/recommend?mode=replay&count=10&method=composite")
        assert rec.status_code == 200
        rec_body = rec.json()
        assert rec_body["count"] == 10
        assert len(rec_body["items"]) == 10
        assert rec_body["items"][0]["rank"] == 1
        assert 0.0 < rec_body["items"][0]["est_hit_prob_pct"] < 100.0

        # Test Strategy Advisor API & 3-number sweet spot math + timeframe horizon
        adv = client.post(
            "/api/strategy-advisor",
            json={
                "mode": "live",
                "balance": 10_000_000,
                "target_balance": 15_000_000,
                "horizon_days": 30,
                "stop_loss_pct": 30,
                "risk_profile": "balanced",
            },
        )
        assert adv.status_code == 200
        adv_body = adv.json()
        assert adv_body["horizon_days"] == 30
        assert "feasibility" in adv_body
        assert len(adv_body["strategies"]) == 4
        assert "prob_reach_target_pct" in adv_body["strategies"][0]["horizon"]
        curve = {c["m"]: c for c in adv_body["sweet_spot_curve"]}
        # Exact mathematical sweet spot: 3 numbers (56.06%) strictly beats 4 numbers and all others
        assert curve[3]["prob_profit_pct"] == 56.06
        assert curve[4]["prob_profit_pct"] < 30.0
        assert curve[3]["prob_profit_pct"] == max(c["prob_profit_pct"] for c in adv_body["sweet_spot_curve"])

        # Test Daily X-point budget optimizer (3 anchors + 1 hedge strictly beats equal 3)
        dp = client.post("/api/daily-budget-plan", json={"mode": "live", "daily_points": 30, "method": "composite"})
        assert dp.status_code == 200
        dp_body = dp.json()
        assert dp_body["daily_points"] == 30
        by_id = {p["id"]: p for p in dp_body["plans"]}
        assert "daily_3_plus_1" in by_id
        assert [pk["points"] for pk in by_id["daily_3_plus_1"]["picks"]] == [9, 9, 9, 3]
        assert by_id["daily_3_plus_1"]["prob_profit_pct"] > by_id["daily_even_3"]["prob_profit_pct"]
        assert by_id["daily_3_plus_1"]["prob_any_hit_pct"] > by_id["daily_even_3"]["prob_any_hit_pct"]

        # Test creating and deleting a player via API
        created = client.post("/api/players", json={"name": "Temp Player", "initial_balance": 5_000_000})
        assert created.status_code == 200
        pid = created.json()["player"]["id"]
        deleted = client.delete(f"/api/players/{pid}")
        assert deleted.status_code == 200
        assert deleted.json()["deleted_id"] == pid
        assert all(p["id"] != pid for p in deleted.json()["players"])


def test_pick_available_port_skips_occupied_port():
    import socket
    from app import pick_available_port

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("127.0.0.1", 0))
        occupied = blocker.getsockname()[1]
        blocker.listen(1)
        chosen = pick_available_port(preferred=occupied, host="127.0.0.1", max_tries=20)
        assert chosen != occupied
        assert chosen > occupied


def test_telegram_bet_parser_and_player_binding(tmp_path: Path):
    from backend.telegram_bot import parse_manual_bet_args

    parsed = parse_manual_bet_args(["27:10", "62=5", "88x2", "09"])
    assert parsed == [
        {"number": 27, "points": 10},
        {"number": 62, "points": 5},
        {"number": 88, "points": 2},
        {"number": 9, "points": 10},
    ]

    db = GameDB(db_path=tmp_path / "tg_test.db")
    p1 = db.create_player("Ken", 500_000, password="secret123")
    assert p1["has_password"] is True
    assert "password_hash" not in p1

    # Wrong password rejected
    with pytest.raises(ValueError):
        db.login_telegram_session(999001, "Ken", "wrongpass")

    # Right password (case-insensitive username) logs into exact existing account
    logged = db.login_telegram_session(999001, "ken", "secret123")
    assert logged["id"] == p1["id"]
    assert db.get_telegram_session_player(999001)["id"] == p1["id"]

    # Place bet and verify detailed auto-settle carries logged-in telegram_id for notification
    db.place_live_bet(p1["id"], "2026-12-01", [{"number": 27, "points": 10}], {})
    events = db.auto_settle_live_bets_detailed(
        {"2026-12-01": {"date": "2026-12-01", "numbers": [27, 27] + [1] * 25}}
    )
    assert len(events) == 1
    assert events[0]["telegram_id"] == 999001
    assert events[0]["net_pnl"] == 10 * (2 * 80_000 - 23_000)

    # Logout clears session without deleting player
    assert db.logout_telegram_session(999001) is True
    assert db.get_telegram_session_player(999001) is None
    assert db.get_player(p1["id"]) is not None

    # Verify TelegramBotService exposes bot_url & desktop_url when username is known
    from backend.telegram_bot import TelegramBotService
    from backend.server import AppContext

    svc = TelegramBotService(AppContext(db=db))
    svc.bot_username = "@demo_xstk_bot"
    st = svc.status()
    assert st["username"] == "demo_xstk_bot"
    assert st["bot_url"] == "https://t.me/demo_xstk_bot"
    assert st["desktop_url"] == "tg://resolve?domain=demo_xstk_bot"


def test_drive_sync_sqlite_snapshot_and_csv_export(tmp_path: Path):
    from backend.drive_sync import DriveSyncManager

    db_path = tmp_path / "game.db"
    hist_path = tmp_path / "xsmb_500.json"
    db = GameDB(db_path=db_path)
    p = db.create_player("DriveTester", 10_000_000)
    db.place_live_bet(p["id"], "2026-12-05", [{"number": 45, "points": 10}], {})

    mgr = DriveSyncManager(folder_id="", db_path=db_path, history_path=hist_path)
    assert mgr.enabled is False  # gracefully disabled without credentials

    snap = mgr._snapshot_sqlite_bytes()
    assert snap is not None and snap.startswith(b"SQLite format 3")

    csv_text = mgr.export_financial_csv_bytes().decode("utf-8-sig")
    assert "DriveTester" in csv_text
    assert "45:10d" in csv_text
    assert "230" in csv_text




@pytest.mark.parametrize("running_version, expect_restart", [("same", False), ("old123", True), (None, True)])
def test_launcher_restarts_outdated_instance(monkeypatch, tmp_path: Path, running_version, expect_restart):
    """Desktop shortcut: reuse a server running current code, restart one running old code."""
    import app as launcher

    current = launcher.compute_code_version()
    version = current if running_version == "same" else running_version
    calls = {"stopped": [], "served": [], "opened": []}

    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.setattr(launcher.sys, "argv", ["app.py", "--no-browser"])
    monkeypatch.setattr(launcher, "RUNTIME_FILE", tmp_path / "runtime.json")
    monkeypatch.setattr(launcher, "find_running_instance", lambda: ("http://127.0.0.1:18080", version))
    monkeypatch.setattr(launcher, "stop_instance", lambda url, timeout=8.0: calls["stopped"].append(url) or True)
    monkeypatch.setattr(launcher, "pick_available_port", lambda preferred, host: preferred)
    monkeypatch.setattr(launcher.uvicorn, "run", lambda *a, **k: calls["served"].append(k.get("port")))
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: calls["opened"].append(url))

    launcher.main()

    if expect_restart:
        assert calls["stopped"] == ["http://127.0.0.1:18080"]
        assert calls["served"] == [18080]
    else:
        assert calls["stopped"] == []
        assert calls["served"] == []


def test_closed_admin_security_and_isolation(monkeypatch, tmp_path: Path):
    """Verify private-web gating, admin-only user management, IDOR blocking, and instant session revocation."""
    from starlette.testclient import TestClient
    from backend.drive_sync import DriveSyncManager

    monkeypatch.setenv("PORT", "8000")
    monkeypatch.setenv("ADMIN_USERNAME", "boss")
    monkeypatch.setenv("ADMIN_PASSWORD", "BossPass#2026")
    monkeypatch.setenv("SESSION_SECRET", "unit-test-secret-key-2026")

    db = GameDB(db_path=tmp_path / "sec_test.db")
    drive = DriveSyncManager(folder_id="", db_path=tmp_path / "sec_test.db")
    app = create_app(
        db=db,
        drive=drive,
        auto_sync_on_startup=False,
        enable_telegram=False,
        require_auth=True,
    )
    app.state.ctx.draws = _make_synthetic_draws(60, seed=7)
    app.state.ctx.draws_by_date = {d["date"]: d for d in app.state.ctx.draws}

    with TestClient(app) as anon, TestClient(app) as admin_cli, TestClient(app) as user_cli:
        # 1. Public visitor ONLY sees login page, NEVER main app HTML, JS, CSS, or APIs
        home = anon.get("/")
        assert home.status_code == 200
        assert "Đăng Nhập Hệ Thống" in home.text
        assert "btn-run-backtest" not in home.text
        assert home.headers.get("x-frame-options") == "DENY"
        assert home.headers.get("x-content-type-options") == "nosniff"

        for blocked in (
            "/static/app.js",
            "/static/styles.css",
            "/static/index.html",
            "/api/state?mode=live",
            "/api/recommend?mode=live",
            "/api/players",
            "/api/leaderboard",
        ):
            assert anon.get(blocked).status_code == 401, f"{blocked} must require login"

        assert anon.post("/api/players", json={"name": "Hacker", "password": "Password123"}).status_code == 401
        assert anon.post("/api/drive/backup").status_code == 401

        # Health endpoint on Cloud leaks zero internal details
        h = anon.get("/api/health")
        assert h.status_code == 200
        assert h.json() == {"status": "ok"}

        # 2. Admin logs in and gets full app + admin controls
        login_admin = admin_cli.post("/api/auth/login", json={"name": "boss", "password": "BossPass#2026"})
        assert login_admin.status_code == 200
        admin_user = login_admin.json()["player"]
        assert admin_user["is_admin"] is True

        assert "btn-admin-panel" in admin_cli.get("/").text
        assert admin_cli.get("/static/app.js").status_code == 200

        # Admin creates a normal user account
        created = admin_cli.post(
            "/api/players",
            json={"name": "Khach1", "initial_balance": 5_000_000, "password": "UserPass123"},
        )
        assert created.status_code == 200
        khach = created.json()["player"]
        assert khach["is_admin"] is False

        # 3. Normal user logs in
        login_u = user_cli.post("/api/auth/login", json={"name": "Khach1", "password": "UserPass123"})
        assert login_u.status_code == 200

        # Normal user CANNOT list other players, create, delete, lock, reset others, or trigger Drive backup
        plist = user_cli.get("/api/players").json()
        assert len(plist["players"]) == 1
        assert plist["players"][0]["id"] == khach["id"]
        assert user_cli.post("/api/players", json={"name": "SelfReg", "password": "Password123"}).status_code == 403
        assert user_cli.delete(f"/api/players/{admin_user['id']}").status_code == 403
        assert user_cli.post(f"/api/players/{admin_user['id']}/admin-reset-password", json={"new_password": "hacked123"}).status_code == 403
        assert user_cli.post(f"/api/players/{admin_user['id']}/toggle-active", json={"is_active": False}).status_code == 403
        assert user_cli.post(f"/api/players/{admin_user['id']}/reset-live").status_code == 403
        assert user_cli.post("/api/drive/backup").status_code == 403

        # IDOR protection: trying to pass admin's player_id still returns Khach1's own state!
        st_idor = user_cli.get(f"/api/state?mode=live&player_id={admin_user['id']}")
        assert st_idor.status_code == 200
        assert st_idor.json()["player"]["id"] == khach["id"]

        # 4. Admin locks Khach1 -> existing browser cookie is IMMEDIATELY invalidated!
        lock_res = admin_cli.post(f"/api/players/{khach['id']}/toggle-active", json={"is_active": False})
        assert lock_res.status_code == 200
        assert user_cli.get("/api/state?mode=live").status_code == 401

        # Unlock, log back in, then Admin resets password -> old cookie ALSO invalidated immediately!
        assert admin_cli.post(f"/api/players/{khach['id']}/toggle-active", json={"is_active": True}).status_code == 200
        assert user_cli.post("/api/auth/login", json={"name": "Khach1", "password": "UserPass123"}).status_code == 200
        assert user_cli.get("/api/state?mode=live").status_code == 200

        assert admin_cli.post(
            f"/api/players/{khach['id']}/admin-reset-password",
            json={"new_password": "NewPass456"},
        ).status_code == 200
        assert user_cli.get("/api/state?mode=live").status_code == 401
        assert user_cli.post("/api/auth/login", json={"name": "Khach1", "password": "NewPass456"}).status_code == 200


def test_login_rate_limiting(monkeypatch, tmp_path: Path):
    """Verify brute-force attempts on /api/auth/login are blocked with HTTP 429."""
    from starlette.testclient import TestClient
    from backend.drive_sync import DriveSyncManager

    monkeypatch.setenv("PORT", "8000")
    monkeypatch.setenv("ADMIN_USERNAME", "boss")
    monkeypatch.setenv("ADMIN_PASSWORD", "BossPass#2026")

    db = GameDB(db_path=tmp_path / "rl_test.db")
    drive = DriveSyncManager(folder_id="", db_path=tmp_path / "rl_test.db")
    app = create_app(
        db=db,
        drive=drive,
        auto_sync_on_startup=False,
        enable_telegram=False,
        require_auth=True,
    )
    with TestClient(app) as client:
        for _ in range(8):
            r = client.post("/api/auth/login", json={"name": "boss", "password": "wrong"})
            assert r.status_code == 401
        blocked = client.post("/api/auth/login", json={"name": "boss", "password": "wrong"})
        assert blocked.status_code == 429


def test_daily_1630_telegram_suggestion_push_and_scheduler(tmp_path: Path):
    """Verify 16:30 VN daily suggestion push content, deduplication, retry safety & time window."""
    import asyncio
    from datetime import datetime
    from types import SimpleNamespace

    from backend.drive_sync import DriveSyncManager
    from backend.server import AppContext, VN_TZ, run_daily_scheduler_tick
    from backend.telegram_bot import DAILY_SUGGESTION_PUSH_TYPE, TelegramBotService

    db = GameDB(db_path=tmp_path / "push_test.db")
    p1 = db.create_player("An", 5_000_000, password="Password123")
    p2 = db.create_player("Binh", 3_000_000, password="Password123")
    p_locked = db.create_player("LockedUser", 2_000_000, password="Password123")

    db.bind_telegram_session(1001, p1["id"])
    db.bind_telegram_session(1002, p2["id"])
    db.bind_telegram_session(1003, p_locked["id"])
    db.set_player_active(p_locked["id"], False)  # kicks & prevents pushes

    # An already placed a pending live bet for 2026-12-01; Binh has not
    db.place_live_bet(p1["id"], "2026-12-01", [{"number": 27, "points": 10}], {})
    assert db.count_pending_live_bets_for_date(p1["id"], "2026-12-01") == 1
    assert db.count_pending_live_bets_for_date(p2["id"], "2026-12-01") == 0

    draws = _make_synthetic_draws(60, seed=2026)
    # Set the latest draw date to yesterday (2026-11-30) so scheduler won't need online sync
    draws[-1]["date"] = "2026-11-30"

    ctx = AppContext(
        db=db,
        drive=DriveSyncManager(folder_id="", db_path=tmp_path / "push_test.db"),
    )
    ctx.draws = draws
    ctx.draws_by_date = {d["date"]: d for d in draws}

    sent_messages: list[dict] = []
    fail_once_ids: set[int] = {1002}

    class FakeBot:
        async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None):
            if chat_id in fail_once_ids:
                fail_once_ids.remove(chat_id)
                raise RuntimeError("transient telegram timeout")
            sent_messages.append({
                "chat_id": chat_id,
                "text": text,
                "parse_mode": parse_mode,
                "reply_markup": reply_markup,
            })

    svc = TelegramBotService(ctx)
    svc.app = SimpleNamespace(bot=FakeBot())
    ctx.bot = svc

    # 1. Before 16:30 (16:29) -> must NOT push
    notified_results: set[str] = set()
    r_before = asyncio.run(
        run_daily_scheduler_tick(ctx, datetime(2026, 12, 1, 16, 29, tzinfo=VN_TZ), notified_results)
    )
    assert r_before["suggestions_sent"] == 0
    assert len(sent_messages) == 0

    # 2. At 16:30 -> pushes to An (succeeds) & Binh (fails transiently once); LockedUser excluded
    r_at_1630 = asyncio.run(
        run_daily_scheduler_tick(ctx, datetime(2026, 12, 1, 16, 30, tzinfo=VN_TZ), notified_results)
    )
    assert r_at_1630["suggestions_sent"] == 1
    assert [m["chat_id"] for m in sent_messages] == [1001]
    assert db.has_bot_push_sent(DAILY_SUGGESTION_PUSH_TYPE, "2026-12-01", 1001) is True
    assert db.has_bot_push_sent(DAILY_SUGGESTION_PUSH_TYPE, "2026-12-01", 1002) is False

    msg_an = sent_messages[0]
    assert "16:30" in msg_an["text"]
    assert "2026-12-01" in msg_an["text"]
    assert "56.18%" in msg_an["text"]
    assert "66.79%" in msg_an["text"]
    assert "Đã có 1 vé chờ kỳ hôm nay" in msg_an["text"]
    cb_data = [
        btn.callback_data
        for row in msg_an["reply_markup"].inline_keyboard
        for btn in row
    ]
    assert {"pts:10", "pts:20", "pts:30", "pts:50", "menu:goiy", "menu:vi"}.issubset(set(cb_data))

    # 3. Next tick at 16:31 -> retries ONLY Binh; An is NOT duplicated!
    r_retry = asyncio.run(
        run_daily_scheduler_tick(ctx, datetime(2026, 12, 1, 16, 31, tzinfo=VN_TZ), notified_results)
    )
    assert r_retry["suggestions_sent"] == 1
    assert [m["chat_id"] for m in sent_messages] == [1001, 1002]
    assert "Chưa chốt vé kỳ hôm nay" in sent_messages[1]["text"]

    # 4. Subsequent tick & fresh service instance (simulating server restart at 17:00) -> 0 duplicates
    svc_restarted = TelegramBotService(ctx)
    svc_restarted.app = SimpleNamespace(bot=FakeBot())
    ctx.bot = svc_restarted
    r_dup = asyncio.run(
        run_daily_scheduler_tick(ctx, datetime(2026, 12, 1, 17, 0, tzinfo=VN_TZ), notified_results)
    )
    assert r_dup["suggestions_sent"] == 0
    assert len(sent_messages) == 2

    # 5. At/after 18:30 cutoff on a fresh day (2026-12-02) -> must NOT push pre-draw suggestions
    draws[-1]["date"] = "2026-12-01"
    ctx.draws_by_date = {d["date"]: d for d in draws}
    r_cutoff = asyncio.run(
        run_daily_scheduler_tick(ctx, datetime(2026, 12, 2, 18, 30, tzinfo=VN_TZ), notified_results)
    )
    assert r_cutoff["suggestions_sent"] == 0
    assert len(sent_messages) == 2

    # 6. If today's draw is already present at 16:30 -> must NOT push pre-draw suggestions
    draws.append({
        "date": "2026-12-02",
        "numbers": [1] * NUM_PRIZES,
        "prizes": {},
        "source": "synthetic",
    })
    ctx.draws_by_date["2026-12-02"] = draws[-1]
    r_already_drawn = asyncio.run(
        run_daily_scheduler_tick(ctx, datetime(2026, 12, 2, 16, 30, tzinfo=VN_TZ), notified_results)
    )
    assert r_already_drawn["suggestions_sent"] == 0
    assert len(sent_messages) == 2


