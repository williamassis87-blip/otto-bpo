"""Exportação dos relatórios (CSV, Excel e PDF), sempre com os filtros aplicados na tela."""
from __future__ import annotations

import csv
import html
import io
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from app.relatorios.dados import Doc
from app.relatorios.filtros import FUSO, Filtro, utc
from app.relatorios.secoes import SECOES, Conjunto

FORMATOS = {"csv": ("text/csv; charset=utf-8", "csv"),
            "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"),
            "pdf": ("application/pdf", "pdf")}
LIMITE_PDF = 3000  # linhas por tabela no PDF (o Excel e o CSV levam tudo)


@dataclass
class Tabela:
    titulo: str
    colunas: list[str]
    linhas: list[list]


def _h(v) -> float | None:
    return None if v is None else round(float(v), 1)


def _quando(v: datetime | None) -> datetime | None:
    return utc(v).astimezone(FUSO).replace(tzinfo=None) if v else None


def tabela_documentos(titulo: str, docs: list[Doc], extras: list[dict] | None = None) -> Tabela:
    linhas = [[d.tipo_label, d.rotulo, d.restaurante, d.fornecedor, d.fornecedor_doc or "", d.valor,
               _quando(d.recebido_em), d.origem_label, d.status_label, d.etapa_label,
               _h(getattr(d, "idade_h", None)), "sim" if d.lancado else "não", d.intervencoes,
               ", ".join(r for _, r in d.motivos)] for d in docs]
    for e in extras or []:
        linhas.append([e.get("tipo", "Arquivo"), e.get("nome"), "", "", "", None, _quando(e.get("quando")),
                       e.get("origem") or "", "", e.get("mensagem") or "", None, "não", None, ""])
    return Tabela(titulo, ["Tipo", "Documento", "Restaurante", "Fornecedor", "CNPJ/CPF", "Valor (R$)", "Recebido em",
                           "Canal", "Status", "Etapa / observação", "Horas na etapa", "Lançado no Asura",
                           "Intervenções", "Pendência"], linhas)


