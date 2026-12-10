"""Consulta à SEFAZ: mensagem, interpretação do retorno, serviço e cliente com TLS mútuo.

As respostas usadas aqui seguem o leiaute retConsSitNFe 4.00 do Manual de
Orientação do Contribuinte. O cliente é testado contra um servidor HTTPS local
que exige certificado de cliente — isso valida a montagem do TLS mútuo e da
mensagem, não substitui a homologação real na SEFAZ (veja docs/sefaz.md).
"""
import json
import os
import shutil
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from lxml import etree
from sqlalchemy import select, text

from app import guard
from app.guard import sefaz
from app.models import AuditLog, ConsultaSefaz, NotaFiscal, OrigemImportacao, SituacaoSefaz, StatusNota
from app.services.importacao import importar_lote
from tests.nfe_factory import nfe_xml

NS = "http://www.portalfiscal.inf.br/nfe"


def resposta(chave, cstat="100", motivo="Autorizado o uso da NF-e", eventos=(), soap=True) -> bytes:
    prot = ""
    if cstat in ("100", "150", "101", "151"):
        prot = (f'<protNFe versao="4.00"><infProt><tpAmb>1</tpAmb><verAplic>SP_NFE_PL009_V4</verAplic>'
                f"<chNFe>{chave}</chNFe><dhRecbto>2026-12-08T10:31:02-03:00</dhRecbto><nProt>135260000000001</nProt>"
                f"<digVal>abc=</digVal><cStat>100</cStat><xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>")
    evs = "".join(
        f'<procEventoNFe versao="1.00"><evento versao="1.00"><infEvento Id="ID{tp}{chave}01"><cOrgao>35</cOrgao>'
        f"<tpAmb>1</tpAmb><CNPJ>44555666000199</CNPJ><chNFe>{chave}</chNFe><dhEvento>2026-12-09T09:00:00-03:00</dhEvento>"
        f"<tpEvento>{tp}</tpEvento><nSeqEvento>1</nSeqEvento><verEvento>1.00</verEvento></infEvento></evento>"
        f'<retEvento versao="1.00"><infEvento><tpAmb>1</tpAmb><verAplic>AN</verAplic><cOrgao>91</cOrgao>'
        f"<cStat>{st}</cStat><xMotivo>Evento registrado e vinculado a NF-e</xMotivo><chNFe>{chave}</chNFe>"
        f"<tpEvento>{tp}</tpEvento><xEvento>Evento</xEvento><nSeqEvento>1</nSeqEvento>"
        f"<dhRegEvento>2026-12-09T09:00:05-03:00</dhRegEvento><nProt>89126000000000{tp[-1]}</nProt></infEvento>"
        f"</retEvento></procEventoNFe>"
        for tp, st in eventos
    )
    ret = (f'<retConsSitNFe xmlns="{NS}" versao="4.00"><tpAmb>1</tpAmb><verAplic>SP_NFE_PL009_V4</verAplic>'
           f"<cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo><cUF>35</cUF>"
           f"<dhRecbto>2026-12-10T10:00:00-03:00</dhRecbto><chNFe>{chave}</chNFe>{prot}{evs}</retConsSitNFe>")
    if not soap:
        return ret.encode()
    return ('<?xml version="1.0" encoding="utf-8"?><soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope">'
            f'<soap:Body><nfeResultMsg xmlns="http://www.portalfiscal.inf.br/nfe/wsdl/NFeConsultaProtocolo4">{ret}'
            "</nfeResultMsg></soap:Body></soap:Envelope>").encode()


class ClienteDeTeste:
    """Dublê de teste: devolve respostas no leiaute oficial, passando pelo mesmo interpretador."""

    def __init__(self, *respostas):
        self.respostas = list(respostas)
        self.chamadas = []

    def consultar(self, chave):
        self.chamadas.append(chave)
        conteudo = self.respostas.pop(0)
        if isinstance(conteudo, sefaz.RespostaSefaz):
            return conteudo
        return sefaz.interpretar_resposta(conteudo(chave), chave, "SEFAZ SP (teste)")


