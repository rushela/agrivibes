"""Settings, read once from .env in this folder. Variables already set in the environment win."""

import os

from dotenv import load_dotenv

load_dotenv()

API = os.getenv("AGRIVIBE_API", "http://127.0.0.1:8000")
# Session 2 uses the earlier, in-memory backend. The default remains the full-stack API.
BACKEND_MODE = os.getenv("AGRIVIBE_BACKEND_MODE", "fullstack")
if BACKEND_MODE not in {"fullstack", "lesson2"}:
    raise ValueError("AGRIVIBE_BACKEND_MODE must be fullstack or lesson2")
LESSON2_USER_ID = os.getenv("AGRIVIBE_LESSON2_USER_ID", "farmer-001")
# Seconds to wait for one chat turn. A decision question whose knowledge agent runs many searches
# has taken two minutes, and a timeout looks like a broken app.
TIMEOUT = float(os.getenv("AGRIVIBE_TIMEOUT", "180"))

# Who the backend acts for in unauthenticated local dev/test mode only. When Cognito is configured,
# identity always comes from the server-side authenticated session and never from these defaults.
FARMER_ID = LESSON2_USER_ID if BACKEND_MODE == "lesson2" else os.getenv("FARMER_ID", "frm_7f3a9c2e")
FARMER_NAME = os.getenv("FARMER_NAME", "Nimal Perera")

# Amazon Cognito Hosted UI OAuth 2.0 (Authorization Code + PKCE S256).
COGNITO_DOMAIN = os.getenv("COGNITO_DOMAIN", "").strip().rstrip("/")
COGNITO_APP_CLIENT_ID = os.getenv("COGNITO_APP_CLIENT_ID", "").strip()
# Optional: set ONLY if your Cognito app client is configured as a confidential client. Never sent to the browser.
COGNITO_APP_CLIENT_SECRET = os.getenv("COGNITO_APP_CLIENT_SECRET", "").strip() or None
COGNITO_REDIRECT_URI = os.getenv("COGNITO_REDIRECT_URI", "").strip()
COGNITO_LOGOUT_URI = os.getenv("COGNITO_LOGOUT_URI", "").strip()
COGNITO_SCOPES = os.getenv("COGNITO_SCOPES", "openid email profile").strip()

SESSION_COOKIE_NAME = "agrivibe_session"
SESSION_COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "").strip().lower() == "true"


def cognito_configured() -> bool:
    """True when the Cognito Hosted UI variables are set for multi-user authentication."""
    return bool(COGNITO_DOMAIN and COGNITO_APP_CLIENT_ID and COGNITO_REDIRECT_URI)


def cookie_secure() -> bool:
    """True when cookies must carry the Secure flag (explicitly enabled or HTTPS callback URL)."""
    return SESSION_COOKIE_SECURE or COGNITO_REDIRECT_URI.startswith("https://")

# Shown on the empty chat; a click sends the question. The last three fail or stall on purpose.
SUGGESTIONS = [
    "Is my Minneriya paddy field stressed?",
    "Should I spray fungicide on my Minneriya field this week?",
    "What is the urea rate for Bg 352?",
    "Is field SL-PADDY-SAT-FAIL stressed?",
    "Has it rained much on field SL-PADDY-WEATHER-FAIL?",
    "Should I apply urea on field SL-PADDY-SLOW this week?",
]
