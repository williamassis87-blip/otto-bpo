"""Agente operacional: intervenções humanas, ciclos do agente, lançamentos no Asura e métricas.

- intervencoes: cada exceção tratada por uma pessoa (somente inclusão, trigger).
- execucoes_agente: cada ciclo do agente (etapas, contagens, erros).
- lancamentos_asura: uma entrada por nota, com estado idempotente (nunca lança duas vezes).
- notas_fiscais: tempo de processamento automático, contador de intervenções,
  se já passou por quarentena e quando foi concluída (lançada ou bloqueada).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-10 13:10:11.064225
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

TRIGGER_SQL = """
DROP TRIGGER IF EXISTS trg_intervencoes_imutavel ON intervencoes;
CREATE TRIGGER trg_intervencoes_imutavel
    BEFORE UPDATE OR DELETE ON intervencoes
    FOR EACH ROW EXECUTE FUNCTION bpo_bloquear_alteracao();
"""


revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('execucoes_agente',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('iniciada_em', sa.DateTime(timezone=True), nullable=False),
    sa.Column('finalizada_em', sa.DateTime(timezone=True), nullable=True),
    sa.Column('host', sa.String(length=100), nullable=True),
    sa.Column('etapas', sa.Text(), nullable=True),
    sa.Column('processados', sa.Integer(), nullable=False),
    sa.Column('erros', sa.Integer(), nullable=False),
    sa.Column('sucesso', sa.Boolean(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_execucoes_agente_iniciada_em'), 'execucoes_agente', ['iniciada_em'], unique=False)
    op.create_table('intervencoes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('nota_id', sa.Integer(), nullable=False),
    sa.Column('usuario_id', sa.Integer(), nullable=True),
    sa.Column('tipo', sa.String(length=40), nullable=False),
    sa.Column('detalhe', sa.String(length=300), nullable=True),
    sa.Column('criado_em', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['nota_id'], ['notas_fiscais.id'], ),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuarios.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_intervencoes_criado_em'), 'intervencoes', ['criado_em'], unique=False)
    op.create_index(op.f('ix_intervencoes_nota_id'), 'intervencoes', ['nota_id'], unique=False)
    op.create_index(op.f('ix_intervencoes_tipo'), 'intervencoes', ['tipo'], unique=False)
    op.create_table('lancamentos_asura',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('nota_id', sa.Integer(), nullable=False),
    sa.Column('chave_acesso', sa.String(length=44), nullable=False),
    sa.Column('status', sa.Enum('PENDENTE', 'ENVIANDO', 'LANCADO', 'REJEITADO', 'ERRO', 'INCERTO', name='statuslancamento', native_enum=False, length=20), nullable=False),
    sa.Column('conector', sa.String(length=60), nullable=True),
    sa.Column('tentativas', sa.Integer(), nullable=False),
    sa.Column('protocolo', sa.String(length=100), nullable=True),
    sa.Column('resposta', sa.Text(), nullable=True),
    sa.Column('erro', sa.Text(), nullable=True),
    sa.Column('criado_em', sa.DateTime(timezone=True), nullable=False),
    sa.Column('ultima_tentativa_em', sa.DateTime(timezone=True), nullable=True),
    sa.Column('concluido_em', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['nota_id'], ['notas_fiscais.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('chave_acesso'),
    sa.UniqueConstraint('nota_id')
    )
    op.create_index(op.f('ix_lancamentos_asura_status'), 'lancamentos_asura', ['status'], unique=False)
    op.add_column('notas_fiscais', sa.Column('processamento_ms', sa.Integer(), server_default='0', nullable=False))
    op.add_column('notas_fiscais', sa.Column('intervencoes_humanas', sa.Integer(), server_default='0', nullable=False))
    op.add_column('notas_fiscais', sa.Column('primeira_intervencao_em', sa.DateTime(timezone=True), nullable=True))
    op.add_column('notas_fiscais', sa.Column('passou_quarentena', sa.Boolean(), server_default='0', nullable=False))
    op.add_column('notas_fiscais', sa.Column('concluida_em', sa.DateTime(timezone=True), nullable=True))
    op.create_index(op.f('ix_notas_fiscais_concluida_em'), 'notas_fiscais', ['concluida_em'], unique=False)

    # Dados existentes: quem já esteve em quarentena e quando as bloqueadas foram concluídas.
    op.execute("UPDATE notas_fiscais SET passou_quarentena = true "
               "WHERE status = 'QUARENTENA' OR quarentena_liberada_em IS NOT NULL")
    op.execute("UPDATE notas_fiscais SET concluida_em = bloqueada_em WHERE status = 'BLOQUEADA'")

    if op.get_bind().dialect.name == "postgresql":
        op.execute(TRIGGER_SQL)


def downgrade() -> None:
    op.drop_index(op.f('ix_notas_fiscais_concluida_em'), table_name='notas_fiscais')
    with op.batch_alter_table("notas_fiscais") as b:
        for col in ("concluida_em", "passou_quarentena", "primeira_intervencao_em", "intervencoes_humanas",
                    "processamento_ms"):
            b.drop_column(col)
    op.drop_index(op.f('ix_lancamentos_asura_status'), table_name='lancamentos_asura')
    op.drop_table('lancamentos_asura')
    op.drop_index(op.f('ix_intervencoes_tipo'), table_name='intervencoes')
    op.drop_index(op.f('ix_intervencoes_nota_id'), table_name='intervencoes')
    op.drop_index(op.f('ix_intervencoes_criado_em'), table_name='intervencoes')
    op.drop_table('intervencoes')
    op.drop_index(op.f('ix_execucoes_agente_iniciada_em'), table_name='execucoes_agente')
    op.drop_table('execucoes_agente')
