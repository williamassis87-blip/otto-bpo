import os

import pytest
from sqlalchemy import text

from app import audit
from app.services.importacao import importar_lote
from app.models import OrigemImportacao
from tests.nfe_factory import nfe_xml


def test_cadeia_integra_e_detecta_adulteracao(db, restaurante, admin):
    importar_lote(db, [("a.xml", nfe_xml())], OrigemImportacao.UPLOAD, admin)
    audit.registrar(db, "teste", admin)
    db.commit()
    ok, _ = audit.verificar_cadeia(db)
    assert ok
    if db.get_bind().dialect.name == "postgresql":
        pytest.skip("No PostgreSQL o trigger impede a adulteração (testado abaixo).")
    db.execute(text("UPDATE audit_log SET acao='alterado' WHERE id=1"))
    db.commit()
    ok, falha = audit.verificar_cadeia(db)
    assert not ok and falha == 1


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requer PostgreSQL")
def test_postgres_bloqueia_update_e_delete_no_audit(db, admin):
    audit.registrar(db, "teste", admin)
    db.commit()
    for sql in ("UPDATE audit_log SET acao='x'", "DELETE FROM audit_log", "TRUNCATE audit_log"):
        with pytest.raises(Exception, match="somente inclusão"):
            db.execute(text(sql))
        db.rollback()


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requer PostgreSQL")
def test_postgres_bloqueia_alterar_xml_original(db, restaurante):
    importar_lote(db, [("a.xml", nfe_xml())], OrigemImportacao.UPLOAD)
    with pytest.raises(Exception, match="somente inclusão"):
        db.execute(text("UPDATE xml_arquivos SET conteudo = 'x'"))
    db.rollback()
