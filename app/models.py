"""Modelo de dados do Otto (importador inteligente de notas para BPO).

O ciclo de vida da nota (StatusNota) já contempla as fases futuras. Nenhum
código das Fases 1 e 2 coloca uma nota em LANCADA: isso só poderá acontecer
na Fase 6, depois de confirmação do restaurante, validação fiscal e
aprovação independente do BPO.
"""
from __future__ import annotations

import enum
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def agora() -> datetime:
    return datetime.now(timezone.utc)


Dinheiro = Numeric(15, 2)
Quantidade = Numeric(15, 4)
ValorUnitario = Numeric(21, 10)


class Perfil(str, enum.Enum):
    ADMIN = "admin"
    BPO = "bpo"  # analista do BPO (aprovação etapa 2)
    RESTAURANTE = "restaurante"  # responsável do restaurante (aprovação etapa 1)
    AUDITOR = "auditor"  # somente leitura + auditoria


class StatusNota(str, enum.Enum):
    RECEBIDA = "recebida"  # importada, aguardando BPO Guard (Fase 3)
    QUARENTENA = "quarentena"
    AGUARDANDO_RESTAURANTE = "aguardando_restaurante"
    AGUARDANDO_BPO = "aguardando_bpo"
    APROVADA = "aprovada"
    BLOQUEADA = "bloqueada"
    LANCADA = "lancada"  # somente Fase 6, nunca automático


STATUS_LABEL = {
    StatusNota.RECEBIDA: "Pendente",
    StatusNota.QUARENTENA: "Quarentena",
    StatusNota.AGUARDANDO_RESTAURANTE: "Aguardando restaurante",
    StatusNota.AGUARDANDO_BPO: "Aguardando BPO",
    StatusNota.APROVADA: "Aprovada",
    StatusNota.BLOQUEADA: "Bloqueada",
    StatusNota.LANCADA: "Lançada no Asura",
}


class OrigemImportacao(str, enum.Enum):
    UPLOAD = "upload"
    PASTA = "pasta"
    EMAIL = "email"
    WHATSAPP = "whatsapp"
    API = "api"


class ResultadoImportacao(str, enum.Enum):
    IMPORTADO = "importado"
    DUPLICADO = "duplicado"
    ERRO = "erro"


class NivelRisco(str, enum.Enum):
    BAIXO = "baixo"
    MEDIO = "medio"
    ALTO = "alto"
    CRITICO = "critico"


ORDEM_RISCO = [NivelRisco.BAIXO, NivelRisco.MEDIO, NivelRisco.ALTO, NivelRisco.CRITICO]
NIVEIS_QUARENTENA = {NivelRisco.ALTO, NivelRisco.CRITICO}


class SituacaoSefaz(str, enum.Enum):
    """Situação atual da nota na SEFAZ, obtida por consulta oficial (NFeConsultaProtocolo4)."""

    NAO_VERIFICADA = "nao_verificada"  # sem certificado/consulta ainda não feita
    AUTORIZADA = "autorizada"
    CANCELADA = "cancelada"
    DENEGADA = "denegada"
    INEXISTENTE = "inexistente"  # SEFAZ informa que a chave não consta na base
    ERRO = "erro"  # falha técnica na consulta (tentar de novo)


SITUACAO_SEFAZ_LABEL = {
    SituacaoSefaz.NAO_VERIFICADA: "Não verificada",
    SituacaoSefaz.AUTORIZADA: "Autorizada",
    SituacaoSefaz.CANCELADA: "Cancelada",
    SituacaoSefaz.DENEGADA: "Denegada",
    SituacaoSefaz.INEXISTENTE: "Não consta na SEFAZ",
    SituacaoSefaz.ERRO: "Falha na consulta",
}


class Restaurante(Base):
    __tablename__ = "restaurantes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cnpj: Mapped[str] = mapped_column(String(14), unique=True, index=True)
    razao_social: Mapped[str] = mapped_column(String(200))
    nome_fantasia: Mapped[str | None] = mapped_column(String(200))
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)

    notas: Mapped[list[NotaFiscal]] = relationship(back_populates="restaurante")

    @property
    def nome(self) -> str:
        return self.nome_fantasia or self.razao_social


