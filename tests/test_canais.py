import os
import time
from email.message import EmailMessage

from sqlalchemy import select

from app.models import ArquivoRecebido, NotaFiscal, OrigemImportacao
from app.services.email_imap import buscar_emails, processar_mensagem
from app.services.pasta_monitorada import varrer_pasta
from tests.nfe_factory import nfe_xml


def test_pasta_monitorada(db, restaurante, tmp_path):
    (tmp_path / "boa.xml").write_bytes(nfe_xml(numero="1"))
    (tmp_path / "ruim.xml").write_bytes(b"<lixo")
    (tmp_path / "ignorar.pdf").write_bytes(b"%PDF")
    antigo = time.time() - 60
    for f in tmp_path.iterdir():
        os.utime(f, (antigo, antigo))
    resumo = varrer_pasta(db, tmp_path)
    assert resumo == {"arquivos": 2, "importados": 1, "duplicados": 0, "erros": 1}
    assert list((tmp_path / "processados").rglob("boa.xml"))
    assert list((tmp_path / "erros").rglob("ruim.xml"))
    assert (tmp_path / "ignorar.pdf").exists()
    nota = db.execute(select(NotaFiscal)).scalar_one()
    assert nota.origem == OrigemImportacao.PASTA


def test_pasta_ignora_arquivo_sendo_copiado(db, restaurante, tmp_path):
    (tmp_path / "nova.xml").write_bytes(nfe_xml())
    assert varrer_pasta(db, tmp_path)["arquivos"] == 0


def _email(anexos):
    msg = EmailMessage()
    msg["From"] = "Fornecedor <nfe@fornecedor.com.br>"
    msg["Subject"] = "NF-e 1234"
    msg.set_content("Segue nota")
    for nome, dados in anexos:
        msg.add_attachment(dados, maintype="application", subtype="xml", filename=nome)
    return msg.as_bytes()


def test_email_importa_anexos_e_guarda_remetente(db, restaurante):
    res = processar_mensagem(db, _email([("nfe.xml", nfe_xml())]))
    assert res["importados"] == 1
    arq = db.execute(select(ArquivoRecebido)).scalar_one()
    assert "nfe@fornecedor.com.br" in arq.remetente and arq.origem == OrigemImportacao.EMAIL


def test_buscar_emails_com_imap_falso(db, restaurante, monkeypatch):
    from app import config

    monkeypatch.setattr(config.settings.__class__, "imap_host", "imap.teste", raising=False)
    import app.services.email_imap as mod

    monkeypatch.setattr(mod, "settings", type("S", (), {"imap_host": "imap.teste", "imap_port": 993,
                                                        "imap_user": "u", "imap_password": "p", "imap_folder": "INBOX"})())
    bruto = _email([("nfe.xml", nfe_xml())])

    class ImapFalso:
        marcados = []

        def login(self, u, p): pass
        def select(self, pasta): return "OK", [b"1"]
        def search(self, *a): return "OK", [b"1"]
        def fetch(self, num, partes): return "OK", [(b"1 (RFC822)", bruto)]
        def store(self, num, op, flag): self.marcados.append(num)
        def logout(self): pass

    falso = ImapFalso()
    resultados = buscar_emails(db, cliente_factory=lambda: falso)
    assert resultados[0]["importados"] == 1 and falso.marcados == [b"1"]