def tabelas(secao: str, d: dict) -> list[Tabela]:
    t: list[Tabela] = []
    if secao == "producao":
        c = d["c"]
        t.append(Tabela("Indicadores", ["Indicador", "Valor"], [
            ["Recebidos", c["recebidos"]], ["Processados", c["processados"]], ["Aprovados", c["aprovados"]],
            ["Lançados no Asura", c["lancados"]], ["Rejeitados", c["rejeitados"]], ["Pendentes", c["pendentes"]],
            ["Valor dos documentos recebidos (R$)", c["valor"]],
            ["Duplicados não contados como entrada", d["duplicados_excluidos"]]]))
        cols = ["Recebidos", "Processados", "Aprovados", "Lançados", "Rejeitados", "Pendentes", "Valor (R$)"]
        t.append(Tabela("Evolução diária", ["Dia"] + cols, [[x["dia"], x["recebidos"], x["processados"], x["aprovados"],
                        x["lancados"], x["rejeitados"], x["pendentes"], x["valor"]] for x in d["dias"]]))
        t.append(Tabela("Evolução mensal (12 meses)", ["Mês"] + cols, [[x["rotulo"], x["recebidos"], x["processados"],
                        x["aprovados"], x["lancados"], x["rejeitados"], x["pendentes"], x["valor"]] for x in d["meses"]]))
        t.append(Tabela("Por restaurante", ["Restaurante"] + cols, [[x["nome"], x["recebidos"], x["processados"],
                        x["aprovados"], x["lancados"], x["rejeitados"], x["pendentes"], x["valor"]]
                        for x in d["restaurantes"]]))
        conj = d["conjuntos"]["recebidos"]
        t.append(tabela_documentos("Documentos recebidos", conj.docs or []))
    elif secao == "equipe":
        c = d["c"]
        t.append(Tabela("Indicadores", ["Indicador", "Valor"], [
            ["Pessoas com atividade", c["operadores"]], ["Documentos tratados", c["tratados"]],
            ["Documentos conferidos", c["conferidos"]], ["Aprovações do BPO", c["aprovacoes"]],
            ["Ações registradas", c["acoes"]], ["Tempo médio de conferência (h)", _h(c["t_conferencia_h"])],
            ["Tempo médio de aprovação (h)", _h(c["t_aprovacao_h"])]]))
        t.append(Tabela("Por operador", ["Operador", "E-mail", "Tratados", "Conferidos", "Aprovações BPO",
                                         "Confirmações restaurante", "Recusas/bloqueios", "Importados/enviados", "Ações",
                                         "Tempo médio de conferência (h)", "Tempo médio de aprovação (h)",
                                         "Participação (%)"],
                        [[x["nome"], x["email"], x["tratados"], x["conferidos"], x["aprovacoes"], x["confirmacoes"],
                          x["recusas"], x["importados"], x["acoes"], _h(x["t_conferencia_h"]), _h(x["t_aprovacao_h"]),
                          x["participacao"]] for x in d["linhas"]]))
        t.append(Tabela("Documentos tratados por dia", ["Dia", "Documentos"],
                        [[b["rotulo"], b["valor"]] for b in d["grafico"]["barras"]]))
    elif secao == "pendencias":
        t.append(Tabela("Permanência por etapa (agora)", ["Etapa", "Responsável", "Documentos", "Média (h)", "Máxima (h)",
                                                          "Prazo (h)", "Atrasados", "Valor (R$)"],
                        [[x["rotulo"], x["responsavel"], x["qtd"], _h(x["media_h"]), _h(x["max_h"]), x["prazo_h"],
                          x["atrasados"], x["valor"]] for x in d["etapas"]]))
        t.append(Tabela("Motivos das pendências", ["Motivo", "Responsável", "Documentos"],
                        [[m["rotulo"], m["responsavel"], m["valor"]] for m in d["motivos"]]))
        docs = []
        for k, conj in d["conjuntos"].items():
            if k.startswith("etapa:"):
                docs += conj.docs or []
        t.append(tabela_documentos("Documentos pendentes", docs))
    elif secao == "divergencias":
        c = d["c"]
        t.append(Tabela("Indicadores", ["Indicador", "Valor"], [
            ["Duplicados (XML repetido + notinha já importada)", c["duplicados"]],
            ["Possíveis duplicidades", c["possivel_duplicidade"]], ["Divergências de valores", c["divergencia_valor"]],
            ["Problemas de leitura (XML ou OCR)", c["erro_leitura"]], ["Rejeitados", c["rejeitados"]],
            ["Suspeitos ou bloqueados", c["suspeitos"]]]))
        t.append(Tabela("Ocorrências por tipo", ["Ocorrência", "Código", "Documentos"],
                        [[o["rotulo"], o["codigo"], o["valor"]] for o in d["ocorrencias"]]))
        for k in ("duplicados", "divergencia_valor", "erro_leitura", "rejeitados", "suspeitos"):
            conj: Conjunto = d["conjuntos"][k]
            t.append(tabela_documentos(conj.titulo, conj.docs or [], conj.extras))
        t.append(Tabela("Histórico de alterações e aprovações", ["Quando", "Ação", "Responsável", "E-mail", "Documento",
                                                                  "IP", "Detalhes"],
                        [[_quando(h["quando"]), h["acao_label"], h["usuario"], h["email"], h["chave"], h["ip"],
                          h["detalhes"]] for h in d["historico"]]))
    elif secao == "restaurantes":
        t.append(Tabela("Por restaurante", ["Restaurante", "Documentos", "Valor (R$)", "Fornecedores", "Com divergência",
                                            "Divergência (%)", "Com ocorrência", "Ocorrência (%)",
                                            "Tempo médio de aprovação (h)", "Pendentes do restaurante (agora)",
                                            "Pendentes do BPO (agora)"],
                        [[x["nome"], x["documentos"], x["valor"], x["fornecedores"], x["divergencias"],
                          x["pct_divergencia"], x["com_ocorrencia"], x["pct_ocorrencia"], _h(x["t_aprovacao_h"]),
                          x["pend_restaurante"], x["pend_bpo"]] for x in d["linhas"]]))
        t.append(Tabela("Por fornecedor", ["Fornecedor", "CNPJ/CPF", "Documentos", "Valor (R$)", "Restaurantes",
                                           "Com divergência", "Com ocorrência"],
                        [[x["nome"], x["documento"] or "", x["documentos"], x["valor"], x["restaurantes"],
                          x["divergencias"], x["com_ocorrencia"]] for x in d["fornecedores"]]))
    elif secao == "eficiencia":
        c = d["c"]
        t.append(Tabela("Indicadores", ["Indicador", "Valor"], [
            ["Documentos (sem duplicados)", c["documentos"]], ["Importados automaticamente", c["automaticos"]],
            ["Importados automaticamente (%)", c["pct_automaticos"]], ["Enviados manualmente", c["manuais"]],
            ["Processados pelo agente", c["processados"]], ["Sem intervenção humana", c["sem_intervencao"]],
            ["Sem intervenção (% dos processados)", c["pct_sem_intervencao"]],
            ["Exigiram intervenção manual", c["com_intervencao"]],
            ["Itens de notinha", c["itens"]], ["Itens reconhecidos automaticamente (%)", c["pct_itens_automaticos"]],
            ["Itens lidos pelo OCR", c["itens_lidos"]], ["Correções manuais (% dos lidos)", c["pct_correcoes"]],
            ["Itens digitados à mão", c["itens_digitados"]],
            ["Tempo médio de processamento do agente (ms)", c["tempo_medio_ms"]],
            ["Tempo médio do recebimento ao lançamento (h)", _h(c["ciclo_medio_h"])],
            ["Tempo manual de referência (min/documento)", c["tempo_manual_min"]],
            ["Horas economizadas — ESTIMATIVA (não medida)", c["horas_estimadas"]]]))
        t.append(Tabela("Por canal de entrada", ["Canal", "Documentos"], [[x["rotulo"], x["valor"]] for x in d["canais"]]))
        t.append(Tabela("Intervenções por tipo", ["Tipo", "Quantidade"], [[x["rotulo"], x["valor"]] for x in d["intervencoes"]]))
    return t