class Usuario(Base):
    __tablename__ = "usuarios"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    nome: Mapped[str] = mapped_column(String(200))
    senha_hash: Mapped[str] = mapped_column(String(300))
    perfil: Mapped[Perfil] = mapped_column(Enum(Perfil, native_enum=False, length=20))
    restaurante_id: Mapped[int | None] = mapped_column(ForeignKey("restaurantes.id"))
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    falhas_login: Mapped[int] = mapped_column(Integer, default=0)
    bloqueado_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ultimo_login: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)

    restaurante: Mapped[Restaurante | None] = relationship()


class Fornecedor(Base):
    __tablename__ = "fornecedores"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cnpj: Mapped[str] = mapped_column(String(14), unique=True, index=True)  # ou CPF (11)
    razao_social: Mapped[str] = mapped_column(String(200))
    nome_fantasia: Mapped[str | None] = mapped_column(String(200))
    # Fornecedor criado automaticamente pela importação: precisa ser revisado
    # pelo BPO antes de ser considerado "conhecido" (regra 7 do BPO Guard).
    homologado: Mapped[bool] = mapped_column(Boolean, default=False)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)

    notas: Mapped[list[NotaFiscal]] = relationship(back_populates="fornecedor")


class XmlArquivo(Base):
    """XML original armazenado integralmente, identificado pelo SHA-256."""

    __tablename__ = "xml_arquivos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    tamanho_bytes: Mapped[int] = mapped_column(Integer)
    conteudo: Mapped[bytes] = mapped_column(LargeBinary)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)


class NotaFiscal(Base):
    __tablename__ = "notas_fiscais"
    __table_args__ = (Index("ix_nota_status_restaurante", "status", "restaurante_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chave_acesso: Mapped[str] = mapped_column(String(44), unique=True, index=True)
    modelo: Mapped[str] = mapped_column(String(2))
    numero: Mapped[str] = mapped_column(String(9))
    serie: Mapped[str] = mapped_column(String(3))
    data_emissao: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    natureza_operacao: Mapped[str | None] = mapped_column(String(200))

    emitente_cnpj: Mapped[str] = mapped_column(String(14), index=True)
    emitente_razao_social: Mapped[str] = mapped_column(String(200))
    destinatario_cnpj: Mapped[str | None] = mapped_column(String(14), index=True)
    destinatario_razao_social: Mapped[str | None] = mapped_column(String(200))

    fornecedor_id: Mapped[int] = mapped_column(ForeignKey("fornecedores.id"))
    restaurante_id: Mapped[int | None] = mapped_column(ForeignKey("restaurantes.id"))
    xml_id: Mapped[int] = mapped_column(ForeignKey("xml_arquivos.id"))

    valor_produtos: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_desconto: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_frete: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_seguro: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_outros: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_icms: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_icms_st: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_ipi: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_pis: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_cofins: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_total_tributos: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_total: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))

    # Dados do protocolo de autorização contido no XML (nfeProc), se houver.
    # Isso NÃO substitui a consulta da situação atual na SEFAZ (Fase 3).
    protocolo_numero: Mapped[str | None] = mapped_column(String(20))
    protocolo_cstat: Mapped[str | None] = mapped_column(String(5))
    protocolo_data: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    chave_dv_valido: Mapped[bool] = mapped_column(Boolean, default=False)
    chave_consistente: Mapped[bool] = mapped_column(Boolean, default=False)

    status: Mapped[StatusNota] = mapped_column(
        Enum(StatusNota, native_enum=False, length=30), default=StatusNota.RECEBIDA, index=True
    )
    nivel_risco: Mapped[NivelRisco | None] = mapped_column(Enum(NivelRisco, native_enum=False, length=10))

    # BPO Guard (Fase 3)
    analisada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sefaz_situacao: Mapped[SituacaoSefaz] = mapped_column(
        Enum(SituacaoSefaz, native_enum=False, length=20), default=SituacaoSefaz.NAO_VERIFICADA,
        server_default="NAO_VERIFICADA",
    )
    sefaz_cstat: Mapped[str | None] = mapped_column(String(5))
    sefaz_motivo: Mapped[str | None] = mapped_column(String(300))
    sefaz_consultada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Quem liberou a nota da quarentena. Na Fase 4, quem liberou não pode aprovar a etapa 2.
    quarentena_liberada_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    quarentena_liberada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bloqueada_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    bloqueada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    motivo_bloqueio: Mapped[str | None] = mapped_column(Text)

    # Agente operacional / produtividade
    processamento_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # trabalho automático
    intervencoes_humanas: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # exceções tratadas
    primeira_intervencao_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    passou_quarentena: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    concluida_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)  # lançada ou bloqueada
    origem: Mapped[OrigemImportacao] = mapped_column(Enum(OrigemImportacao, native_enum=False, length=20))
    importado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    importado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora, index=True)

    fornecedor: Mapped[Fornecedor] = relationship(back_populates="notas")
    restaurante: Mapped[Restaurante | None] = relationship(back_populates="notas")
    xml: Mapped[XmlArquivo] = relationship()
    itens: Mapped[list[NotaItem]] = relationship(
        back_populates="nota", cascade="all, delete-orphan", order_by="NotaItem.numero_item"
    )
    ocorrencias: Mapped[list[Ocorrencia]] = relationship(back_populates="nota", order_by="Ocorrencia.id")
    consultas_sefaz: Mapped[list[ConsultaSefaz]] = relationship(
        back_populates="nota", order_by="ConsultaSefaz.id.desc()"
    )
    lancamento: Mapped[LancamentoAsura | None] = relationship(back_populates="nota", uselist=False)
    quarentena_liberada_por: Mapped[Usuario | None] = relationship(foreign_keys=[quarentena_liberada_por_id])
    bloqueada_por: Mapped[Usuario | None] = relationship(foreign_keys=[bloqueada_por_id])

    @property
    def status_label(self) -> str:
        return STATUS_LABEL.get(self.status, self.status.value)

    @property
    def sefaz_label(self) -> str:
        return SITUACAO_SEFAZ_LABEL.get(self.sefaz_situacao, str(self.sefaz_situacao))

    @property
    def ocorrencias_pendentes(self) -> list[Ocorrencia]:
        return [o for o in self.ocorrencias if not o.resolvida]


