import os
from dotenv import load_dotenv

load_dotenv()

LLM_API_KEY   = os.getenv("LLM_API_KEY", "").strip()
LLM_BASE_URL  = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
LLM_MODEL     = os.getenv("LLM_MODEL", "gpt-4o-mini")

PRICE_IN_PER_M  = float(os.getenv("PRICE_IN_PER_M", "0.15"))
PRICE_OUT_PER_M = float(os.getenv("PRICE_OUT_PER_M", "0.60"))

HEADLESS = os.getenv("HEADLESS", "false").lower() in ("1", "true", "yes")
PORT     = int(os.getenv("PORT", "8000"))
BASE_URL = f"http://127.0.0.1:{PORT}"

CONF_AUTONOMOUS = float(os.getenv("CONF_AUTONOMOUS", "0.80"))
CONF_MINIMUM    = float(os.getenv("CONF_MINIMUM", "0.55"))

LIVE_LLM = bool(LLM_API_KEY)


def cost_of(tokens_in: int, tokens_out: int) -> float:
    """Cost in USD. Prices are list prices you set in .env - if they are wrong,
    the counter on screen is wrong, so set them to your actual model."""
    return (tokens_in / 1_000_000) * PRICE_IN_PER_M + (tokens_out / 1_000_000) * PRICE_OUT_PER_M
