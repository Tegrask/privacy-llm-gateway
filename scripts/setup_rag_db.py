"""Generate passwords for the RAG database and add the connection strings to .env.

Two roles, on purpose:
  rag_owner  creates the schema and ingests documents (database owner, bypasses RLS)
  rag_app    used by the running gateway: SELECT only, NOBYPASSRLS, so every query it makes
             is filtered by Postgres row-level security

Creates infra/rag/.env (never overwrites) and appends RAG_OWNER_DSN / RAG_APP_DSN to .env.
Usage: uv run python scripts/setup_rag_db.py
"""

import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAG_ENV = ROOT / "infra" / "rag" / ".env"
GATEWAY_ENV = ROOT / ".env"
PORT = 5434


def read_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    return dict(line.split("=", 1) for line in path.read_text().splitlines()
                if "=" in line and not line.startswith("#"))


def main() -> None:
    env = read_env(RAG_ENV)
    if env:
        print(f"{RAG_ENV} exists, leaving it unchanged.")
    else:
        env = {"RAG_OWNER_PASSWORD": secrets.token_urlsafe(24),
               "RAG_APP_PASSWORD": secrets.token_urlsafe(24)}
        RAG_ENV.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
        print(f"Created {RAG_ENV}")

    gateway = read_env(GATEWAY_ENV)
    additions = {
        "RAG_OWNER_DSN": f"postgresql://rag_owner:{env['RAG_OWNER_PASSWORD']}@127.0.0.1:{PORT}/lumora_rag",
        "RAG_APP_DSN": f"postgresql://rag_app:{env['RAG_APP_PASSWORD']}@127.0.0.1:{PORT}/lumora_rag",
        "RAG_APP_PASSWORD": env["RAG_APP_PASSWORD"],
    }
    missing = {k: v for k, v in additions.items() if k not in gateway}
    if missing:
        with GATEWAY_ENV.open("a") as f:
            f.write("\n# RAG document store (see infra/rag)\n")
            f.writelines(f"{k}={v}\n" for k, v in missing.items())
        print(f"Added {', '.join(missing)} to {GATEWAY_ENV}")


if __name__ == "__main__":
    main()
