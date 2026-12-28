from pathlib import Path
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent
ENV = dotenv_values(ROOT / ".env", encoding="utf-8-sig", interpolate=False)
DATA = ROOT / "data"

# Проценты указаны в шкале 0–100, срок и покрытие — в днях.
NO_REVENUE_ADS = 500
HIGH_DRR = 15
DROP = 30
MIN_DAYS = 7
MARGIN_DROP = 5
GROWTH = 30
GOOD_DRR = 10
GOOD_MARGIN = 15
TARGET = 14
DEMAND_DROPS = (0, 10, 20)
PAGE = 5
MAX_BYTES = 8 * 1024**2
MAX_ROWS = 30000
AI_LIMIT = 40
TIMEOUT = 60
