"""Core configuration and mathematical constants for the XSMB 23-for-80 simulation."""

from pathlib import Path
import os

# Project paths (all data stays strictly inside the project folder)
ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
STATIC_DIR = ROOT_DIR / "static"

HISTORY_FILE = DATA_DIR / "xsmb_500.json"
DB_FILE = DATA_DIR / "game.db"

# Ensure data directory exists
DATA_DIR.mkdir(parents=True, exist_ok=True)


def compute_code_version() -> str:
    """Fingerprint of the Python backend code (path + mtime + size).

    The desktop launcher compares this with the running server's value so that an
    old server process is restarted automatically after the code is updated.
    """
    import hashlib

    h = hashlib.sha1()
    files = sorted((ROOT_DIR / "backend").glob("*.py")) + [ROOT_DIR / "app.py"]
    for f in files:
        try:
            st = f.stat()
        except OSError:
            continue
        h.update(f"{f.name}:{st.st_mtime_ns}:{st.st_size};".encode())
    return h.hexdigest()[:12]

# Lottery & Betting Rules (Luật đánh lô miền Bắc: 23 ăn 80 trên 1 nháy)
NUM_PRIZES = 27
NUM_OUTCOMES = 100  # 00..99
COST_PER_POINT = 23_000      # 23,000 VNĐ / 1 điểm
PAYOUT_PER_HIT = 80_000      # 80,000 VNĐ / 1 nháy trúng / 1 điểm
DEFAULT_INITIAL_BALANCE = 10_000_000  # 10,000,000 VNĐ khởi điểm
HISTORY_WINDOW_DAYS = 500    # Số ngày lịch sử mặc định dùng trong app

# Data sources (primary bulk JSON + real-time RSS supplement)
GITHUB_2D_URL = (
    "https://raw.githubusercontent.com/khiemdoan/"
    "vietnam-lottery-xsmb-analysis/main/data/xsmb-2-digits.json"
)
XSKT_RSS_URL = "https://xskt.com.vn/rss-feed/mien-bac-xsmb.rss"

# Server settings (auto-picks free port locally; honors PORT/HOST on cloud)
DEFAULT_LOCAL_PORT = 18080
HOST = os.environ.get("HOST", "0.0.0.0" if "PORT" in os.environ else "127.0.0.1")
PORT = int(os.environ.get("PORT", str(DEFAULT_LOCAL_PORT)))

# Daily VN (UTC+7) Telegram schedule:
# - 16:30 (2 hours before 18:30 draw): push daily high-probability number suggestions
# - 18:30: draw cutoff time
# - 18:35: auto-sync XSMB results, settle live bets & push settlement notifications
DAILY_SUGGESTION_HOUR = 16
DAILY_SUGGESTION_MINUTE = 30
DRAW_CUTOFF_HOUR = 18
DRAW_CUTOFF_MINUTE = 30
DRAW_RESULT_HOUR = 18
DRAW_RESULT_MINUTE = 35

PRIZE_KEYS = [
    "special",
    "prize1",
    "prize2_1", "prize2_2",
    "prize3_1", "prize3_2", "prize3_3", "prize3_4", "prize3_5", "prize3_6",
    "prize4_1", "prize4_2", "prize4_3", "prize4_4",
    "prize5_1", "prize5_2", "prize5_3", "prize5_4", "prize5_5", "prize5_6",
    "prize6_1", "prize6_2", "prize6_3",
    "prize7_1", "prize7_2", "prize7_3", "prize7_4",
]

PRIZE_LABELS = [
    ("ĐB", ["special"]),
    ("G1", ["prize1"]),
    ("G2", ["prize2_1", "prize2_2"]),
    ("G3", ["prize3_1", "prize3_2", "prize3_3", "prize3_4", "prize3_5", "prize3_6"]),
    ("G4", ["prize4_1", "prize4_2", "prize4_3", "prize4_4"]),
    ("G5", ["prize5_1", "prize5_2", "prize5_3", "prize5_4", "prize5_5", "prize5_6"]),
    ("G6", ["prize6_1", "prize6_2", "prize6_3"]),
    ("G7", ["prize7_1", "prize7_2", "prize7_3", "prize7_4"]),
]