class NotaItem(Base):
    __tablename__ = "notas_itens"
    __table_args__ = (UniqueConstraint("nota_id", "numero_item"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nota_id: Mapped[int] = mapped_column(ForeignKey("notas_fiscais.id", ondelete="CASCADE"), index=True)
    numero_item: Mapped[int] = mapped_column(Integer)
    codigo_produto: Mapped[str] = mapped_column(String(60))
    ean: Mapped[str | None] = mapped_column(String(14))
    descricao: Mapped[str] = mapped_column(String(300))
    ncm: Mapped[str | None] = mapped_column(String(8))
    cfop: Mapped[str | None] = mapped_column(String(4))
    unidade: Mapped[str] = mapped_column(String(6))
    quantidade: Mapped[Decimal] = mapped_column(Quantidade)
    valor_unitario: Mapped[Decimal] = mapped_column(ValorUnitario)
    valor_total: Mapped[Decimal] = mapped_column(Dinheiro)
    valor_desconto: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_frete: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_icms: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_ipi: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_pis: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_cofins: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))

    nota: Mapped[NotaFiscal] = relationship(back_populates="itens")


class Ocorrencia(Base):
    """Irregularidade ou alerta registrado sobre uma nota (base do BPO Guard)."""

    __tablename__ = "ocorrencias"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nota_id: Mapped[int] = mapped_column(ForeignKey("notas_fiscais.id"), index=True)
    codigo: Mapped[str] = mapped_column(String(50), index=True)
    # Identifica o achado dentro do código (ex.: "item:3", "preco:COD01"), para que
    # a reanálise não duplique ocorrências. Vazio = uma ocorrência por código.
    referencia: Mapped[str | None] = mapped_column(String(80))
    descricao: Mapped[str] = mapped_column(Text)
    nivel: Mapped[NivelRisco] = mapped_column(Enum(NivelRisco, native_enum=False, length=10))
    resolvida: Mapped[bool] = mapped_column(Boolean, default=False)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)
    # Resolução (Fase 3): sempre com justificativa e auditada. `superada` = resolvida
    # pelo próprio BPO Guard porque a condição deixou de existir numa reanálise
    # (ex.: fornecedor homologado depois); nesse caso resolvida_por_id fica vazio.
    resolvida_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    resolvida_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    justificativa: Mapped[str | None] = mapped_column(Text)
    superada: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")

    nota: Mapped[NotaFiscal] = relationship(back_populates="ocorrencias")
    resolvida_por: Mapped[Usuario | None] = relationship()


