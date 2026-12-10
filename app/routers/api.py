"""API REST v1 (para integrações futuras: WhatsApp, Asura, BI).

Autenticação por sessão: faça POST /api/v1/auth/login, guarde o cookie e envie
o `csrf_token` devolvido no cabeçalho X-CSRF-Token em toda requisição de escrita.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import autenticar, exigir, ip_cliente, token_csrf, usuario_atual, verificar_csrf
from app.config import settings
from app.database import get_db
from app.models import NotaFiscal, OrigemImportacao, Perfil, Restaurante, Usuario
from app.services import consultas
from app.services.importacao import ArquivoRecusado, importar_lote

router = APIRouter(prefix="/api/v1", tags=["API v1"])


class LoginIn(BaseModel):
    email: str
    senha: str


def _nota_resumo(n: NotaFiscal) -> dict:
    return {
        "id": n.id,
        "chave_acesso": n.chave_acesso,
        "modelo": n.modelo,
        "numero": n.numero,
        "serie": n.serie,
        "data_emissao": n.data_emissao.isoformat() if n.data_emissao else None,
        "fornecedor": {"cnpj": n.emitente_cnpj, "razao_social": n.emitente_razao_social},
        "destinatario": {"cnpj": n.destinatario_cnpj, "razao_social": n.destinatario_razao_social},
        "restaurante_id": n.restaurante_id,
        "valor_total": str(n.valor_total),
        "status": n.status.value,
        "nivel_risco": n.nivel_risco.value if n.nivel_risco else None,
        "origem": n.origem.value,
        "importado_em": n.importado_em.isoformat() if n.importado_em else None,
    }


def _nota_completa(n: NotaFiscal) -> dict:
    d = _nota_resumo(n)
    d.update(
        valores={k: str(getattr(n, f"valor_{k}")) for k in (
            "produtos", "desconto", "frete", "seguro", "outros", "icms", "icms_st", "ipi", "pis", "cofins",
            "total_tributos", "total")},
        protocolo={"numero": n.protocolo_numero, "cstat": n.protocolo_cstat,
                   "data": n.protocolo_data.isoformat() if n.protocolo_data else None},
        chave_dv_valido=n.chave_dv_valido,
        chave_consistente=n.chave_consistente,
        xml_sha256=n.xml.sha256,
        itens=[{
            "numero_item": i.numero_item, "codigo": i.codigo_produto, "ean": i.ean, "descricao": i.descricao,
            "ncm": i.ncm, "cfop": i.cfop, "unidade": i.unidade, "quantidade": str(i.quantidade),
            "valor_unitario": str(i.valor_unitario), "valor_total": str(i.valor_total),
            "valor_desconto": str(i.valor_desconto), "valor_frete": str(i.valor_frete),
            "impostos": {"icms": str(i.valor_icms), "ipi": str(i.valor_ipi), "pis": str(i.valor_pis),
                         "cofins": str(i.valor_cofins)},
        } for i in n.itens],
        ocorrencias=[{"id": o.id, "codigo": o.codigo, "referencia": o.referencia, "descricao": o.descricao,
                      "nivel": o.nivel.value, "resolvida": o.resolvida, "superada": o.superada,
                      "resolvida_por_id": o.resolvida_por_id, "justificativa": o.justificativa,
                      "resolvida_em": o.resolvida_em.isoformat() if o.resolvida_em else None,
                      "criado_em": o.criado_em.isoformat()} for o in n.ocorrencias],
        sefaz={"situacao": n.sefaz_situacao.value, "cstat": n.sefaz_cstat, "motivo": n.sefaz_motivo,
               "consultada_em": n.sefaz_consultada_em.isoformat() if n.sefaz_consultada_em else None},
        analisada_em=n.analisada_em.isoformat() if n.analisada_em else None,
        quarentena_liberada_por_id=n.quarentena_liberada_por_id,
    )
    return d


@router.get("/health")
def health():
    return {"status": "ok"}


@router.post("/auth/login")
def login(dados: LoginIn, request: Request, db: Session = Depends(get_db)):
    usuario, erro = autenticar(db, request, dados.email, dados.senha)
    if erro:
        raise HTTPException(status_code=401, detail=erro)
    return {"usuario": {"id": usuario.id, "nome": usuario.nome, "perfil": usuario.perfil.value},
            "csrf_token": token_csrf(request)}


@router.get("/dashboard")
def dashboard(db: Session = Depends(get_db), usuario: Usuario = Depends(usuario_atual)):
    d = consultas.dashboard(db, usuario)
    return {
        **{k: v for k, v in d.items() if isinstance(v, int)},
        "valor_total": str(d["valor_total"]),
        "por_restaurante": [{"id": r[0], "nome": r[2] or r[1], "notas": r[3], "valor": str(r[4])}
                            for r in d["por_restaurante"]],
        "por_fornecedor": [{"id": f[0], "razao_social": f[1], "homologado": f[2], "notas": f[3], "valor": str(f[4])}
                           for f in d["por_fornecedor"]],
    }


@router.get("/metricas")
def metricas_api(periodo: str = "24h", db: Session = Depends(get_db),
                 usuario: Usuario = Depends(exigir(Perfil.ADMIN, Perfil.BPO, Perfil.AUDITOR))):
    from app.services import metricas

    m = metricas.calcular(db, periodo if periodo in metricas.PERIODOS else "24h")
    ag = m.pop("agente")
    ultima = ag["ultima"]
    return {
        **{k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in m.items()},
        "agente": {"ativo": ag["ativo"], "minutos_desde_ultimo_ciclo": ag["minutos_desde_ultimo_ciclo"],
                   "ultimo_ciclo_id": ultima.id if ultima else None, "etapas": ag["etapas_ultimo_ciclo"]},
    }


@router.get("/notas")
def listar(status: str | None = None, restaurante_id: int | None = None, fornecedor_id: int | None = None,
           q: str | None = None, pagina: int = 1, db: Session = Depends(get_db),
           usuario: Usuario = Depends(usuario_atual)):
    notas, total = consultas.listar_notas(db, usuario, status, restaurante_id, fornecedor_id, q, pagina)
    return {"total": total, "pagina": pagina, "itens": [_nota_resumo(n) for n in notas]}


@router.get("/notas/{nota_id}")
def detalhe(nota_id: int, db: Session = Depends(get_db), usuario: Usuario = Depends(usuario_atual)):
    nota = consultas.obter_nota(db, usuario, nota_id)
    if not nota:
        raise HTTPException(status_code=404, detail="Nota não encontrada.")
    return _nota_completa(nota)


@router.post("/importacao", dependencies=[Depends(verificar_csrf)])
async def importar(request: Request, arquivos: list[UploadFile] = File(...), db: Session = Depends(get_db),
                   usuario: Usuario = Depends(exigir(Perfil.ADMIN, Perfil.BPO))):
    if len(arquivos) > settings.max_files_per_batch:
        raise HTTPException(status_code=413, detail="Arquivos demais no lote.")
    recebidos = [(a.filename or "sem_nome", await a.read(settings.max_zip_bytes + 1)) for a in arquivos]
    try:
        r = importar_lote(db, recebidos, OrigemImportacao.API, usuario, "Importação via API", ip=ip_cliente(request))
    except ArquivoRecusado as exc:
        db.rollback()
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    return {
        "lote_id": r.lote_id, "importados": r.importados, "duplicados": r.duplicados, "erros": r.erros,
        "arquivos": [{"nome": a.nome, "resultado": a.resultado.value, "mensagem": a.mensagem,
                      "nota_id": a.nota_id, "chave": a.chave} for a in r.arquivos],
    }


@router.get("/restaurantes")
def restaurantes(db: Session = Depends(get_db), usuario: Usuario = Depends(exigir(Perfil.ADMIN, Perfil.BPO, Perfil.AUDITOR))):
    return [{"id": r.id, "cnpj": r.cnpj, "razao_social": r.razao_social, "nome_fantasia": r.nome_fantasia,
             "ativo": r.ativo} for r in db.execute(select(Restaurante).order_by(Restaurante.razao_social)).scalars()]
