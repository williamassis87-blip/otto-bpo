"""Migrações (Alembic): esquema = modelos, banco legado das Fases 1-2, ida e volta."""
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from app.cli import _alembic_config, init_db
from app.database import Base


def test_esquema_migrado_igual_aos_modelos(engine):
    with engine.connect() as conn:
        diferencas = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
    assert diferencas == []


def test_banco_legado_sem_alembic_e_marcado_e_atualizado(engine):
    """Simula o banco de produção das Fases 1-2 (criado por create_all, sem alembic_version)."""
    with engine.begin() as conn:
        command.downgrade(_alembic_config(conn), "0001")
        conn.execute(text("DROP TABLE alembic_version"))
        conn.execute(text("INSERT INTO restaurantes (cnpj, razao_social, ativo, criado_em) "
                          "VALUES ('12345678000199', 'LEGADO LTDA', true, CURRENT_TIMESTAMP)"))
    assert "sefaz_situacao" not in {c["name"] for c in inspect(engine).get_columns("notas_fiscais")}

    init_db(engine, quiet=True)

    insp = inspect(engine)
    assert "sefaz_situacao" in {c["name"] for c in insp.get_columns("notas_fiscais")}
    assert "consultas_sefaz" in insp.get_table_names()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT razao_social FROM restaurantes")).scalar() == "LEGADO LTDA"
        head = ScriptDirectory.from_config(_alembic_config(conn)).get_current_head()
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == head


def test_init_db_idempotente(engine):
    init_db(engine, quiet=True)
    init_db(engine, quiet=True)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM alembic_version")).scalar() == 1


def test_admin_inicial_so_quando_nao_ha_usuarios(engine, monkeypatch):
    from sqlalchemy.orm import Session

    from app.config import _url_banco
    from app.models import Usuario

    assert _url_banco("postgres://u:s@h:5432/db") == "postgresql+psycopg://u:s@h:5432/db"
    assert _url_banco("postgresql+psycopg://u@h/db") == "postgresql+psycopg://u@h/db"
    monkeypatch.setenv("ADMIN_INICIAL_EMAIL", "Admin@Exemplo.com.br")
    monkeypatch.setenv("ADMIN_INICIAL_SENHA", "SenhaInicial#2026")
    init_db(engine, quiet=True)
    init_db(engine, quiet=True)
    with Session(engine) as db:
        usuarios = db.query(Usuario).all()
    assert [(u.email, u.perfil.value) for u in usuarios] == [("admin@exemplo.com.br", "admin")]
