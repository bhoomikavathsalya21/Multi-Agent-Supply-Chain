"""Central configuration, loaded once from .env."""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
# Mock mode is forced on when there is no key, so the app always runs.
MOCK_LLM = os.getenv("MOCK_LLM", "false").lower() == "true" or not GROQ_API_KEY
MAX_ROUNDS = int(os.getenv("MAX_ROUNDS", "4"))
DB_PATH = BASE_DIR / os.getenv("DB_PATH", "data/erp.db")
