"""Consulta da situação atual da NF-e na SEFAZ (web service oficial NFeConsultaProtocolo4).

Como funciona
- O serviço é o NFeConsultaProtocolo 4.00 do autorizador da UF do emitente
  (posições 1-2 da chave). Qualquer certificado ICP-Brasil e-CNPJ (A1 do BPO)
  pode consultar qualquer chave; a conexão exige TLS mútuo com esse certificado.
- Sem certificado configurado (SEFAZ_CERT_PEM/SEFAZ_KEY_PEM) a consulta fica
  DESLIGADA: nada é simulado e a nota fica com situação "não verificada".

ATENÇÃO antes de ativar em produção (veja docs/sefaz.md)
- Os endereços abaixo foram transcritos da tabela pública do projeto nfephp
  (sped-nfe, wsnfe_4.00_mod55.xml), não do Portal Nacional da NF-e, que não
  estava acessível quando este código foi escrito. Confira com a "Relação de
  Serviços Web" do portal (www.nfe.fazenda.gov.br) e valide primeiro em
  homologação (SEFAZ_AMBIENTE=2). Qualquer endereço pode ser corrigido sem
  mexer no código com a variável SEFAZ_URL_<AUTORIZADOR> (ex.: SEFAZ_URL_SP).
- O mapeamento UF → autorizador (UF_AUTORIZADOR) também deve ser conferido no
  portal: os estados migram de autorizador ao longo do tempo.
"""
from __future__ import annotations

import json
import os
import ssl
from dataclasses import dataclass, field
from typing import Protocol

from lxml import etree
from sqlalchemy.orm import Session

from app import audit
from app.config import settings
from app.models import ConsultaSefaz, NotaFiscal, SituacaoSefaz, Usuario, agora

NS_NFE = "http://www.portalfiscal.inf.br/nfe"
NS_WSDL = "http://www.portalfiscal.inf.br/nfe/wsdl/NFeConsultaProtocolo4"
NS_SOAP12 = "http://www.w3.org/2003/05/soap-envelope"
SOAP_ACTION = f"{NS_WSDL}/nfeConsultaNF"
N = {"n": NS_NFE}

# Autorizador -> (produção, homologação). Fonte: nfephp sped-nfe (conferir no Portal Nacional).
AUTORIZADORES: dict[str, tuple[str, str]] = {
    "AM": ("https://nfe.sefaz.am.gov.br/services2/services/NfeConsulta4",
           "https://homnfe.sefaz.am.gov.br/services2/services/NfeConsulta4"),
    "BA": ("https://nfe.sefaz.ba.gov.br/webservices/NFeConsultaProtocolo4/NFeConsultaProtocolo4.asmx",
           "https://hnfe.sefaz.ba.gov.br/webservices/NFeConsultaProtocolo4/NFeConsultaProtocolo4.asmx"),
    "GO": ("https://nfe.sefaz.go.gov.br/nfe/services/NFeConsultaProtocolo4",
           "https://homolog.sefaz.go.gov.br/nfe/services/NFeConsultaProtocolo4"),
    "MG": ("https://nfe.fazenda.mg.gov.br/nfe2/services/NFeConsultaProtocolo4",
           "https://hnfe.fazenda.mg.gov.br/nfe2/services/NFeConsultaProtocolo4"),
    "MS": ("https://nfe.sefaz.ms.gov.br/ws/NFeConsultaProtocolo4",
           "https://hom.nfe.sefaz.ms.gov.br/ws/NFeConsultaProtocolo4"),
    "MT": ("https://nfe.sefaz.mt.gov.br/nfews/v2/services/NfeConsulta4",
           "https://homologacao.sefaz.mt.gov.br/nfews/v2/services/NfeConsulta4"),
    "PE": ("https://nfe.sefaz.pe.gov.br/nfe-service/services/NFeConsultaProtocolo4",
           "https://nfehomolog.sefaz.pe.gov.br/nfe-service/services/NFeConsultaProtocolo4"),
    "PR": ("https://nfe.sefa.pr.gov.br/nfe/NFeConsultaProtocolo4",
           "https://homologacao.nfe.sefa.pr.gov.br/nfe/NFeConsultaProtocolo4"),
    "RS": ("https://nfe.sefazrs.rs.gov.br/ws/NfeConsulta/NfeConsulta4.asmx",
           "https://nfe-homologacao.sefazrs.rs.gov.br/ws/NfeConsulta/NfeConsulta4.asmx"),
    "SP": ("https://nfe.fazenda.sp.gov.br/ws/nfeconsultaprotocolo4.asmx",
           "https://homologacao.nfe.fazenda.sp.gov.br/ws/nfeconsultaprotocolo4.asmx"),
    "SVAN": ("https://www.sefazvirtual.fazenda.gov.br/NFeConsultaProtocolo4/NFeConsultaProtocolo4.asmx",
             "https://hom.sefazvirtual.fazenda.gov.br/NFeConsultaProtocolo4/NFeConsultaProtocolo4.asmx"),
    "SVRS": ("https://nfe.svrs.rs.gov.br/ws/NfeConsulta/NfeConsulta4.asmx",
             "https://nfe-homologacao.svrs.rs.gov.br/ws/NfeConsulta/NfeConsulta4.asmx"),
}