def _nota(db, **kw):
    r = importar_lote(db, [("n.xml", nfe_xml(**kw))], OrigemImportacao.UPLOAD)
    return db.get(NotaFiscal, r.arquivos[0].nota_id)


def _codigos(nota, pendentes=True):
    return {o.codigo for o in nota.ocorrencias if not (pendentes and o.resolvida)}


# ------------------------------------------------------------------ mensagem
def test_envelope_soap_consulta():
    chave = "3" * 44
    raiz = etree.fromstring(sefaz.montar_envelope(chave, "2"))
    cons = raiz.find(".//{%s}consSitNFe" % NS)
    assert raiz.tag == "{http://www.w3.org/2003/05/soap-envelope}Envelope"
    assert cons.getparent().tag == "{%s}nfeDadosMsg" % sefaz.NS_WSDL
    assert cons.get("versao") == "4.00"
    assert [(e.tag.split("}")[1], e.text) for e in cons] == [("tpAmb", "2"), ("xServ", "CONSULTAR"), ("chNFe", chave)]


def test_endereco_por_uf_ambiente_e_override(monkeypatch):
    chave_sp, chave_sc = "35" + "0" * 42, "42" + "0" * 42
    assert sefaz.url_consulta(chave_sp, "1") == ("SP", "https://nfe.fazenda.sp.gov.br/ws/nfeconsultaprotocolo4.asmx")
    assert sefaz.url_consulta(chave_sp, "2")[1].startswith("https://homologacao.nfe.fazenda.sp.gov.br")
    assert sefaz.url_consulta(chave_sc, "1")[0] == "SVRS"
    monkeypatch.setenv("SEFAZ_URL_SP", "https://exemplo.invalid/ws")
    assert sefaz.url_consulta(chave_sp, "1")[1] == "https://exemplo.invalid/ws"
    with pytest.raises(ValueError):
        sefaz.url_consulta("99" + "0" * 42, "1")


# ------------------------------------------------------------------ interpretação
@pytest.mark.parametrize("cstat,eventos,situacao", [
    ("100", (), SituacaoSefaz.AUTORIZADA),
    ("150", (), SituacaoSefaz.AUTORIZADA),
    ("101", (), SituacaoSefaz.CANCELADA),
    ("100", (("110111", "135"),), SituacaoSefaz.CANCELADA),
    ("100", (("110110", "135"),), SituacaoSefaz.AUTORIZADA),  # carta de correção não cancela
    ("110", (), SituacaoSefaz.DENEGADA),
    ("302", (), SituacaoSefaz.DENEGADA),
    ("217", (), SituacaoSefaz.INEXISTENTE),
    ("656", (), SituacaoSefaz.ERRO),  # consumo indevido: falha da consulta, não da nota
])
def test_interpreta_retorno(cstat, eventos, situacao):
    chave = "35" + "1" * 42
    r = sefaz.interpretar_resposta(resposta(chave, cstat, eventos=eventos), chave, "teste")
    assert r.situacao == situacao and r.cstat == cstat
    assert len(r.eventos) == len(eventos)


def test_interpreta_retorno_sem_envelope_e_respostas_invalidas():
    chave = "35" + "1" * 42
    assert sefaz.interpretar_resposta(resposta(chave, soap=False), chave, "t").situacao == SituacaoSefaz.AUTORIZADA
    outra = sefaz.interpretar_resposta(resposta("35" + "2" * 42), chave, "t")
    assert outra.situacao == SituacaoSefaz.ERRO and "outra chave" in outra.erro
    assert sefaz.interpretar_resposta(b"<html>erro 500", chave, "t").situacao == SituacaoSefaz.ERRO
    xxe = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>'
    assert "DOCTYPE" in sefaz.interpretar_resposta(xxe, chave, "t").erro
    assert sefaz.interpretar_resposta(b"<ok/>", chave, "t").erro == "Resposta sem o grupo retConsSitNFe."


