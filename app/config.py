"""Configuração da aplicação, lida de variáveis de ambiente (ou arquivo .env)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal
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


def _url_banco(url: str) -> str:
    """Provedores (Railway, Heroku...) entregam postgres:// ou postgresql://; o driver usado é o psycopg 3."""
    for prefixo in ("postgres://", "postgresql://"):
        if url.startswith(prefixo):
            return "postgresql+psycopg://" + url[len(prefixo):]
    return url


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).lower() in {"1", "true", "yes", "sim"}


@dataclass(frozen=True)
class Settings:
    app_name: str = "BPO IMPORTADOR INTELIGENTE"
    database_url: str = field(
        default_factory=lambda: _url_banco(
            os.getenv("DATABASE_URL", "postgresql+psycopg://bpo:bpo@localhost:5432/bpo_importador")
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

    # BPO Guard (Fase 3) — limites das regras
    guard_tolerancia: Decimal = field(default_factory=lambda: Decimal(os.getenv("GUARD_TOLERANCIA", "0.01")))
    guard_dias_emissao_antiga: int = field(default_factory=lambda: int(os.getenv("GUARD_DIAS_EMISSAO_ANTIGA", "60")))
    guard_horas_emissao_futura: int = field(default_factory=lambda: int(os.getenv("GUARD_HORAS_EMISSAO_FUTURA", "2")))
    guard_historico_minimo: int = field(default_factory=lambda: int(os.getenv("GUARD_HISTORICO_MINIMO", "3")))
    guard_historico_maximo: int = field(default_factory=lambda: int(os.getenv("GUARD_HISTORICO_MAXIMO", "20")))
    guard_preco_alerta: Decimal = field(default_factory=lambda: Decimal(os.getenv("GUARD_PRECO_ALERTA", "0.25")))
    guard_preco_alto: Decimal = field(default_factory=lambda: Decimal(os.getenv("GUARD_PRECO_ALTO", "0.50")))
    guard_quantidade_fator: Decimal = field(default_factory=lambda: Decimal(os.getenv("GUARD_QUANTIDADE_FATOR", "3")))
    guard_quantidade_fator_alto: Decimal = field(
        default_factory=lambda: Decimal(os.getenv("GUARD_QUANTIDADE_FATOR_ALTO", "5"))
    )

    # Consulta oficial à SEFAZ (NFeConsultaProtocolo4) com certificado A1 do BPO.
    # Sem SEFAZ_CERT_PEM/SEFAZ_KEY_PEM a consulta fica desativada e as notas
    # ficam com situação "não verificada" (não podem ser aprovadas na Fase 4).
    sefaz_ambiente: str = field(default_factory=lambda: os.getenv("SEFAZ_AMBIENTE", "1"))  # 1 produção, 2 homologação
    sefaz_cert_pem: str = field(default_factory=lambda: os.getenv("SEFAZ_CERT_PEM", ""))
    sefaz_key_pem: str = field(default_factory=lambda: os.getenv("SEFAZ_KEY_PEM", ""))
    sefaz_key_senha: str = field(default_factory=lambda: os.getenv("SEFAZ_KEY_SENHA", ""))
    sefaz_ca_bundle: str = field(default_factory=lambda: os.getenv("SEFAZ_CA_BUNDLE", ""))
    sefaz_timeout: int = field(default_factory=lambda: int(os.getenv("SEFAZ_TIMEOUT", "20")))

    # OCR Fiscal (notinhas)
    ocr_max_bytes: int = field(default_factory=lambda: int(os.getenv("OCR_MAX_BYTES", str(15 * 1024 * 1024))))
    ocr_max_arquivos: int = field(default_factory=lambda: int(os.getenv("OCR_MAX_ARQUIVOS", "10")))
    notinha_dias_antiga: int = field(default_factory=lambda: int(os.getenv("NOTINHA_DIAS_ANTIGA", "45")))
    produtos_vinculo_automatico: bool = field(default_factory=lambda: _bool("PRODUTOS_VINCULO_AUTOMATICO", True))

    @property
    def sefaz_configurada(self) -> bool:
        return bool(self.sefaz_cert_pem and self.sefaz_key_pem)


settings = Settings()
