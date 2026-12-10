"""Ambiente do Alembic.

Usa a conexão recebida em `config.attributes["connection"]` quando existir
(é assim que `app.cli.init_db` e os testes chamam as migrações); caso
contrário conecta em DATABASE_URL.
"""
from __future__ import annotations

from logging.config import fileConfig

from alembic import context

from app import models  # noqa: F401  (registra as tabelas no metadata)
from app.config import settings
from app.database import Base, make_engine

config = context.config
if config.config_file_name and not config.attributes.get("connection"):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _configurar(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=connection.dialect.name == "sqlite",  # SQLite não tem ALTER completo
        compare_type=True,
    )


def run_migrations_offline() -> None:
    context.configure(url=settings.database_url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    conexao = config.attributes.get("connection")
    if conexao is not None:
        _configurar(conexao)
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = make_engine()
    with engine.connect() as connection:
        _configurar(connection)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