def cabecalho(filtro: Filtro, titulo: str, nomes: dict) -> list[list[str]]:
    linhas = [["Otto — " + titulo], ["Período", filtro.rotulo_periodo]]
    if filtro.restaurante_id:
        linhas.append(["Restaurante", nomes.get("restaurante") or str(filtro.restaurante_id)])
    if filtro.operador_id:
        linhas.append(["Operador", nomes.get("operador") or str(filtro.operador_id)])
    linhas.append(["Gerado em", datetime.now(FUSO).strftime("%d/%m/%Y %H:%M")])
    return linhas


# ------------------------------------------------------------------ formatos
def _texto(v) -> str:
    if v is None:
        return ""
    if isinstance(v, Decimal):
        return format(v.quantize(Decimal("0.01")), "f").replace(".", ",")
    if isinstance(v, float):
        return f"{v:.1f}".replace(".", ",")
    if isinstance(v, datetime):
        return v.strftime("%d/%m/%Y %H:%M")
    if isinstance(v, date):
        return v.strftime("%d/%m/%Y")
    return str(v)


def para_csv(cab: list[list[str]], tabs: list[Tabela]) -> bytes:
    """CSV no padrão do Excel brasileiro: separador ';', vírgula decimal, UTF-8 com BOM."""
    saida = io.StringIO()
    w = csv.writer(saida, delimiter=";", lineterminator="\r\n")
    for linha in cab:
        w.writerow(linha)
    for t in tabs:
        w.writerow([])
        w.writerow([t.titulo])
        w.writerow(t.colunas)
        for linha in t.linhas:
            w.writerow([_texto(v) for v in linha])
    return ("﻿" + saida.getvalue()).encode("utf-8")