# ------------------------------------------------------------------ serviço + BPO Guard
def test_autorizada_supera_nao_verificada_e_guarda_evidencia(db, restaurante, analista):
    nota = _nota(db)
    assert "SEFAZ_NAO_VERIFICADA" in _codigos(nota)
    cliente = ClienteDeTeste(lambda ch: resposta(ch))
    guard.consultar_nota(db, nota, cliente, analista)
    db.commit()
    assert nota.sefaz_situacao == SituacaoSefaz.AUTORIZADA and nota.sefaz_cstat == "100"
    assert "SEFAZ_NAO_VERIFICADA" not in _codigos(nota)
    consulta = db.execute(select(ConsultaSefaz)).scalar_one()
    assert consulta.usuario_id == analista.id and "retConsSitNFe" in consulta.resposta_xml
    assert "sefaz.consulta" in db.execute(select(AuditLog.acao)).scalars().all()


def test_cancelada_depois_volta_para_quarentena_e_e_impeditiva(db, restaurante, analista):
    nota = _nota(db)
    assert nota.status == StatusNota.AGUARDANDO_RESTAURANTE
    guard.consultar_nota(db, nota, ClienteDeTeste(lambda ch: resposta(ch, "101", "Cancelamento homologado")))
    db.commit()
    assert nota.status == StatusNota.QUARENTENA and nota.sefaz_situacao == SituacaoSefaz.CANCELADA
    oc = next(o for o in nota.ocorrencias if o.codigo == "NOTA_CANCELADA")
    with pytest.raises(guard.GuardErro, match="impeditiva"):
        guard.resolver_ocorrencia(db, oc, analista, "Fornecedor disse que vai reemitir a nota.")
    assert not guard.liberar_quarentena(db, nota, analista).liberada


def test_sem_protocolo_superado_quando_sefaz_confirma(db, restaurante, analista):
    nota = _nota(db, com_protocolo=False)
    assert nota.status == StatusNota.QUARENTENA and "SEM_PROTOCOLO" in _codigos(nota)
    guard.consultar_nota(db, nota, ClienteDeTeste(lambda ch: resposta(ch)))
    db.commit()
    assert "SEM_PROTOCOLO" not in _codigos(nota)
    assert nota.status == StatusNota.QUARENTENA  # só sai por liberação humana
    assert guard.liberar_quarentena(db, nota, analista).liberada


def test_inexistente_depois_autorizada(db, restaurante, analista):
    nota = _nota(db)
    cliente = ClienteDeTeste(lambda ch: resposta(ch, "217", "Rejeição: NF-e não consta na base de dados da SEFAZ"),
                             lambda ch: resposta(ch))
    guard.consultar_nota(db, nota, cliente)
    db.commit()
    assert nota.status == StatusNota.QUARENTENA and "NOTA_INEXISTENTE_SEFAZ" in _codigos(nota)
    guard.consultar_nota(db, nota, cliente)
    db.commit()
    assert "NOTA_INEXISTENTE_SEFAZ" not in _codigos(nota)
    assert len(db.execute(select(ConsultaSefaz)).scalars().all()) == 2


def test_desconhecimento_da_operacao_pelo_destinatario(db, restaurante):
    nota = _nota(db)
    guard.consultar_nota(db, nota, ClienteDeTeste(lambda ch: resposta(ch, eventos=[("210220", "135")])))
    db.commit()
    oc = next(o for o in nota.ocorrencias if o.codigo == "OPERACAO_CONTESTADA")
    assert "Desconhecimento" in oc.descricao and nota.status == StatusNota.QUARENTENA
    assert json.loads(nota.consultas_sefaz[0].eventos)[0]["tipo"] == "210220"


def test_falha_tecnica_nao_apaga_situacao_confirmada(db, restaurante):
    nota = _nota(db)
    falha = sefaz.RespostaSefaz(SituacaoSefaz.ERRO, "SEFAZ SP (teste)", erro="Falha de comunicação: timeout")
    guard.consultar_nota(db, nota, ClienteDeTeste(lambda ch: resposta(ch), falha))
    guard.consultar_nota(db, nota, ClienteDeTeste(falha))
    db.commit()
    assert nota.sefaz_situacao == SituacaoSefaz.AUTORIZADA
    assert nota.consultas_sefaz[0].erro.startswith("Falha de comunicação")


