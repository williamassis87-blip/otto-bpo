"""Modelo de dados do BPO Importador Inteligente.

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

    @property
    def status_label(self) -> str:
        return STATUS_LABEL.get(self.status, self.status.value)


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
    descricao: Mapped[str] = mapped_column(Text)
    nivel: Mapped[NivelRisco] = mapped_column(Enum(NivelRisco, native_enum=False, length=10))
    resolvida: Mapped[bool] = mapped_column(Boolean, default=False)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)

    nota: Mapped[NotaFiscal] = relationship(back_populates="ocorrencias")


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