# Código IBGE da UF -> autorizador. CONFERIR no Portal Nacional antes de ativar.
UF_AUTORIZADOR: dict[str, str] = {
    "13": "AM", "29": "BA", "52": "GO", "31": "MG", "50": "MS", "51": "MT", "26": "PE", "41": "PR",
    "43": "RS", "35": "SP", "21": "SVAN",
    **{uf: "SVRS" for uf in ("11", "12", "14", "15", "16", "17", "22", "23", "24", "25", "27", "28", "32",
                             "33", "42", "53")},
}

EVENTOS = {
    "110111": "Cancelamento",
    "110112": "Cancelamento por substituição",
    "110110": "Carta de correção",
    "210200": "Confirmação da operação",
    "210210": "Ciência da operação",
    "210220": "Desconhecimento da operação",
    "210240": "Operação não realizada",
}
EVENTOS_CANCELAMENTO = {"110111", "110112"}
CSTAT_EVENTO_OK = {"135", "136", "155"}  # evento registrado (vinculado ou não / fora de prazo)


class SefazNaoConfigurada(Exception):
    pass


@dataclass
class RespostaSefaz:
    situacao: SituacaoSefaz
    provedor: str
    cstat: str | None = None
    motivo: str | None = None
    protocolo: str | None = None
    eventos: list[dict] = field(default_factory=list)
    resposta_xml: str | None = None
    erro: str | None = None


class ClienteSefaz(Protocol):
    def consultar(self, chave: str) -> RespostaSefaz: ...


