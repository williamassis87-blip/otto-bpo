"""Configuração da aplicação, lida de variáveis de ambiente (ou arquivo .env)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    """Carrega um .env simples (CHAVE=valor) sem sobrescrever variáveis já definidas."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).lower() in {"1", "true", "yes", "sim"}


@dataclass(frozen=True)
class Settings:
    app_name: str = "BPO IMPORTADOR INTELIGENTE"
    database_url: str = field(
        default_factory=lambda: os.getenv(
            "DATABASE_URL", "postgresql+psycopg://bpo:bpo@localhost:5432/bpo_importador"
        )
    )
    secret_key: str = field(default_factory=lambda: os.getenv("SECRET_KEY", ""))
    cookie_secure: bool = field(default_factory=lambda: _bool("COOKIE_SECURE", True))
    session_max_age: int = field(default_factory=lambda: int(os.getenv("SESSION_MAX_AGE", "28800")))

    # Limites de importação (proteção contra arquivos maliciosos)
    max_xml_bytes: int = field(default_factory=lambda: int(os.getenv("MAX_XML_BYTES", str(5 * 1024 * 1024))))
    max_files_per_batch: int = field(default_factory=lambda: int(os.getenv("MAX_FILES_PER_BATCH", "500")))
    max_zip_bytes: int = field(default_factory=lambda: int(os.getenv("MAX_ZIP_BYTES", str(100 * 1024 * 1024))))
    max_zip_uncompressed: int = field(
        default_factory=lambda: int(os.getenv("MAX_ZIP_UNCOMPRESSED", str(500 * 1024 * 1024)))
    )

    # Login
    max_login_failures: int = field(default_factory=lambda: int(os.getenv("MAX_LOGIN_FAILURES", "5")))
    lockout_minutes: int = field(default_factory=lambda: int(os.getenv("LOCKOUT_MINUTES", "15")))

    # Pasta monitorada
    watch_dir: str = field(default_factory=lambda: os.getenv("WATCH_DIR", "./entrada_xml"))

    # E-mail (IMAP)
    imap_host: str = field(default_factory=lambda: os.getenv("IMAP_HOST", ""))
    imap_port: int = field(default_factory=lambda: int(os.getenv("IMAP_PORT", "993")))
    imap_user: str = field(default_factory=lambda: os.getenv("IMAP_USER", ""))
    imap_password: str = field(default_factory=lambda: os.getenv("IMAP_PASSWORD", ""))
    imap_folder: str = field(default_factory=lambda: os.getenv("IMAP_FOLDER", "INBOX"))


settings = Settings()
