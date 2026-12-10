"""Tela Conferência fiscal e ações do BPO Guard pela interface web."""
import re

from sqlalchemy import select

from app.models import AuditLog, NotaFiscal, Ocorrencia, OrigemImportacao, Perfil, StatusNota
from app.services.importacao import importar_lote
from tests.conftest import _usuario, login, token_logado
from tests.nfe_factory import nfe_xml


def _quarentena(db):
    """Nota em quarentena só por XML divergente com a mesma chave (resolvível)."""
    importar_lote(db, [("a.xml", nfe_xml())], OrigemImportacao.UPLOAD)
    importar_lote(db, [("b.xml", nfe_xml(itens=[("1", "WHISKY", "UN", "10", "199.90")]))], OrigemImportacao.UPLOAD)
    nota = db.execute(select(NotaFiscal)).scalar_one()
    assert nota.status == StatusNota.QUARENTENA
    return nota


def _aviso(html):
    m = re.search(r'<div class="alerta (\w+)">(.*?)</div>', html, re.S)
    return (m.group(1), m.group(2)) if m else None


def test_fila_de_conferencia(client, db, restaurante, analista):
    nota = _quarentena(db)
    login(client, analista.email)
    html = client.get("/conferencia").text
    assert f"/notas/{nota.id}" in html and "Outro XML com a mesma chave" in html
    assert "Consulta à SEFAZ desligada" in html
    assert 'href="/conferencia"' in client.get("/").text  # menu sem o selo de fase futura
    filtrada = client.get("/conferencia?codigo=XML_DIVERGENTE_MESMA_CHAVE").text
    assert f"/notas/{nota.id}" in filtrada
    assert f"/notas/{nota.id}" not in client.get("/conferencia?nivel=baixo").text


def test_resolver_e_liberar_pela_tela(client, db, restaurante, analista):
    nota = _quarentena(db)
    oc = db.execute(select(Ocorrencia).where(Ocorrencia.codigo == "XML_DIVERGENTE_MESMA_CHAVE")).scalar_one()
    login(client, analista.email)
    token = token_logado(client)

    r = client.post(f"/notas/{nota.id}/liberar", data={"csrf_token": token})
    assert _aviso(r.text) == ("erro", "Liberação recusada: 1 ocorrência(s) de risco alto/crítico pendente(s).")

    r = client.post(f"/notas/{nota.id}/ocorrencias/{oc.id}/resolver", data={"justificativa": "curta", "csrf_token": token})
    assert _aviso(r.text)[0] == "erro" and "15 caracteres" in r.text
    r = client.post(f"/notas/{nota.id}/ocorrencias/{oc.id}/resolver",
                    data={"justificativa": "Original conferido com o fornecedor por telefone.", "csrf_token": token})
    assert _aviso(r.text)[0] == "ok" and "Resolvida por Analista" in r.text

    r = client.post(f"/notas/{nota.id}/liberar", data={"csrf_token": token})
    assert "liberada da quarentena" in _aviso(r.text)[1]
    db.expire_all()
    assert db.get(NotaFiscal, nota.id).status == StatusNota.AGUARDANDO_RESTAURANTE
    assert "Nenhuma nota em quarentena" in client.get("/conferencia").text


def test_bloquear_reanalisar_e_sefaz_pela_tela(client, db, restaurante, analista):
    nota = _quarentena(db)
    login(client, analista.email)
    token = token_logado(client)
    r = client.post(f"/notas/{nota.id}/reanalisar", data={"csrf_token": token})
    assert "Reanálise concluída" in r.text
    r = client.post(f"/notas/{nota.id}/consultar-sefaz", data={"csrf_token": token})
    assert _aviso(r.text)[0] == "erro" and "certificado A1" in r.text
    r = client.post(f"/notas/{nota.id}/bloquear", data={"motivo": "Fornecedor confirmou fraude no XML.",
                                                      "csrf_token": token})
    assert "Nota bloqueada" in r.text and "Fornecedor confirmou fraude" in r.text
    assert "Liberar da quarentena" not in r.text and "Resolver com justificativa" not in r.text
    db.expire_all()
    acoes = db.execute(select(AuditLog.acao)).scalars().all()
    assert {"guard.analise", "guard.nota_bloqueada"} <= set(acoes)


