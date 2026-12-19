"""Bot settings loaded from the environment (pydantic-settings)."""
from __future__ import annotations

import os

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", case_sensitive=False, extra="ignore")

    bot_token: str = ""
    owner_id: int = 0
    db_path: str = "~/.ocops/ocops.sqlite3"
    ocops_dir: str = "~/.ocops"
    stuck_after_s: int = 300
    default_model: str = "forge/deepseek-v4.1-flash"

    @model_validator(mode="after")
    def _ocops_db_alias(self) -> Settings:
        env_db = os.environ.get("OCOPS_DB", "").strip()
        if env_db and self.db_path == "~/.ocops/ocops.sqlite3":
            self.db_path = env_db
        return self