# ------------------------------------------------------------------ mensagem e retorno
def montar_envelope(chave: str, ambiente: str) -> bytes:
    """Envelope SOAP 1.2 com consSitNFe 4.00 (MOC 7.0, NFeConsultaProtocolo4)."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<soap12:Envelope xmlns:soap12="{NS_SOAP12}"><soap12:Body>'
        f'<nfeDadosMsg xmlns="{NS_WSDL}">'
        f'<consSitNFe xmlns="{NS_NFE}" versao="4.00"><tpAmb>{ambiente}</tpAmb><xServ>CONSULTAR</xServ>'
        f"<chNFe>{chave}</chNFe></consSitNFe>"
        "</nfeDadosMsg></soap12:Body></soap12:Envelope>"
    ).encode()


def _txt(el, path: str) -> str | None:
    if el is None:
        return None
    achado = el.find(path, N)
    return achado.text.strip() if achado is not None and achado.text else None


def interpretar_resposta(conteudo: bytes, chave: str, provedor: str) -> RespostaSefaz:
    """Lê o retConsSitNFe (dentro do envelope SOAP ou solto) e classifica a situação."""
    texto = conteudo.decode("utf-8", errors="replace")
    try:
        if b"<!DOCTYPE" in conteudo.upper() or b"<!ENTITY" in conteudo.upper():
            raise ValueError("resposta com DOCTYPE/ENTITY recusada")
        parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
        raiz = etree.fromstring(conteudo, parser=parser)
    except (etree.XMLSyntaxError, ValueError) as exc:
        return RespostaSefaz(SituacaoSefaz.ERRO, provedor, resposta_xml=texto[:20000], erro=f"Resposta ilegível: {exc}")
    ret = raiz if raiz.tag == f"{{{NS_NFE}}}retConsSitNFe" else raiz.find(".//n:retConsSitNFe", N)
    if ret is None:
        return RespostaSefaz(SituacaoSefaz.ERRO, provedor, resposta_xml=texto[:20000],
                             erro="Resposta sem o grupo retConsSitNFe.")

    cstat, motivo = _txt(ret, "n:cStat"), _txt(ret, "n:xMotivo")
    ch_resp = _txt(ret, "n:chNFe")
    protocolo = _txt(ret, "n:protNFe/n:infProt/n:nProt")
    eventos = []
    for proc in ret.findall("n:procEventoNFe", N):
        inf = proc.find("n:evento/n:infEvento", N)
        ret_ev = proc.find("n:retEvento/n:infEvento", N)
        tipo = _txt(inf, "n:tpEvento")
        eventos.append({
            "tipo": tipo,
            "descricao": EVENTOS.get(tipo or "", _txt(ret_ev, "n:xEvento") or "Evento"),
            "cstat": _txt(ret_ev, "n:cStat"),
            "protocolo": _txt(ret_ev, "n:nProt"),
            "data": _txt(ret_ev, "n:dhRegEvento") or _txt(inf, "n:dhEvento"),
        })
    base = dict(provedor=provedor, cstat=cstat, motivo=(motivo or "")[:300] or None, protocolo=protocolo,
                eventos=eventos, resposta_xml=texto[:20000])

    if ch_resp and ch_resp != chave:
        return RespostaSefaz(SituacaoSefaz.ERRO, erro="A SEFAZ devolveu outra chave de acesso.", **base)
    cancelada = any(e["tipo"] in EVENTOS_CANCELAMENTO and e["cstat"] in CSTAT_EVENTO_OK for e in eventos)
    if cstat in ("101", "151", "155") or (cstat in ("100", "150") and cancelada):
        situacao = SituacaoSefaz.CANCELADA
    elif cstat in ("100", "150"):
        situacao = SituacaoSefaz.AUTORIZADA
    elif cstat in ("110", "301", "302", "303"):
        situacao = SituacaoSefaz.DENEGADA
    elif cstat == "217":
        situacao = SituacaoSefaz.INEXISTENTE
    else:  # rejeições da própria consulta (certificado, ambiente, consumo indevido...)
        return RespostaSefaz(SituacaoSefaz.ERRO, erro=f"cStat {cstat}: {motivo}", **base)
    return RespostaSefaz(situacao, **base)


# ------------------------------------------------------------------ cliente oficial
def autorizador_da_chave(chave: str) -> str:
    sigla = UF_AUTORIZADOR.get(chave[:2])
    if not sigla:
        raise ValueError(f"UF {chave[:2]} da chave sem autorizador conhecido.")
    return sigla


def url_consulta(chave: str, ambiente: str) -> tuple[str, str]:
    sigla = autorizador_da_chave(chave)
    if chave[20:22] == "65":
        # NFC-e tem web services próprios em vários estados; sem endereço conferido, não consulta.
        url = os.getenv(f"SEFAZ_URL_NFCE_{sigla}")
        if not url:
            raise ValueError(f"Endereço do web service de NFC-e ({sigla}) não configurado: defina SEFAZ_URL_NFCE_{sigla} "
                             "com o endereço oficial do Portal da NFC-e da UF.")
        return sigla, url
    if chave[20:22] == "59":
        raise ValueError("CF-e SAT não é consultado pelo web service da NF-e; consulta oficial ainda não implementada.")
    url = os.getenv(f"SEFAZ_URL_{sigla}") or AUTORIZADORES[sigla][0 if ambiente == "1" else 1]
    return sigla, url


class ClienteSefazOficial:
    """Cliente do web service NFeConsultaProtocolo4 com TLS mútuo (certificado A1 em PEM)."""

    def __init__(self, cert_pem: str, key_pem: str, key_senha: str = "", ca_bundle: str = "",
                 ambiente: str = "1", timeout: int = 20):
        self.ambiente, self.timeout = ambiente, timeout
        self.ssl = ssl.create_default_context(cafile=ca_bundle or None)
        self.ssl.load_cert_chain(cert_pem, key_pem, password=key_senha or None)

    def consultar(self, chave: str) -> RespostaSefaz:
        import httpx

        try:
            sigla, url = url_consulta(chave, self.ambiente)
        except ValueError as exc:
            return RespostaSefaz(SituacaoSefaz.ERRO, "SEFAZ", erro=str(exc))
        provedor = f"SEFAZ {sigla} ({'produção' if self.ambiente == '1' else 'homologação'})"
        try:
            with httpx.Client(verify=self.ssl, timeout=self.timeout) as http:
                resp = http.post(url, content=montar_envelope(chave, self.ambiente), headers={
                    "Content-Type": f'application/soap+xml; charset=utf-8; action="{SOAP_ACTION}"'})
        except httpx.HTTPError as exc:
            return RespostaSefaz(SituacaoSefaz.ERRO, provedor, erro=f"Falha de comunicação: {exc}")
        if resp.status_code >= 400 and b"retConsSitNFe" not in resp.content:
            return RespostaSefaz(SituacaoSefaz.ERRO, provedor, resposta_xml=resp.text[:20000],
                                 erro=f"HTTP {resp.status_code}")
        return interpretar_resposta(resp.content, chave, provedor)


def cliente_padrao() -> ClienteSefaz | None:
    """Cliente configurado pelo .env, ou None se não houver certificado."""
    if not settings.sefaz_configurada:
        return None
    return ClienteSefazOficial(settings.sefaz_cert_pem, settings.sefaz_key_pem, settings.sefaz_key_senha,
                               settings.sefaz_ca_bundle, settings.sefaz_ambiente, settings.sefaz_timeout)


# ------------------------------------------------------------------ serviço
def consultar_nota(
    db: Session, nota: NotaFiscal, cliente: ClienteSefaz | None = None, usuario: Usuario | None = None,
    ip: str | None = None,
):
    """Consulta a SEFAZ, guarda a evidência, atualiza a nota e reanalisa. Não faz commit."""
    from app.guard.motor import analisar

    cliente = cliente or cliente_padrao()
    if cliente is None:
        raise SefazNaoConfigurada(
            "Consulta à SEFAZ não configurada: instale o certificado A1 do BPO (SEFAZ_CERT_PEM e SEFAZ_KEY_PEM)."
        )
    r = cliente.consultar(nota.chave_acesso)
    registro = ConsultaSefaz(
        nota=nota, chave_acesso=nota.chave_acesso, consultado_em=agora(), usuario_id=usuario.id if usuario else None,
        provedor=r.provedor[:60], situacao=r.situacao, cstat=r.cstat, motivo=r.motivo, protocolo=r.protocolo,
        eventos=json.dumps(r.eventos, ensure_ascii=False) if r.eventos else None, resposta_xml=r.resposta_xml,
        erro=r.erro,
    )
    db.add(registro)
    # Falha técnica não apaga uma situação já confirmada (ex.: autorizada ontem, erro hoje).
    if r.situacao != SituacaoSefaz.ERRO or nota.sefaz_situacao in (SituacaoSefaz.NAO_VERIFICADA, SituacaoSefaz.ERRO):
        nota.sefaz_situacao = r.situacao
        nota.sefaz_cstat, nota.sefaz_motivo = r.cstat, r.motivo
    nota.sefaz_consultada_em = registro.consultado_em
    db.flush()
    db.refresh(nota, ["consultas_sefaz"])
    audit.registrar(db, "sefaz.consulta", usuario, "nota_fiscal", nota.id,
                    {"provedor": r.provedor, "situacao": r.situacao.value, "cstat": r.cstat, "motivo": r.motivo,
                     "erro": r.erro, "consulta_id": registro.id}, ip)
    return analisar(db, nota, usuario, motivo="consulta_sefaz", ip=ip)
