"""Gera XMLs de NF-e 4.00 sintéticos (dados fictícios) para testes e demonstração."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.nfe.chave import calcular_dv

FUSO_BR = timezone(timedelta(hours=-3))


def emissao_padrao() -> datetime:
    """Dois dias atrás: mantém os testes estáveis em qualquer data (regras de emissão antiga/futura)."""
    return (datetime.now(FUSO_BR) - timedelta(days=2)).replace(hour=10, minute=30, second=0, microsecond=0)


def montar_chave(cuf="35", aamm="2612", cnpj="11222333000181", modelo="55", serie="1", numero="1234",
                 tp_emis="1", cnf="12345678") -> str:
    base = f"{cuf}{aamm}{cnpj.zfill(14)}{modelo}{serie.zfill(3)}{numero.zfill(9)}{tp_emis}{cnf}"
    return base + str(calcular_dv(base))


def nfe_xml(
    numero: str = "1234",
    serie: str = "1",
    emit_cnpj: str = "11222333000181",
    emit_nome: str = "DISTRIBUIDORA DE BEBIDAS EXEMPLO LTDA",
    dest_cnpj: str | None = "44555666000199",
    dest_nome: str = "RESTAURANTE EXEMPLO LTDA",
    itens: list[tuple] | None = None,
    frete: str = "15.00",
    com_protocolo: bool = True,
    cstat: str = "100",
    chave: str | None = None,
    cnf: str = "12345678",
    emissao: datetime | None = None,
    tp_amb: str = "1",
    fin_nfe: str = "1",
    tp_nf: str = "1",
    vnf: str | None = None,
    vprod: str | None = None,
) -> bytes:
    """`vnf`/`vprod` forçam os totais (para simular divergência de valores)."""
    itens = itens or [
        ("7894900011517", "COCA-COLA PET 2L", "UN", "24", "8.50"),
        ("7891000100103", "AGUA MINERAL 500ML", "CX", "3", "22.90"),
    ]
    emissao = emissao or emissao_padrao()
    chave = chave or montar_chave(aamm=emissao.strftime("%y%m"), cnpj=emit_cnpj, serie=serie, numero=numero, cnf=cnf)
    dets, v_prod_total, v_icms_total = [], Decimal("0"), Decimal("0")
    for n, (cod, desc, un, qtd, vun) in enumerate(itens, start=1):
        v_prod = (Decimal(qtd) * Decimal(vun)).quantize(Decimal("0.01"))
        v_icms = (v_prod * Decimal("0.18")).quantize(Decimal("0.01"))
        # o frete total é rateado nos itens (SEFAZ exige soma dos itens = total); aqui vai todo no 1º item
        frete_item = f"<vFrete>{frete}</vFrete>" if n == 1 and Decimal(frete) else ""
        v_prod_total += v_prod
        v_icms_total += v_icms
        dets.append(f"""
    <det nItem="{n}">
      <prod><cProd>{cod}</cProd><cEAN>{cod}</cEAN><xProd>{desc}</xProd><NCM>22021000</NCM><CFOP>5405</CFOP>
        <uCom>{un}</uCom><qCom>{qtd}</qCom><vUnCom>{vun}</vUnCom><vProd>{v_prod}</vProd>
        <cEANTrib>{cod}</cEANTrib><uTrib>{un}</uTrib><qTrib>{qtd}</qTrib><vUnTrib>{vun}</vUnTrib>{frete_item}<indTot>1</indTot></prod>
      <imposto>
        <ICMS><ICMS00><orig>0</orig><CST>00</CST><modBC>3</modBC><vBC>{v_prod}</vBC><pICMS>18.00</pICMS><vICMS>{v_icms}</vICMS></ICMS00></ICMS>
        <PIS><PISAliq><CST>01</CST><vBC>{v_prod}</vBC><pPIS>1.65</pPIS><vPIS>{(v_prod * Decimal('0.0165')).quantize(Decimal('0.01'))}</vPIS></PISAliq></PIS>
        <COFINS><COFINSAliq><CST>01</CST><vBC>{v_prod}</vBC><pCOFINS>7.60</pCOFINS><vCOFINS>{(v_prod * Decimal('0.076')).quantize(Decimal('0.01'))}</vCOFINS></COFINSAliq></COFINS>
      </imposto>
    </det>""")
    v_nf = Decimal(vnf) if vnf else v_prod_total + Decimal(frete)
    if vprod:
        v_prod_total = Decimal(vprod)
    dest = (
        f"<dest><CNPJ>{dest_cnpj}</CNPJ><xNome>{dest_nome}</xNome><indIEDest>9</indIEDest></dest>"
        if dest_cnpj else ""
    )
    nfe = f"""<NFe xmlns="http://www.portalfiscal.inf.br/nfe">
  <infNFe Id="NFe{chave}" versao="4.00">
    <ide><cUF>35</cUF><cNF>{cnf}</cNF><natOp>VENDA DE MERCADORIA</natOp><mod>55</mod><serie>{serie}</serie><nNF>{numero}</nNF>
      <dhEmi>{emissao.isoformat()}</dhEmi><tpNF>{tp_nf}</tpNF><idDest>1</idDest><cMunFG>3550308</cMunFG><tpImp>1</tpImp>
      <tpEmis>1</tpEmis><cDV>{chave[-1]}</cDV><tpAmb>{tp_amb}</tpAmb><finNFe>{fin_nfe}</finNFe><indFinal>1</indFinal><indPres>1</indPres><procEmi>0</procEmi><verProc>1.0</verProc></ide>
    <emit><CNPJ>{emit_cnpj}</CNPJ><xNome>{emit_nome}</xNome><xFant>DISTRIBUIDORA EXEMPLO</xFant><IE>123456789110</IE><CRT>3</CRT></emit>
    {dest}{''.join(dets)}
    <total><ICMSTot><vBC>{v_prod_total}</vBC><vICMS>{v_icms_total}</vICMS><vICMSDeson>0.00</vICMSDeson><vFCP>0.00</vFCP>
      <vBCST>0.00</vBCST><vST>0.00</vST><vFCPST>0.00</vFCPST><vFCPSTRet>0.00</vFCPSTRet><vProd>{v_prod_total}</vProd>
      <vFrete>{frete}</vFrete><vSeg>0.00</vSeg><vDesc>0.00</vDesc><vII>0.00</vII><vIPI>0.00</vIPI><vIPIDevol>0.00</vIPIDevol>
      <vPIS>0.00</vPIS><vCOFINS>0.00</vCOFINS><vOutro>0.00</vOutro><vNF>{v_nf}</vNF><vTotTrib>0.00</vTotTrib></ICMSTot></total>
    <transp><modFrete>0</modFrete></transp>
  </infNFe>
</NFe>"""
    if not com_protocolo:
        return ('<?xml version="1.0" encoding="UTF-8"?>' + nfe).encode()
    prot = f"""<protNFe versao="4.00"><infProt><tpAmb>1</tpAmb><verAplic>SP_NFE_PL009</verAplic><chNFe>{chave}</chNFe>
  <dhRecbto>{(emissao + timedelta(minutes=1)).isoformat()}</dhRecbto><nProt>135260000000001</nProt><digVal>abc=</digVal><cStat>{cstat}</cStat>
  <xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00">{nfe}{prot}</nfeProc>'
    ).encode()
