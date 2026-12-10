from tests.nfe_factory import nfe_xml


def _login_api(client, email):
    r = client.post("/api/v1/auth/login", json={"email": email, "senha": "SenhaForte#2026"})
    assert r.status_code == 200
    return r.json()["csrf_token"]


def test_api_exige_login(client):
    assert client.get("/api/v1/notas").status_code == 401
    assert client.get("/api/v1/health").json() == {"status": "ok"}


def test_api_importa_lista_e_detalha(client, restaurante, analista):
    token = _login_api(client, analista.email)
    files = [("arquivos", ("a.xml", nfe_xml(), "application/xml"))]
    assert client.post("/api/v1/importacao", files=files).status_code == 403  # sem CSRF
    r = client.post("/api/v1/importacao", files=files, headers={"X-CSRF-Token": token})
    assert r.status_code == 200 and r.json()["importados"] == 1
    nota_id = r.json()["arquivos"][0]["nota_id"]
    lista = client.get("/api/v1/notas?status=aguardando_restaurante").json()  # já passou pelo BPO Guard
    assert lista["total"] == 1
    d = client.get(f"/api/v1/notas/{nota_id}").json()
    assert d["valores"]["total"] == "287.70" and len(d["itens"]) == 2
    assert d["itens"][0]["descricao"] == "COCA-COLA PET 2L"
    dash = client.get("/api/v1/dashboard").json()
    assert dash["total_notas"] == 1 and dash["valor_total"] == "287.70"


def test_api_restaurante_nao_importa(client, usuario_restaurante):
    token = _login_api(client, usuario_restaurante.email)
    r = client.post("/api/v1/importacao", files=[("arquivos", ("a.xml", nfe_xml(), "application/xml"))],
                    headers={"X-CSRF-Token": token})
    assert r.status_code == 403