class ConsultaSefaz(Base):
    """Histórico de consultas à SEFAZ (somente inclusão, protegido por trigger no PostgreSQL)."""

    __tablename__ = "consultas_sefaz"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nota_id: Mapped[int] = mapped_column(ForeignKey("notas_fiscais.id"), index=True)
    chave_acesso: Mapped[str] = mapped_column(String(44))
    consultado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))  # vazio = rotina automática
    provedor: Mapped[str] = mapped_column(String(60))  # ex.: "SEFAZ SP (produção)"
    situacao: Mapped[SituacaoSefaz] = mapped_column(Enum(SituacaoSefaz, native_enum=False, length=20))
    cstat: Mapped[str | None] = mapped_column(String(5))
    motivo: Mapped[str | None] = mapped_column(String(300))
    protocolo: Mapped[str | None] = mapped_column(String(20))
    eventos: Mapped[str | None] = mapped_column(Text)  # JSON: [{tipo, descricao, cstat, protocolo, data}]
    resposta_xml: Mapped[str | None] = mapped_column(Text)  # retorno bruto da SEFAZ, como evidência
    erro: Mapped[str | None] = mapped_column(Text)

    nota: Mapped[NotaFiscal] = relationship(back_populates="consultas_sefaz")


class LoteImportacao(Base):
    __tablename__ = "lotes_importacao"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    origem: Mapped[OrigemImportacao] = mapped_column(Enum(OrigemImportacao, native_enum=False, length=20))
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    descricao: Mapped[str | None] = mapped_column(String(300))
    total: Mapped[int] = mapped_column(Integer, default=0)
    importados: Mapped[int] = mapped_column(Integer, default=0)
    duplicados: Mapped[int] = mapped_column(Integer, default=0)
    erros: Mapped[int] = mapped_column(Integer, default=0)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)

    arquivos: Mapped[list[ArquivoRecebido]] = relationship(back_populates="lote", order_by="ArquivoRecebido.id")
    usuario: Mapped[Usuario | None] = relationship()


class ArquivoRecebido(Base):
    """Todo arquivo recebido, por qualquer canal, com o resultado da importação."""

    __tablename__ = "arquivos_recebidos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lote_id: Mapped[int | None] = mapped_column(ForeignKey("lotes_importacao.id"), index=True)
    origem: Mapped[OrigemImportacao] = mapped_column(Enum(OrigemImportacao, native_enum=False, length=20))
    nome_arquivo: Mapped[str] = mapped_column(String(300))
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    tamanho_bytes: Mapped[int] = mapped_column(Integer, default=0)
    resultado: Mapped[ResultadoImportacao] = mapped_column(
        Enum(ResultadoImportacao, native_enum=False, length=20), index=True
    )
    mensagem: Mapped[str | None] = mapped_column(Text)
    nota_id: Mapped[int | None] = mapped_column(ForeignKey("notas_fiscais.id"))
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    remetente: Mapped[str | None] = mapped_column(String(300))  # e-mail / telefone de origem
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora, index=True)

    lote: Mapped[LoteImportacao | None] = relationship(back_populates="arquivos")
    nota: Mapped[NotaFiscal | None] = relationship()


class AuditLog(Base):
    """Log de auditoria encadeado por hash.

    - No PostgreSQL, um trigger (sql/audit_imutavel.sql) impede UPDATE e DELETE.
    - Cada registro guarda o hash do anterior: qualquer alteração direta no
      banco quebra a cadeia e é detectada por `app.audit.verificar_cadeia`.
    """

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora, index=True)
    usuario_id: Mapped[int | None] = mapped_column(Integer, index=True)
    usuario_email: Mapped[str | None] = mapped_column(String(200))
    acao: Mapped[str] = mapped_column(String(60), index=True)
    entidade: Mapped[str | None] = mapped_column(String(60))
    entidade_id: Mapped[str | None] = mapped_column(String(60))
    detalhes: Mapped[str | None] = mapped_column(Text)  # JSON
    ip: Mapped[str | None] = mapped_column(String(64))
    hash_anterior: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)


