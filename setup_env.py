"""Create the local .env file without showing secrets on screen.

Run: python3 setup_env.py
Paste each value when asked. The terminal will not display what you paste.
Nothing is sent anywhere; the values are written only to .env next to this
file, with owner-only permissions where the operating system supports them.
"""

from __future__ import annotations

import getpass
import os
from pathlib import Path


def ask(label: str, prefix: str) -> str:
    while True:
        value = getpass.getpass(f"Paste {label} (hidden), then press Enter: ").strip()
        if value.startswith(prefix) and len(value) > len(prefix) + 8 and " " not in value:
            return value
        print(f"That does not look right. It should start with {prefix!r} and contain no spaces. Try again.")


def main() -> None:
    print("This creates .env locally. Your key and DSN will not be printed.")
    groq_key = ask("your new Groq API key", "gsk_")
    sentry_dsn = ask("your Sentry DSN", "https://")
    env_path = Path(__file__).with_name(".env")
    env_path.write_text(
        f"GROQ_API_KEY={groq_key}\nSENTRY_DSN={sentry_dsn}\n", encoding="utf-8"
    )
    try:
        os.chmod(env_path, 0o600)
    except OSError:
        pass
    print("Done: .env created. Now run:")
    print("python3 agent.py --mode compare --model groq")


if __name__ == "__main__":
    main()
