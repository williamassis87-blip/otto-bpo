from sqlalchemy import select

from app.models import AuditLog, NotaFiscal, Usuario
from tests.conftest import csrf, login, token_logado
from tests.nfe_factory import nfe_xml


def test_rotas_protegidas_redirecionam(client):
    for url in ("/", "/notas", "/importar", "/auditoria", "/configuracoes"):
        r = client.get(url, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"


def test_login_e_dashboard(client, admin):
    assert login(client, admin.email).status_code == 303
    html = client.get("/").text
    assert "XML recebidos" in html and "Em quarentena" in html and "Valor processado" in html


def test_login_senha_errada_e_bloqueio(client, db, admin):
    for _ in range(5):
        r = login(client, admin.email, "errada-errada")
        assert "inválidos" in r.text
    r = login(client, admin.email)  # senha certa, mas bloqueado
    assert "bloqueado" in r.text
    db.expire_all()
    acoes = [a for a in db.execute(select(AuditLog.acao)).scalars()]
    assert acoes.count("login.falha") == 5 and "login.bloqueado" in acoes


def test_post_sem_csrf_e_recusado(client, admin):
    r = client.post("/login", data={"email": admin.email, "senha": "SenhaForte#2026"}, follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/", follow_redirects=False).status_code == 303  # não logou


def test_upload_pela_tela(client, db, restaurante, analista):
    login(client, analista.email)
    token = token_logado(client)
    files = [("arquivos", ("a.xml", nfe_xml(numero="1"), "application/xml")),
             ("arquivos", ("b.xml", nfe_xml(numero="2"), "application/xml"))]
    r = client.post("/importar", files=files, data={"csrf_token": token})
    assert r.status_code == 200 and "Importados" in r.text
    assert db.execute(select(NotaFiscal)).scalars().all().__len__() == 2
    fila = client.get("/notas").text
    assert "DISTRIBUIDORA DE BEBIDAS EXEMPLO" in fila and "Cantina Exemplo" in fila
    nota_id = db.execute(select(NotaFiscal.id)).scalars().first()
    detalhe = client.get(f"/notas/{nota_id}").text
    assert "COCA-COLA PET 2L" in detalhe and "Baixar XML original" in detalhe
    xml = client.get(f"/notas/{nota_id}/xml")
    assert xml.status_code == 200 and xml.content.startswith(b"<?xml")


def test_restaurante_ve_so_suas_notas_e_nao_importa(client, db, restaurante, usuario_restaurante, analista):
    from app.models import OrigemImportacao
    from app.services.importacao import importar_lote

    importar_lote(db, [("meu.xml", nfe_xml(numero="1")),
                       ("outro.xml", nfe_xml(numero="2", dest_cnpj="99888777000166", dest_nome="OUTRO REST"))],
                  OrigemImportacao.UPLOAD)
    outra = db.execute(select(NotaFiscal).where(NotaFiscal.numero == "2")).scalar_one()
    login(client, usuario_restaurante.email)
    assert "1 nota(s)" in client.get("/notas").text
    assert "não encontrada" in client.get(f"/notas/{outra.id}").text
    assert client.get(f"/notas/{outra.id}/xml").status_code == 404
    assert client.get("/importar").status_code == 403
    assert client.get("/auditoria").status_code == 403


def test_admin_cria_usuario_e_restaurante(client, db, admin):
    login(client, admin.email)
    token = token_logado(client)
    r = client.post("/restaurantes", data={"cnpj": "12.345.678/0001-95", "razao_social": "NOVO REST LTDA",
                                           "nome_fantasia": "Novo", "csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303
    r = client.post("/configuracoes/usuarios", data={"nome": "Ana", "email": "ana@bpo.com.br", "senha": "curta",
                                                     "perfil": "bpo", "restaurante_id": "", "csrf_token": token})
    assert "10 caracteres" in r.text
    client.post("/configuracoes/usuarios", data={"nome": "Ana", "email": "ana@bpo.com.br", "senha": "SenhaLonga#123",
                                                 "perfil": "bpo", "restaurante_id": "", "csrf_token": token})
    assert db.execute(select(Usuario).where(Usuario.email == "ana@bpo.com.br")).scalar_one()


def test_auditoria_mostra_cadeia_integra(client, admin):
    login(client, admin.email)
    html = client.get("/auditoria").text
    assert "Cadeia de auditoria íntegra" in html and "login.sucesso" in html


def test_cabecalhos_de_seguranca(client):
    r = client.get("/login")
    assert r.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in r.headers["content-security-policy"]
