import os
from pathlib import Path

from dotenv import load_dotenv

# Load the .env file from the main project folder (next to requirements.txt)
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


class Settings:
    DATABASE_URL = os.getenv("DATABASE_URL")
    TOKEN_EXPIRE_DAYS = int(os.getenv("TOKEN_EXPIRE_DAYS", "30"))


settings = Settings()

if not settings.DATABASE_URL:
    raise RuntimeError("DATABASE_URL is missing. Add it to the .env file.")