class Intervencao(Base):
    """Ação humana sobre uma nota que o agente não conseguiu resolver sozinho (exceção).

    Aprovações obrigatórias (confirmação do restaurante e aprovação do BPO) NÃO
    entram aqui: elas são exigência do processo, não falta de automação.
    Somente inclusão (trigger no PostgreSQL).
    """

    __tablename__ = "intervencoes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nota_id: Mapped[int | None] = mapped_column(ForeignKey("notas_fiscais.id"), index=True)
    documento_compra_id: Mapped[int | None] = mapped_column(ForeignKey("documentos_compra.id"), index=True)
    usuario_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    tipo: Mapped[str] = mapped_column(String(40), index=True)  # ver app/agente/intervencoes.py
    detalhe: Mapped[str | None] = mapped_column(String(300))
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora, index=True)

    usuario: Mapped[Usuario | None] = relationship()


class ExecucaoAgente(Base):
    """Um ciclo do agente operacional (coleta, análise, SEFAZ, lançamentos)."""

    __tablename__ = "execucoes_agente"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    iniciada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora, index=True)
    finalizada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    host: Mapped[str | None] = mapped_column(String(100))
    etapas: Mapped[str | None] = mapped_column(Text)  # JSON: [{etapa, processados, erros, ms, mensagem}]
    processados: Mapped[int] = mapped_column(Integer, default=0)
    erros: Mapped[int] = mapped_column(Integer, default=0)
    sucesso: Mapped[bool] = mapped_column(Boolean, default=True)


class StatusLancamento(str, enum.Enum):
    PENDENTE = "pendente"  # pronto para enviar (ou reenviar após falha antes do envio)
    ENVIANDO = "enviando"  # marcador gravado ANTES de chamar o Asura
    LANCADO = "lancado"  # Asura confirmou (só aqui a nota vira LANCADA)
    REJEITADO = "rejeitado"  # Asura recusou por regra de negócio: exceção para humano
    ERRO = "erro"  # falha comprovadamente antes do envio: pode tentar de novo
    INCERTO = "incerto"  # não se sabe se o Asura gravou: NUNCA reenviar sem reconciliar


class LancamentoAsura(Base):
    """Entrada no Asura de uma NF-e (XML) ou de uma notinha (OCR). Uma por documento.

    `referencia` é a chave de idempotência: a chave de acesso quando existe,
    senão "notinha:<id>".
    """

    __tablename__ = "lancamentos_asura"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nota_id: Mapped[int | None] = mapped_column(ForeignKey("notas_fiscais.id"), unique=True)
    documento_compra_id: Mapped[int | None] = mapped_column(ForeignKey("documentos_compra.id"), unique=True)
    referencia: Mapped[str] = mapped_column(String(60), unique=True)
    chave_acesso: Mapped[str | None] = mapped_column(String(44), unique=True)
    status: Mapped[StatusLancamento] = mapped_column(
        Enum(StatusLancamento, native_enum=False, length=20), default=StatusLancamento.PENDENTE, index=True
    )
    conector: Mapped[str | None] = mapped_column(String(60))
    tentativas: Mapped[int] = mapped_column(Integer, default=0)
    protocolo: Mapped[str | None] = mapped_column(String(100))
    resposta: Mapped[str | None] = mapped_column(Text)
    erro: Mapped[str | None] = mapped_column(Text)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)
    ultima_tentativa_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    concluido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    nota: Mapped[NotaFiscal | None] = relationship(back_populates="lancamento")
    documento_compra: Mapped[DocumentoCompra | None] = relationship(back_populates="lancamento")


# ====================================================================== OCR Fiscal (notinhas)
class TipoDocumentoCompra(str, enum.Enum):
    NFCE = "nfce"  # NFC-e (modelo 65): documento fiscal, tem chave/QR Code
    NFE = "nfe"  # DANFE de NF-e (modelo 55) fotografado
    CUPOM_SAT = "cupom_sat"  # CF-e SAT (SP): documento fiscal com chave de 44 posições
    COMPROVANTE = "comprovante"  # comprovante comercial/recibo: NÃO é documento fiscal
    INDEFINIDO = "indefinido"