def test_acoes_exigem_csrf_e_perfil(client, db, restaurante, usuario_restaurante):
    nota = _quarentena(db)
    oc = nota.ocorrencias[0]
    auditor = _usuario(db, "auditor@bpo.com.br", Perfil.AUDITOR)

    login(client, auditor.email)
    token = token_logado(client)
    assert client.get("/conferencia").status_code == 200  # auditor lê
    detalhe = client.get(f"/notas/{nota.id}").text
    assert "Resolver com justificativa" not in detalhe and "Bloquear nota" not in detalhe
    for url, dados in ((f"/notas/{nota.id}/ocorrencias/{oc.id}/resolver", {"justificativa": "x" * 20}),
                       (f"/notas/{nota.id}/liberar", {}), (f"/notas/{nota.id}/bloquear", {"motivo": "x" * 20}),
                       (f"/notas/{nota.id}/reanalisar", {}), (f"/notas/{nota.id}/consultar-sefaz", {})):
        assert client.post(url, data={**dados, "csrf_token": token}).status_code == 403
    client.post("/logout", data={"csrf_token": token})

    login(client, usuario_restaurante.email)
    assert client.get("/conferencia").status_code == 403

    client.post("/logout", data={"csrf_token": token_logado(client)})
    analista = _usuario(db, "outro@bpo.com.br", Perfil.BPO)
    login(client, analista.email)
    r = client.post(f"/notas/{nota.id}/bloquear", data={"motivo": "x" * 20}, follow_redirects=False)
    assert r.status_code == 303  # sem CSRF: recusado
    db.expire_all()
    assert db.get(NotaFiscal, nota.id).status == StatusNota.QUARENTENA


def test_ocorrencia_de_outra_nota_e_recusada(client, db, restaurante, analista):
    nota = _quarentena(db)
    importar_lote(db, [("c.xml", nfe_xml(numero="9", cnf="99999999"))], OrigemImportacao.UPLOAD)
    outra = db.execute(select(NotaFiscal).where(NotaFiscal.numero == "9")).scalar_one()
    oc = nota.ocorrencias[0]
    login(client, analista.email)
    r = client.post(f"/notas/{outra.id}/ocorrencias/{oc.id}/resolver",
                    data={"justificativa": "Tentando resolver pela nota errada.", "csrf_token": token_logado(client)})
    assert "Ocorrência não encontrada" in r.text


def test_api_mostra_guard(client, db, restaurante, analista):
    nota = _quarentena(db)
    r = client.post("/api/v1/auth/login", json={"email": analista.email, "senha": "SenhaForte#2026"})
    assert r.status_code == 200
    d = client.get(f"/api/v1/notas/{nota.id}").json()
    assert d["status"] == "quarentena" and d["sefaz"]["situacao"] == "nao_verificada"
    assert any(o["codigo"] == "XML_DIVERGENTE_MESMA_CHAVE" and not o["resolvida"] for o in d["ocorrencias"])


def test_homologar_fornecedor_e_cadastrar_restaurante_reanalisam(client, db, admin):
    importar_lote(db, [("x.xml", nfe_xml(dest_cnpj="12345678000195"))], OrigemImportacao.UPLOAD)
    nota = db.execute(select(NotaFiscal)).scalar_one()
    assert {"DESTINATARIO_DESCONHECIDO", "FORNECEDOR_NAO_HOMOLOGADO"} <= {o.codigo for o in nota.ocorrencias}
    login(client, admin.email)
    token = token_logado(client)
    client.post(f"/fornecedores/{nota.fornecedor_id}/homologar", data={"csrf_token": token})
    client.post("/restaurantes", data={"cnpj": "12.345.678/0001-95", "razao_social": "NOVO LTDA", "nome_fantasia": "",
                                       "csrf_token": token})
    db.expire_all()
    nota = db.get(NotaFiscal, nota.id)
    superadas = {o.codigo for o in nota.ocorrencias if o.superada}
    assert {"DESTINATARIO_DESCONHECIDO", "FORNECEDOR_NAO_HOMOLOGADO"} <= superadas
    assert nota.restaurante_id is not None
    assert nota.status == StatusNota.QUARENTENA  # continua: a saída é sempre por liberação humana
