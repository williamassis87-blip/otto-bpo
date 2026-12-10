"""BPO Guard (Fase 3): situação SEFAZ, resolução de ocorrências, quarentena e bloqueio.

- notas_fiscais: situação atual na SEFAZ, data da última análise, quem liberou da
  quarentena e quem bloqueou (com motivo).
- ocorrencias: referência do achado, quem resolveu, quando, justificativa e flag `superada`.
- consultas_sefaz: histórico de consultas (somente inclusão, com trigger).

Notas já existentes ficam como estão (status RECEBIDA = "Pendente"). Depois de
migrar, rode `python -m app.cli guard-analisar --pendentes` para passá-las pelo
BPO Guard.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-10
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

SITUACAO = sa.Enum(
    "NAO_VERIFICADA", "AUTORIZADA", "CANCELADA", "DENEGADA", "INEXISTENTE", "ERRO",
    name="situacaosefaz", native_enum=False, length=20,
)

TRIGGER_SQL = """
DROP TRIGGER IF EXISTS trg_consultas_sefaz_imutavel ON consultas_sefaz;
CREATE TRIGGER trg_consultas_sefaz_imutavel
    BEFORE UPDATE OR DELETE ON consultas_sefaz
    FOR EACH ROW EXECUTE FUNCTION bpo_bloquear_alteracao();
"""


def upgrade() -> None:
    op.create_table(
        "consultas_sefaz",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("nota_id", sa.Integer(), nullable=False),
        sa.Column("chave_acesso", sa.String(length=44), nullable=False),
        sa.Column("consultado_em", sa.DateTime(timezone=True), nullable=False),
        sa.Column("usuario_id", sa.Integer(), nullable=True),
        sa.Column("provedor", sa.String(length=60), nullable=False),
        sa.Column("situacao", SITUACAO, nullable=False),
        sa.Column("cstat", sa.String(length=5), nullable=True),
        sa.Column("motivo", sa.String(length=300), nullable=True),
        sa.Column("protocolo", sa.String(length=20), nullable=True),
        sa.Column("eventos", sa.Text(), nullable=True),
        sa.Column("resposta_xml", sa.Text(), nullable=True),
        sa.Column("erro", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["nota_id"], ["notas_fiscais.id"], name="fk_consultas_sefaz_nota"),
        sa.ForeignKeyConstraint(["usuario_id"], ["usuarios.id"], name="fk_consultas_sefaz_usuario"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_consultas_sefaz_nota_id"), "consultas_sefaz", ["nota_id"], unique=False)

    with op.batch_alter_table("notas_fiscais") as b:
        b.add_column(sa.Column("analisada_em", sa.DateTime(timezone=True), nullable=True))
        b.add_column(sa.Column("sefaz_situacao", SITUACAO, server_default="NAO_VERIFICADA", nullable=False))
        b.add_column(sa.Column("sefaz_cstat", sa.String(length=5), nullable=True))
        b.add_column(sa.Column("sefaz_motivo", sa.String(length=300), nullable=True))
        b.add_column(sa.Column("sefaz_consultada_em", sa.DateTime(timezone=True), nullable=True))
        b.add_column(sa.Column("quarentena_liberada_por_id", sa.Integer(), nullable=True))
        b.add_column(sa.Column("quarentena_liberada_em", sa.DateTime(timezone=True), nullable=True))
        b.add_column(sa.Column("bloqueada_por_id", sa.Integer(), nullable=True))
        b.add_column(sa.Column("bloqueada_em", sa.DateTime(timezone=True), nullable=True))
        b.add_column(sa.Column("motivo_bloqueio", sa.Text(), nullable=True))
        b.create_foreign_key("fk_nota_liberada_por", "usuarios", ["quarentena_liberada_por_id"], ["id"])
        b.create_foreign_key("fk_nota_bloqueada_por", "usuarios", ["bloqueada_por_id"], ["id"])

    with op.batch_alter_table("ocorrencias") as b:
        b.add_column(sa.Column("referencia", sa.String(length=80), nullable=True))
        b.add_column(sa.Column("resolvida_por_id", sa.Integer(), nullable=True))
        b.add_column(sa.Column("resolvida_em", sa.DateTime(timezone=True), nullable=True))
        b.add_column(sa.Column("justificativa", sa.Text(), nullable=True))
        b.add_column(sa.Column("superada", sa.Boolean(), server_default="0", nullable=False))
        b.create_foreign_key("fk_ocorrencia_resolvida_por", "usuarios", ["resolvida_por_id"], ["id"])

    if op.get_bind().dialect.name == "postgresql":
        op.execute(TRIGGER_SQL)


def downgrade() -> None:
    with op.batch_alter_table("ocorrencias") as b:
        b.drop_constraint("fk_ocorrencia_resolvida_por", type_="foreignkey")
        b.drop_column("superada")
        b.drop_column("justificativa")
        b.drop_column("resolvida_em")
        b.drop_column("resolvida_por_id")
        b.drop_column("referencia")
    with op.batch_alter_table("notas_fiscais") as b:
        b.drop_constraint("fk_nota_bloqueada_por", type_="foreignkey")
        b.drop_constraint("fk_nota_liberada_por", type_="foreignkey")
        for col in ("motivo_bloqueio", "bloqueada_em", "bloqueada_por_id", "quarentena_liberada_em",
                    "quarentena_liberada_por_id", "sefaz_consultada_em", "sefaz_motivo", "sefaz_cstat",
                    "sefaz_situacao", "analisada_em"):
            b.drop_column(col)
    op.drop_index(op.f("ix_consultas_sefaz_nota_id"), table_name="consultas_sefaz")
    op.drop_table("consultas_sefaz")  # o trigger cai junto com a tabela
