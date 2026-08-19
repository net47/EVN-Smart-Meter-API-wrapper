import os
from pathlib import Path

BASE_DIR = Path(__file__).parent
_ENV_FILE = BASE_DIR / ".env"


def _load_env_file():
    env = {}
    if _ENV_FILE.exists():
        for line in _ENV_FILE.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            env[key.strip()] = value.strip().strip('"').strip("'")
    return env


_env = _load_env_file()


def get(key, default=None):
    """Return a config value. Real environment variables take precedence
    over the values in the .env file."""
    return os.environ.get(key) or _env.get(key) or default