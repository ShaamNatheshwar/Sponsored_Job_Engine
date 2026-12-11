"""Secret loading for the project.

Rules enforced by this module
------------------------------
* Credentials live in ``.env`` (git-ignored) or in the process environment.
* No value is ever printed, logged or written to a file by this module.
* A real environment variable always wins over the ``.env`` file, so CI and
  shell wrappers can override the file without editing it.

The parser deliberately does **not** execute ``.env`` as a shell script; it
only understands ``KEY=VALUE`` lines, optional ``export`` prefixes, optional
surrounding quotes and ``#`` comment lines.
"""

from __future__ import annotations

import os
from pathlib import Path

__all__ = [
    "DEFAULT_ENV_PATH",
    "PROJECT_ROOT",
    "load_env",
    "parse_env_file",
    "require_secret",
]

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"


def parse_env_file(path: Path | str) -> dict[str, str]:
    """Parse a ``.env`` file into a mapping.

    Returns an empty mapping when the file does not exist - a missing ``.env``
    is not an error here because the values may come from the environment.
    """
    env_path = Path(path)
    if not env_path.is_file():
        return {}

    values: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue

        key, _, value = line.partition("=")
        key = key.strip()
        if not key or not key.replace("_", "").isalnum() or key[0].isdigit():
            continue

        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:
            # Strip a trailing inline comment from an unquoted value.
            hash_index = value.find(" #")
            if hash_index != -1:
                value = value[:hash_index].strip()

        values[key] = value
    return values


def load_env(path: Path | str = DEFAULT_ENV_PATH, *, override: bool = False) -> dict[str, str]:
    """Load ``.env`` into ``os.environ`` and return the parsed values.

    Existing environment variables are preserved unless ``override`` is set.
    """
    values = parse_env_file(path)
    for key, value in values.items():
        if override or key not in os.environ:
            os.environ[key] = value
    return values


def require_secret(name: str, path: Path | str = DEFAULT_ENV_PATH) -> str:
    """Return the value of a required secret.

    Raises :class:`RuntimeError` with a message that names the variable but
    never contains its value.
    """
    value = os.environ.get(name, "").strip()
    if not value:
        parsed = parse_env_file(path)
        value = parsed.get(name, "").strip()
    if not value:
        raise RuntimeError(
            f"Missing required environment variable '{name}'. "
            f"Add it to {path} (see .env.example) and restart."
        )
    return value