TIPO_DOCUMENTO_LABEL = {
    TipoDocumentoCompra.NFCE: "NFC-e (fiscal)",
    TipoDocumentoCompra.NFE: "DANFE NF-e (fiscal)",
    TipoDocumentoCompra.CUPOM_SAT: "CF-e SAT (fiscal)",
    TipoDocumentoCompra.COMPROVANTE: "Comprovante comercial (não fiscal)",
    TipoDocumentoCompra.INDEFINIDO: "Não identificado",
}


class StatusDocumentoCompra(str, enum.Enum):
    RECEBIDO = "recebido"  # imagens guardadas, leitura ainda não feita
    ERRO_LEITURA = "erro_leitura"  # OCR não conseguiu ler: exceção
    EM_CONFERENCIA = "em_conferencia"  # dados extraídos; BPO confere/corrige
    AGUARDANDO_RESTAURANTE = "aguardando_restaurante"  # aprovação 1
    AGUARDANDO_BPO = "aguardando_bpo"  # aprovação 2
    APROVADO = "aprovado"
    LIBERADO = "liberado"  # na fila do agente para entrada no Asura
    LANCADO = "lancado"
    RECUSADO = "recusado"


STATUS_DOCUMENTO_LABEL = {
    StatusDocumentoCompra.RECEBIDO: "Recebido",
    StatusDocumentoCompra.ERRO_LEITURA: "Erro de leitura",
    StatusDocumentoCompra.EM_CONFERENCIA: "Em conferência",
    StatusDocumentoCompra.AGUARDANDO_RESTAURANTE: "Aguardando restaurante",
    StatusDocumentoCompra.AGUARDANDO_BPO: "Aguardando BPO",
    StatusDocumentoCompra.APROVADO: "Aprovado",
    StatusDocumentoCompra.LIBERADO: "Liberado para o Asura",
    StatusDocumentoCompra.LANCADO: "Lançado no Asura",
    StatusDocumentoCompra.RECUSADO: "Recusado",
}


class DocumentoCompra(Base):
    """Notinha de compra fotografada (cupom, NFC-e, comprovante) e seu ciclo de aprovação."""

    __tablename__ = "documentos_compra"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurante_id: Mapped[int] = mapped_column(ForeignKey("restaurantes.id"), index=True)
    status: Mapped[StatusDocumentoCompra] = mapped_column(
        Enum(StatusDocumentoCompra, native_enum=False, length=30), default=StatusDocumentoCompra.RECEBIDO, index=True
    )
    tipo: Mapped[TipoDocumentoCompra] = mapped_column(
        Enum(TipoDocumentoCompra, native_enum=False, length=20), default=TipoDocumentoCompra.INDEFINIDO
    )
    origem: Mapped[OrigemImportacao] = mapped_column(Enum(OrigemImportacao, native_enum=False, length=20))
    remetente: Mapped[str | None] = mapped_column(String(300))

    # Cabeçalho extraído (e corrigido)
    estabelecimento: Mapped[str | None] = mapped_column(String(200))
    cnpj_emitente: Mapped[str | None] = mapped_column(String(14), index=True)
    data_emissao: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    numero: Mapped[str | None] = mapped_column(String(20))
    serie: Mapped[str | None] = mapped_column(String(5))
    chave_acesso: Mapped[str | None] = mapped_column(String(44), index=True)
    qrcode: Mapped[str | None] = mapped_column(Text)
    consumidor_documento: Mapped[str | None] = mapped_column(String(14))  # CNPJ/CPF impresso como consumidor
    valor_bruto: Mapped[Decimal | None] = mapped_column(Dinheiro)  # "VALOR TOTAL" impresso (antes de descontos)
    valor_total: Mapped[Decimal | None] = mapped_column(Dinheiro)  # valor final pago impresso ("VALOR A PAGAR")
    valor_desconto: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_acrescimo: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_itens: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))  # soma calculada dos itens

    # Conferência e validação
    divergente: Mapped[bool] = mapped_column(Boolean, default=True)
    divergencias: Mapped[str | None] = mapped_column(Text)  # JSON [str]
    avisos: Mapped[str | None] = mapped_column(Text)  # JSON [{codigo, nivel, mensagem}]
    situacao_fiscal: Mapped[SituacaoSefaz | None] = mapped_column(Enum(SituacaoSefaz, native_enum=False, length=20))
    situacao_fiscal_detalhe: Mapped[str | None] = mapped_column(String(300))
    nota_fiscal_id: Mapped[int | None] = mapped_column(ForeignKey("notas_fiscais.id"))
    assinatura: Mapped[str | None] = mapped_column(String(64), index=True)  # CNPJ|data|total: duplicidade
    duplicado_de_id: Mapped[int | None] = mapped_column(ForeignKey("documentos_compra.id"))

    # OCR
    texto_ocr: Mapped[str | None] = mapped_column(Text)
    confianca_ocr: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    processamento_ms: Mapped[int] = mapped_column(Integer, default=0)
    processado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    intervencoes_humanas: Mapped[int] = mapped_column(Integer, default=0)

    # Aprovações (pessoas diferentes, validado no backend)
    enviado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora, index=True)
    confirmado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    confirmado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmacao_obs: Mapped[str | None] = mapped_column(Text)
    confirmacao_ip: Mapped[str | None] = mapped_column(String(64))
    aprovado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    aprovado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    aprovacao_obs: Mapped[str | None] = mapped_column(Text)
    recusado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    recusado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    motivo_recusa: Mapped[str | None] = mapped_column(Text)
    concluido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    restaurante: Mapped[Restaurante] = relationship()
    paginas: Mapped[list[DocumentoCompraPagina]] = relationship(
        back_populates="documento", order_by="DocumentoCompraPagina.ordem"
    )
    itens: Mapped[list[DocumentoCompraItem]] = relationship(
        back_populates="documento", order_by="DocumentoCompraItem.ordem", cascade="all, delete-orphan"
    )
    lancamento: Mapped[LancamentoAsura | None] = relationship(back_populates="documento_compra", uselist=False)
    enviado_por: Mapped[Usuario | None] = relationship(foreign_keys=[enviado_por_id])
    confirmado_por: Mapped[Usuario | None] = relationship(foreign_keys=[confirmado_por_id])
    aprovado_por: Mapped[Usuario | None] = relationship(foreign_keys=[aprovado_por_id])
    recusado_por: Mapped[Usuario | None] = relationship(foreign_keys=[recusado_por_id])

    @property
    def status_label(self) -> str:
        return STATUS_DOCUMENTO_LABEL.get(self.status, self.status.value)

    @property
    def tipo_label(self) -> str:
        return TIPO_DOCUMENTO_LABEL.get(self.tipo, self.tipo.value)

    @property
    def fiscal(self) -> bool:
        return self.tipo in (TipoDocumentoCompra.NFCE, TipoDocumentoCompra.NFE, TipoDocumentoCompra.CUPOM_SAT)


