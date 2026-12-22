import os
from pathlib import Path
from typing import Tuple
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(REPO_ROOT / ".env")


def get_data_dir() -> Path:
    """Resolve the antbox_ai_pack data directory cleanly across local and clean-machine runs."""
    env_dir = os.getenv("DATA_DIR")
    candidates = []
    if env_dir:
        p = Path(env_dir)
        candidates.append(p if p.is_absolute() else (REPO_ROOT / p).resolve())
    candidates.extend([
        REPO_ROOT / "antbox_ai_pack",
        REPO_ROOT / "data",
        REPO_ROOT.parent / "antbox_ai_pack",
    ])
    for c in candidates:
        if (c / "candidates.csv").exists():
            return c
    raise FileNotFoundError(
        f"Could not locate antbox_ai_pack data directory. Checked: {[str(c) for c in candidates]}"
    )


def get_database_url() -> str:
    return os.getenv("DATABASE_URL", "postgresql://antbox:antbox@localhost:5432/antbox")


def load_prompt(prompt_name: str) -> Tuple[str, str]:
    """Load a versioned prompt file from prompts/ and split into (system_prompt, user_template)."""
    prompt_path = REPO_ROOT / "prompts" / prompt_name
    if not prompt_path.exists():
        raise FileNotFoundError(f"Prompt file not found: {prompt_path}")
    text = prompt_path.read_text(encoding="utf-8")
    sys_marker = "SYSTEM:"
    usr_marker = "\nUSER:"
    if sys_marker in text and usr_marker in text:
        _, rest = text.split(sys_marker, 1)
        sys_part, usr_part = rest.split(usr_marker, 1)
        return sys_part.strip(), usr_part.strip()
    return "", text.strip()
