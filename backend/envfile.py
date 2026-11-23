"""Load `.env` into the process environment, once, before config is read.

Why this exists: every setting in this project is read with
`os.environ.get(...)` at import time, so a `.env` file does nothing unless
something loads it first. Nothing did.

Two rules it follows:

* **The real environment wins.** `override=False` means a variable already set
  in the shell, or by a host like Render or Hugging Face Spaces, is never
  replaced by a file sitting in the working directory. A deployment's own
  configuration must not be silently overridden by a developer's leftovers.
* **It is optional.** A missing file, or a missing `python-dotenv`, is not an
  error. Production sets real environment variables and has no `.env` at all.

`.env` is gitignored, which is what makes it an acceptable place for a key.
"""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

_loaded = False


def load_env_file() -> bool:
    """Load `<project root>/.env` if present. Returns whether it was read.

    Idempotent: importing several config modules must not re-read the file, and
    must not re-apply it after something deliberately changed a variable.
    """
    global _loaded
    if _loaded:
        return False
    _loaded = True

    env_path = PROJECT_ROOT / ".env"
    if not env_path.is_file():
        return False

    try:
        from dotenv import load_dotenv
    except ImportError:
        # Optional dependency. Without it, a .env is simply ignored rather
        # than becoming an import-time crash.
        return False

    return bool(load_dotenv(env_path, override=False))