class DocumentoCompraPagina(Base):
    """Fotografia/página original. O conteúdo é imutável (trigger no PostgreSQL)."""

    __tablename__ = "documentos_compra_paginas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    documento_id: Mapped[int] = mapped_column(ForeignKey("documentos_compra.id"), index=True)
    ordem: Mapped[int] = mapped_column(Integer, default=1)
    nome_arquivo: Mapped[str] = mapped_column(String(300))
    mime: Mapped[str] = mapped_column(String(60))
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    tamanho_bytes: Mapped[int] = mapped_column(Integer)
    conteudo: Mapped[bytes] = mapped_column(LargeBinary)
    largura: Mapped[int | None] = mapped_column(Integer)
    altura: Mapped[int | None] = mapped_column(Integer)
    angulo_correcao: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    qualidade: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))  # 0-100 (nitidez + contraste)
    texto_ocr: Mapped[str | None] = mapped_column(Text)
    confianca_ocr: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)

    documento: Mapped[DocumentoCompra] = relationship(back_populates="paginas")


class DocumentoCompraItem(Base):
    __tablename__ = "documentos_compra_itens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    documento_id: Mapped[int] = mapped_column(ForeignKey("documentos_compra.id", ondelete="CASCADE"), index=True)
    ordem: Mapped[int] = mapped_column(Integer)
    codigo: Mapped[str | None] = mapped_column(String(60))
    ean: Mapped[str | None] = mapped_column(String(14))
    descricao_ocr: Mapped[str | None] = mapped_column(String(300))  # como o OCR leu
    descricao: Mapped[str] = mapped_column(String(300))  # após correção humana, se houver
    quantidade: Mapped[Decimal] = mapped_column(Quantidade, default=Decimal("1"))
    unidade: Mapped[str] = mapped_column(String(6), default="UN")
    valor_unitario: Mapped[Decimal] = mapped_column(ValorUnitario, default=Decimal("0"))
    valor_desconto: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    valor_total: Mapped[Decimal] = mapped_column(Dinheiro, default=Decimal("0"))
    confianca: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    corrigido: Mapped[bool] = mapped_column(Boolean, default=False)  # alguém alterou o que o OCR leu
    # Vínculo com o produto do Asura
    produto_id: Mapped[int | None] = mapped_column(ForeignKey("produtos_asura.id"))
    fator_conversao: Mapped[Decimal | None] = mapped_column(Numeric(15, 6))
    vinculo_tipo: Mapped[str | None] = mapped_column(String(30))  # ver app/produtos/correspondencia.py
    vinculo_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 3))
    sugestoes: Mapped[str | None] = mapped_column(Text)  # JSON [{produto_id, descricao, score}]

    documento: Mapped[DocumentoCompra] = relationship(back_populates="itens")
    produto: Mapped[ProdutoAsura | None] = relationship()