def para_xlsx(cab: list[list[str]], tabs: list[Tabela]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Filtros"
    for linha in cab:
        ws.append(linha)
    ws["A1"].font = Font(bold=True, size=14, color="101D32")
    ws.column_dimensions["A"].width = 18
    ws.column_dimensions["B"].width = 50
    usados = set()
    cabeca = PatternFill("solid", fgColor="101D32")
    for t in tabs:
        nome = "".join(ch for ch in t.titulo if ch not in "[]:*?/\\")[:31] or "Tabela"
        base, i = nome, 2
        while nome in usados:
            nome = f"{base[:28]} {i}"
            i += 1
        usados.add(nome)
        s = wb.create_sheet(nome)
        s.append(t.colunas)
        for celula in s[1]:
            celula.font = Font(bold=True, color="FFFFFF")
            celula.fill = cabeca
            celula.alignment = Alignment(vertical="center", wrap_text=True)
        for linha in t.linhas:
            s.append([float(v) if isinstance(v, Decimal) else v for v in linha])
        for j, col in enumerate(t.colunas, start=1):
            letra = get_column_letter(j)
            maior = max([len(str(col))] + [len(_texto(r[j - 1])) for r in t.linhas[:500]])
            s.column_dimensions[letra].width = min(60, max(10, maior + 2))
            if "R$" in col:
                for c in s[letra][1:]:
                    c.number_format = '#,##0.00'
            elif col in ("Quando", "Recebido em"):
                for c in s[letra][1:]:
                    c.number_format = "dd/mm/yyyy hh:mm"
            elif col in ("Dia",):
                for c in s[letra][1:]:
                    c.number_format = "dd/mm/yyyy"
        s.freeze_panes = "A2"
        if t.linhas:
            s.auto_filter.ref = s.dimensions
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


CSS_PDF = """
body { font-family: sans-serif; font-size: 8pt; color: #101D32; }
h1 { font-size: 15pt; color: #101D32; margin: 0 0 2pt 0; }
h2 { font-size: 10.5pt; color: #243B59; margin: 12pt 0 4pt 0; }
p.filtros { font-size: 8pt; color: #4A5D78; margin: 0 0 6pt 0; }
table { border-collapse: collapse; }
th { background-color: #101D32; color: #FFFFFF; text-align: left; padding: 3pt; font-size: 7.5pt; }
td { border-bottom: 1px solid #D5DEEA; padding: 2.5pt 3pt; font-size: 7.5pt; vertical-align: top; }
td.n { text-align: right; }
p.nota { font-size: 7pt; color: #4A5D78; }
"""


def para_pdf(cab: list[list[str]], tabs: list[Tabela]) -> bytes:
    import pymupdf

    partes = [f"<h1>{html.escape(cab[0][0])}</h1><p class='filtros'>"
              + " · ".join(html.escape(f"{a}: {b}") for a, b in cab[1:]) + "</p>"]
    for t in tabs:
        partes.append(f"<h2>{html.escape(t.titulo)}</h2>")
        if not t.linhas:
            partes.append("<p class='nota'>Sem registros com os filtros selecionados.</p>")
            continue
        partes.append("<table><tr>" + "".join(f"<th>{html.escape(c)}</th>" for c in t.colunas) + "</tr>")
        for linha in t.linhas[:LIMITE_PDF]:
            celulas = []
            for v in linha:
                classe = " class='n'" if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool) else ""
                celulas.append(f"<td{classe}>{html.escape(_texto(v))}</td>")
            partes.append("<tr>" + "".join(celulas) + "</tr>")
        partes.append("</table>")
        if len(t.linhas) > LIMITE_PDF:
            partes.append(f"<p class='nota'>Mostrando {LIMITE_PDF} de {len(t.linhas)} linhas. "
                          "Exporte em Excel ou CSV para a lista completa.</p>")
    story = pymupdf.Story(html="".join(partes), user_css=CSS_PDF)
    buf = io.BytesIO()
    escritor = pymupdf.DocumentWriter(buf)
    pagina = pymupdf.paper_rect("a4-l")
    area = pagina + (28, 28, -28, -28)
    mais = True
    while mais:
        dispositivo = escritor.begin_page(pagina)
        mais, _ = story.place(area)
        story.draw(dispositivo)
        escritor.end_page()
    escritor.close()
    return buf.getvalue()


def gerar(formato: str, cab: list[list[str]], tabs: list[Tabela]) -> bytes:
    return {"csv": para_csv, "xlsx": para_xlsx, "pdf": para_pdf}[formato](cab, tabs)


def nome_arquivo(secao: str, filtro: Filtro, formato: str) -> str:
    return f"otto-relatorio-{secao}-{filtro.de.isoformat()}-a-{filtro.ate.isoformat()}.{FORMATOS[formato][1]}"


__all__ = ["FORMATOS", "SECOES", "Tabela", "cabecalho", "gerar", "nome_arquivo", "tabela_documentos", "tabelas"]