def test_sem_certificado_nao_consulta(db, restaurante):
    nota = _nota(db)
    assert sefaz.cliente_padrao() is None
    with pytest.raises(guard.SefazNaoConfigurada):
        guard.consultar_nota(db, nota)
    from app.cli import main
    assert main(["consultar-sefaz"]) == 1


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="requer PostgreSQL")
def test_postgres_historico_sefaz_e_imutavel(db, restaurante):
    nota = _nota(db)
    guard.consultar_nota(db, nota, ClienteDeTeste(lambda ch: resposta(ch)))
    db.commit()
    for sql in ("UPDATE consultas_sefaz SET situacao='CANCELADA'", "DELETE FROM consultas_sefaz"):
        with pytest.raises(Exception, match="somente inclusão"):
            db.execute(text(sql))
        db.rollback()


# ------------------------------------------------------------------ cliente oficial (TLS mútuo)
@pytest.fixture()
def pki(tmp_path):
    if not shutil.which("openssl"):
        pytest.skip("openssl indisponível")

    def run(*args):
        subprocess.run(["openssl", *args], check=True, capture_output=True, cwd=tmp_path)

    # Extensões como numa AC real (o Python 3.13 verifica em modo estrito).
    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem", "-days", "2",
        "-subj", "/CN=AC Teste", "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-addext", "subjectKeyIdentifier=hash")
    comum = "authorityKeyIdentifier=keyid\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
    (tmp_path / "srv.ext").write_text(comum + "extendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost,IP:127.0.0.1\n")
    (tmp_path / "cli.ext").write_text(comum + "extendedKeyUsage=clientAuth\n")
    for nome in ("srv", "cli"):
        run("req", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{nome}.key", "-out", f"{nome}.csr",
            "-subj", f"/CN={nome}")
        run("x509", "-req", "-in", f"{nome}.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial",
            "-out", f"{nome}.pem", "-days", "2", "-extfile", f"{nome}.ext")
    return tmp_path


def test_cliente_oficial_com_tls_mutuo(pki, monkeypatch):
    recebido = {}
    chave = "35" + "1" * 42

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            recebido["content_type"] = self.headers["Content-Type"]
            recebido["corpo"] = self.rfile.read(int(self.headers["Content-Length"]))
            recebido["cert_cliente"] = self.connection.getpeercert()
            corpo = resposta(chave)
            self.send_response(200)
            self.send_header("Content-Type", "application/soap+xml; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(pki / "srv.pem", pki / "srv.key")
    ctx.load_verify_locations(pki / "ca.pem")
    ctx.verify_mode = ssl.CERT_REQUIRED  # como a SEFAZ: sem certificado de cliente, sem conexão
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("SEFAZ_URL_SP", f"https://localhost:{srv.server_port}/ws/nfeconsultaprotocolo4.asmx")
    try:
        cliente = sefaz.ClienteSefazOficial(str(pki / "cli.pem"), str(pki / "cli.key"), ca_bundle=str(pki / "ca.pem"),
                                            ambiente="1", timeout=5)
        r = cliente.consultar(chave)
        assert r.situacao == SituacaoSefaz.AUTORIZADA and r.provedor == "SEFAZ SP (produção)", r.erro
        assert recebido["cert_cliente"]["subject"] == ((("commonName", "cli"),),)
        assert 'action="http://www.portalfiscal.inf.br/nfe/wsdl/NFeConsultaProtocolo4/nfeConsultaNF"' in \
            recebido["content_type"]
        assert f"<chNFe>{chave}</chNFe>".encode() in recebido["corpo"]

        # servidor com certificado de outra AC: a conexão é recusada (sem verify=False escondido)
        sem_ca = sefaz.ClienteSefazOficial(str(pki / "cli.pem"), str(pki / "cli.key"), ambiente="1", timeout=5)
        r2 = sem_ca.consultar(chave)
        assert r2.situacao == SituacaoSefaz.ERRO and "comunicação" in r2.erro
    finally:
        srv.shutdown()
