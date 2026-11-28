import os

from dotenv import load_dotenv

load_dotenv()

LLM_PROVIDER = os.getenv("LLM_PROVIDER", "groq")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "")
AGENT_TIMEZONE = os.getenv("AGENT_TIMEZONE", "Asia/Kolkata")
AGENT_NOW = os.getenv("AGENT_NOW") or None
MAX_ACTIONS_PER_RUN = int(os.getenv("MAX_ACTIONS_PER_RUN", "20"))
