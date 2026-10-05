#!/usr/bin/env python
"""Django's command-line utility for administrative tasks."""
import os
import re
import sys
from pathlib import Path


def _load_local_env():
    """Load the ignored local .env for development management commands only."""
    development_environments = {"development", "dev", "local"}
    process_environment = os.environ.get("ENVIRONMENT")
    if process_environment and process_environment.lower() not in development_environments:
        return

    process_debug = os.environ.get("DEBUG")
    if process_debug is not None and process_debug.lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return
    if (
        process_environment is None
        and process_debug is None
        and (os.environ.get("SECRET_KEY") or os.environ.get("SECRET_KEY_FILE"))
    ):
        return

    env_file = Path(__file__).resolve().parent / ".env"
    if not env_file.is_file():
        return

    lines = env_file.read_text(encoding="utf-8-sig").splitlines()
    if process_environment is None:
        file_environment = next(
            (
                match.group(1).strip().strip("'\"").lower()
                for line in lines
                if (match := re.match(
                    r"^\s*(?:export\s+)?ENVIRONMENT\s*=\s*(.*?)\s*$",
                    line,
                ))
            ),
            "",
        )
        if file_environment and file_environment not in development_environments:
            return

    for line_number, raw_line in enumerate(lines, start=1):
        stripped_line = raw_line.strip()
        if not stripped_line or stripped_line.startswith("#"):
            continue

        if stripped_line.startswith("export "):
            stripped_line = stripped_line[7:].lstrip()
        key, separator, value = stripped_line.partition("=")
        key = key.strip()
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(
                f"Invalid local .env entry on line {line_number}; expected KEY=VALUE."
            )

        value = value.strip()
        if value[:1] in {"'", '"'}:
            quote = value[0]
            escaped = False
            closing_index = None
            for index in range(1, len(value)):
                if value[index] == quote and not escaped:
                    closing_index = index
                    break
                if value[index] == "\\" and not escaped:
                    escaped = True
                else:
                    escaped = False
            trailing_text = (
                value[closing_index + 1:].strip()
                if closing_index is not None
                else ""
            )
            if closing_index is None or (
                trailing_text and not trailing_text.startswith("#")
            ):
                raise ValueError(f"Invalid local .env value on line {line_number}.")
            value = value[1:closing_index]
        else:
            value = re.sub(r"\s+#.*$", "", value).rstrip()

        os.environ.setdefault(key, value)

    os.environ.setdefault("DEBUG", "True")


def main():
    """Run administrative tasks."""
    _load_local_env()
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "vfmSuite.settings")
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Couldn't import Django. Are you sure it's installed and "
            "available on your PYTHONPATH environment variable? Did you "
            "forget to activate a virtual environment?"
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