# ====================================================================== Produtos (cadastro inteligente)
class SituacaoProduto(str, enum.Enum):
    ATIVO = "ativo"  # existe no Asura (catálogo importado)
    PENDENTE_APROVACAO = "pendente_aprovacao"  # cadastro novo solicitado
    APROVADO_SEM_CODIGO = "aprovado_sem_codigo"  # aprovado; falta cadastrar no Asura e informar o código
    RECUSADO = "recusado"
    INATIVO = "inativo"


class ProdutoAsura(Base):
    """Produto do Asura (espelho local do catálogo) ou cadastro novo solicitado."""

    __tablename__ = "produtos_asura"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    codigo: Mapped[str | None] = mapped_column(String(60), unique=True)  # código no Asura
    descricao: Mapped[str] = mapped_column(String(300))
    descricao_normalizada: Mapped[str] = mapped_column(String(300), index=True)
    unidade: Mapped[str] = mapped_column(String(10), default="UN")
    ean: Mapped[str | None] = mapped_column(String(14), index=True)
    situacao: Mapped[SituacaoProduto] = mapped_column(
        Enum(SituacaoProduto, native_enum=False, length=30), default=SituacaoProduto.ATIVO, index=True
    )
    origem: Mapped[str] = mapped_column(String(30), default="catalogo_asura")
    solicitado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    decidido_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    decidido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    observacao: Mapped[str | None] = mapped_column(Text)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)
    atualizado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class VinculoProduto(Base):
    """Relacionamento aprovado: texto do fornecedor -> produto do Asura (memorizado).

    `fornecedor_cnpj` vazio = vale para qualquer fornecedor (ex.: notinhas de
    supermercado sem cadastro). O agente reaplica automaticamente nas próximas compras.
    """

    __tablename__ = "vinculos_produto"
    __table_args__ = (UniqueConstraint("fornecedor_cnpj", "texto_normalizado", name="uq_vinculo_texto"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fornecedor_cnpj: Mapped[str] = mapped_column(String(14), default="", index=True)
    texto_normalizado: Mapped[str] = mapped_column(String(300))
    codigo_fornecedor: Mapped[str | None] = mapped_column(String(60))
    descricao_exemplo: Mapped[str] = mapped_column(String(300))
    produto_id: Mapped[int] = mapped_column(ForeignKey("produtos_asura.id"), index=True)
    unidade_origem: Mapped[str | None] = mapped_column(String(10))
    fator_conversao: Mapped[Decimal] = mapped_column(Numeric(15, 6), default=Decimal("1"))
    aprovado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    aprovado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)
    usos: Mapped[int] = mapped_column(Integer, default=0)
    ultimo_uso_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)

    produto: Mapped[ProdutoAsura] = relationship()
    aprovado_por: Mapped[Usuario | None] = relationship()


# ====================================================================== Parâmetros da administração
class Parametro(Base):
    """Parâmetro configurável pela administração (ex.: tempo manual de referência dos relatórios).

    Toda alteração é auditada (`parametro.alterado`). Valor guardado como texto; quem lê converte.
    """

    __tablename__ = "parametros"

    chave: Mapped[str] = mapped_column(String(80), primary_key=True)
    valor: Mapped[str] = mapped_column(String(300))
    atualizado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuarios.id"))
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)
