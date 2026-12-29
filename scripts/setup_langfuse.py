"""Generate secrets for the self-hosted Langfuse stack and the gateway's .env.

Creates (only if missing, never overwrites):
  infra/langfuse/.env  random passwords/keys for Postgres, ClickHouse, Redis, MinIO, Langfuse,
                       plus a headless-initialized org, project, API keys and admin user
  .env                 gateway settings with the matching Langfuse API keys

Usage: uv run python scripts/setup_langfuse.py
"""

import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LANGFUSE_ENV = ROOT / "infra" / "langfuse" / ".env"
GATEWAY_ENV = ROOT / ".env"
IMAGE_TAG = "4.106.0"


def pw(n: int = 24) -> str:
    return secrets.token_urlsafe(n)


def main() -> None:
    if LANGFUSE_ENV.exists():
        print(f"{LANGFUSE_ENV} exists, leaving it unchanged.")
        lines = dict(line.split("=", 1) for line in LANGFUSE_ENV.read_text().splitlines()
                     if "=" in line and not line.startswith("#"))
        public_key = lines["LANGFUSE_INIT_PROJECT_PUBLIC_KEY"]
        secret_key = lines["LANGFUSE_INIT_PROJECT_SECRET_KEY"]
    else:
        pg, minio = pw(), pw()
        public_key = f"pk-lf-{secrets.token_hex(16)}"
        secret_key = f"sk-lf-{secrets.token_hex(16)}"
        admin_password = pw(12)
        env = {
            "LANGFUSE_IMAGE_TAG": IMAGE_TAG,
            "TELEMETRY_ENABLED": "false",
            "NEXTAUTH_SECRET": pw(32),
            "SALT": pw(32),
            "ENCRYPTION_KEY": secrets.token_hex(32),
            "POSTGRES_PASSWORD": pg,
            "DATABASE_URL": f"postgresql://postgres:{pg}@postgres:5432/postgres",
            "CLICKHOUSE_PASSWORD": pw(),
            "REDIS_AUTH": pw(),
            "MINIO_ROOT_PASSWORD": minio,
            "LANGFUSE_S3_EVENT_UPLOAD_SECRET_ACCESS_KEY": minio,
            "LANGFUSE_S3_MEDIA_UPLOAD_SECRET_ACCESS_KEY": minio,
            "LANGFUSE_S3_BATCH_EXPORT_SECRET_ACCESS_KEY": minio,
            # Headless init: org, project, API keys and a local admin user on first start.
            "LANGFUSE_INIT_ORG_ID": "lumora",
            "LANGFUSE_INIT_ORG_NAME": "Lumora Group",
            "LANGFUSE_INIT_PROJECT_ID": "privacy-llm-gateway",
            "LANGFUSE_INIT_PROJECT_NAME": "privacy-llm-gateway",
            "LANGFUSE_INIT_PROJECT_PUBLIC_KEY": public_key,
            "LANGFUSE_INIT_PROJECT_SECRET_KEY": secret_key,
            "LANGFUSE_INIT_USER_EMAIL": "admin@lumora.local",
            "LANGFUSE_INIT_USER_NAME": "Local Admin",
            "LANGFUSE_INIT_USER_PASSWORD": admin_password,
        }
        LANGFUSE_ENV.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
        print(f"Created {LANGFUSE_ENV}")
        print("Langfuse UI login: admin@lumora.local, password: LANGFUSE_INIT_USER_PASSWORD "
              f"in {LANGFUSE_ENV}")

    if GATEWAY_ENV.exists():
        print(f"{GATEWAY_ENV} exists, leaving it unchanged.")
        return
    GATEWAY_ENV.write_text(
        "# LLM provider (OpenAI-compatible)\n"
        "LLM_BASE_URL=https://api.tokenfactory.nebius.com/v1/\n"
        "LLM_API_KEY=\n"
        "LLM_MODEL=deepseek-ai/DeepSeek-V4.1-Flash-1017-fast\n"
        "\n# Langfuse (self-hosted, see infra/langfuse)\n"
        "LANGFUSE_HOST=http://localhost:3000\n"
        f"LANGFUSE_PUBLIC_KEY={public_key}\n"
        f"LANGFUSE_SECRET_KEY={secret_key}\n"
    )
    print(f"Created {GATEWAY_ENV} (fill in LLM_API_KEY)")


if __name__ == "__main__":
    main()
