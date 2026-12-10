"""Esquema inicial (Fases 1 e 2), idêntico ao que `Base.metadata.create_all` gerava.

Bancos criados antes do Alembic (sem a tabela alembic_version) são marcados
nesta revisão automaticamente por `python -m app.cli init-db`, sem recriar nada.

Revision ID: 0001
Revises: 
Create Date: 2026-12-10 12:39:28.643388
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# Cópia congelada de sql/audit_imutavel.sql na época desta migração.
TRIGGERS_SQL = """
CREATE OR REPLACE FUNCTION bpo_bloquear_alteracao() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Tabela % é somente inclusão: % não permitido.', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_audit_log_imutavel ON audit_log;
CREATE TRIGGER trg_audit_log_imutavel
    BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION bpo_bloquear_alteracao();

DROP TRIGGER IF EXISTS trg_audit_log_truncate ON audit_log;
CREATE TRIGGER trg_audit_log_truncate
    BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION bpo_bloquear_alteracao();

DROP TRIGGER IF EXISTS trg_xml_arquivos_imutavel ON xml_arquivos;
CREATE TRIGGER trg_xml_arquivos_imutavel
    BEFORE UPDATE OR DELETE ON xml_arquivos
    FOR EACH ROW EXECUTE FUNCTION bpo_bloquear_alteracao();
"""

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('audit_log',
    sa.Column('id', sa.BigInteger().with_variant(sa.Integer(), 'sqlite'), nullable=False),
    sa.Column('criado_em', sa.DateTime(timezone=True), nullable=False),
    sa.Column('usuario_id', sa.Integer(), nullable=True),
    sa.Column('usuario_email', sa.String(length=200), nullable=True),
    sa.Column('acao', sa.String(length=60), nullable=False),
    sa.Column('entidade', sa.String(length=60), nullable=True),
    sa.Column('entidade_id', sa.String(length=60), nullable=True),
    sa.Column('detalhes', sa.Text(), nullable=True),
    sa.Column('ip', sa.String(length=64), nullable=True),
    sa.Column('hash_anterior', sa.String(length=64), nullable=False),
    sa.Column('hash', sa.String(length=64), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('hash')
    )
    op.create_index(op.f('ix_audit_log_acao'), 'audit_log', ['acao'], unique=False)
    op.create_index(op.f('ix_audit_log_criado_em'), 'audit_log', ['criado_em'], unique=False)
    op.create_index(op.f('ix_audit_log_usuario_id'), 'audit_log', ['usuario_id'], unique=False)
    op.create_table('fornecedores',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('cnpj', sa.String(length=14), nullable=False),
    sa.Column('razao_social', sa.String(length=200), nullable=False),
    sa.Column('nome_fantasia', sa.String(length=200), nullable=True),
    sa.Column('homologado', sa.Boolean(), nullable=False),
    sa.Column('criado_em', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_fornecedores_cnpj'), 'fornecedores', ['cnpj'], unique=True)
    op.create_table('restaurantes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('cnpj', sa.String(length=14), nullable=False),
    sa.Column('razao_social', sa.String(length=200), nullable=False),
    sa.Column('nome_fantasia', sa.String(length=200), nullable=True),
    sa.Column('ativo', sa.Boolean(), nullable=False),
    sa.Column('criado_em', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_restaurantes_cnpj'), 'restaurantes', ['cnpj'], unique=True)
    op.create_table('xml_arquivos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('tamanho_bytes', sa.Integer(), nullable=False),
    sa.Column('conteudo', sa.LargeBinary(), nullable=False),
    sa.Column('criado_em', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_xml_arquivos_sha256'), 'xml_arquivos', ['sha256'], unique=True)
    op.create_table('usuarios',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('email', sa.String(length=200), nullable=False),
    sa.Column('nome', sa.String(length=200), nullable=False),
    sa.Column('senha_hash', sa.String(length=300), nullable=False),
    sa.Column('perfil', sa.Enum('ADMIN', 'BPO', 'RESTAURANTE', 'AUDITOR', name='perfil', native_enum=False, length=20), nullable=False),
    sa.Column('restaurante_id', sa.Integer(), nullable=True),
    sa.Column('ativo', sa.Boolean(), nullable=False),
    sa.Column('falhas_login', sa.Integer(), nullable=False),
    sa.Column('bloqueado_ate', sa.DateTime(timezone=True), nullable=True),
    sa.Column('ultimo_login', sa.DateTime(timezone=True), nullable=True),
    sa.Column('criado_em', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['restaurante_id'], ['restaurantes.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_usuarios_email'), 'usuarios', ['email'], unique=True)
    op.create_table('lotes_importacao',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('origem', sa.Enum('UPLOAD', 'PASTA', 'EMAIL', 'WHATSAPP', 'API', name='origemimportacao', native_enum=False, length=20), nullable=False),
    sa.Column('usuario_id', sa.Integer(), nullable=True),
    sa.Column('descricao', sa.String(length=300), nullable=True),
    sa.Column('total', sa.Integer(), nullable=False),
    sa.Column('importados', sa.Integer(), nullable=False),
    sa.Column('duplicados', sa.Integer(), nullable=False),
    sa.Column('erros', sa.Integer(), nullable=False),
    sa.Column('criado_em', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuarios.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('notas_fiscais',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('chave_acesso', sa.String(length=44), nullable=False),
    sa.Column('modelo', sa.String(length=2), nullable=False),
    sa.Column('numero', sa.String(length=9), nullable=False),
    sa.Column('serie', sa.String(length=3), nullable=False),
    sa.Column('data_emissao', sa.DateTime(timezone=True), nullable=True),
    sa.Column('natureza_operacao', sa.String(length=200), nullable=True),
    sa.Column('emitente_cnpj', sa.String(length=14), nullable=False),
    sa.Column('emitente_razao_social', sa.String(length=200), nullable=False),
    sa.Column('destinatario_cnpj', sa.String(length=14), nullable=True),
    sa.Column('destinatario_razao_social', sa.String(length=200), nullable=True),
    sa.Column('fornecedor_id', sa.Integer(), nullable=False),
    sa.Column('restaurante_id', sa.Integer(), nullable=True),
    sa.Column('xml_id', sa.Integer(), nullable=False),
    sa.Column('valor_produtos', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_desconto', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_frete', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_seguro', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_outros', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_icms', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_icms_st', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_ipi', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_pis', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_cofins', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_total_tributos', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_total', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('protocolo_numero', sa.String(length=20), nullable=True),
    sa.Column('protocolo_cstat', sa.String(length=5), nullable=True),
    sa.Column('protocolo_data', sa.DateTime(timezone=True), nullable=True),
    sa.Column('chave_dv_valido', sa.Boolean(), nullable=False),
    sa.Column('chave_consistente', sa.Boolean(), nullable=False),
    sa.Column('status', sa.Enum('RECEBIDA', 'QUARENTENA', 'AGUARDANDO_RESTAURANTE', 'AGUARDANDO_BPO', 'APROVADA', 'BLOQUEADA', 'LANCADA', name='statusnota', native_enum=False, length=30), nullable=False),
    sa.Column('nivel_risco', sa.Enum('BAIXO', 'MEDIO', 'ALTO', 'CRITICO', name='nivelrisco', native_enum=False, length=10), nullable=True),
    sa.Column('origem', sa.Enum('UPLOAD', 'PASTA', 'EMAIL', 'WHATSAPP', 'API', name='origemimportacao', native_enum=False, length=20), nullable=False),
    sa.Column('importado_por_id', sa.Integer(), nullable=True),
    sa.Column('importado_em', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['fornecedor_id'], ['fornecedores.id'], ),
    sa.ForeignKeyConstraint(['importado_por_id'], ['usuarios.id'], ),
    sa.ForeignKeyConstraint(['restaurante_id'], ['restaurantes.id'], ),
    sa.ForeignKeyConstraint(['xml_id'], ['xml_arquivos.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_nota_status_restaurante', 'notas_fiscais', ['status', 'restaurante_id'], unique=False)
    op.create_index(op.f('ix_notas_fiscais_chave_acesso'), 'notas_fiscais', ['chave_acesso'], unique=True)
    op.create_index(op.f('ix_notas_fiscais_destinatario_cnpj'), 'notas_fiscais', ['destinatario_cnpj'], unique=False)
    op.create_index(op.f('ix_notas_fiscais_emitente_cnpj'), 'notas_fiscais', ['emitente_cnpj'], unique=False)
    op.create_index(op.f('ix_notas_fiscais_importado_em'), 'notas_fiscais', ['importado_em'], unique=False)
    op.create_index(op.f('ix_notas_fiscais_status'), 'notas_fiscais', ['status'], unique=False)
    op.create_table('arquivos_recebidos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('lote_id', sa.Integer(), nullable=True),
    sa.Column('origem', sa.Enum('UPLOAD', 'PASTA', 'EMAIL', 'WHATSAPP', 'API', name='origemimportacao', native_enum=False, length=20), nullable=False),
    sa.Column('nome_arquivo', sa.String(length=300), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=True),
    sa.Column('tamanho_bytes', sa.Integer(), nullable=False),
    sa.Column('resultado', sa.Enum('IMPORTADO', 'DUPLICADO', 'ERRO', name='resultadoimportacao', native_enum=False, length=20), nullable=False),
    sa.Column('mensagem', sa.Text(), nullable=True),
    sa.Column('nota_id', sa.Integer(), nullable=True),
    sa.Column('usuario_id', sa.Integer(), nullable=True),
    sa.Column('remetente', sa.String(length=300), nullable=True),
    sa.Column('criado_em', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['lote_id'], ['lotes_importacao.id'], ),
    sa.ForeignKeyConstraint(['nota_id'], ['notas_fiscais.id'], ),
    sa.ForeignKeyConstraint(['usuario_id'], ['usuarios.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_arquivos_recebidos_criado_em'), 'arquivos_recebidos', ['criado_em'], unique=False)
    op.create_index(op.f('ix_arquivos_recebidos_lote_id'), 'arquivos_recebidos', ['lote_id'], unique=False)
    op.create_index(op.f('ix_arquivos_recebidos_resultado'), 'arquivos_recebidos', ['resultado'], unique=False)
    op.create_index(op.f('ix_arquivos_recebidos_sha256'), 'arquivos_recebidos', ['sha256'], unique=False)
    op.create_table('notas_itens',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('nota_id', sa.Integer(), nullable=False),
    sa.Column('numero_item', sa.Integer(), nullable=False),
    sa.Column('codigo_produto', sa.String(length=60), nullable=False),
    sa.Column('ean', sa.String(length=14), nullable=True),
    sa.Column('descricao', sa.String(length=300), nullable=False),
    sa.Column('ncm', sa.String(length=8), nullable=True),
    sa.Column('cfop', sa.String(length=4), nullable=True),
    sa.Column('unidade', sa.String(length=6), nullable=False),
    sa.Column('quantidade', sa.Numeric(precision=15, scale=4), nullable=False),
    sa.Column('valor_unitario', sa.Numeric(precision=21, scale=10), nullable=False),
    sa.Column('valor_total', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_desconto', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_frete', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_icms', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_ipi', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_pis', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_cofins', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.ForeignKeyConstraint(['nota_id'], ['notas_fiscais.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('nota_id', 'numero_item')
    )
    op.create_index(op.f('ix_notas_itens_nota_id'), 'notas_itens', ['nota_id'], unique=False)
    op.create_table('ocorrencias',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('nota_id', sa.Integer(), nullable=False),
    sa.Column('codigo', sa.String(length=50), nullable=False),
    sa.Column('descricao', sa.Text(), nullable=False),
    sa.Column('nivel', sa.Enum('BAIXO', 'MEDIO', 'ALTO', 'CRITICO', name='nivelrisco', native_enum=False, length=10), nullable=False),
    sa.Column('resolvida', sa.Boolean(), nullable=False),
    sa.Column('criado_em', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['nota_id'], ['notas_fiscais.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_ocorrencias_codigo'), 'ocorrencias', ['codigo'], unique=False)
    op.create_index(op.f('ix_ocorrencias_nota_id'), 'ocorrencias', ['nota_id'], unique=False)
    if op.get_bind().dialect.name == "postgresql":
        op.execute(TRIGGERS_SQL)


def downgrade() -> None:
    op.drop_index(op.f('ix_ocorrencias_nota_id'), table_name='ocorrencias')
    op.drop_index(op.f('ix_ocorrencias_codigo'), table_name='ocorrencias')
    op.drop_table('ocorrencias')
    op.drop_index(op.f('ix_notas_itens_nota_id'), table_name='notas_itens')
    op.drop_table('notas_itens')
    op.drop_index(op.f('ix_arquivos_recebidos_sha256'), table_name='arquivos_recebidos')
    op.drop_index(op.f('ix_arquivos_recebidos_resultado'), table_name='arquivos_recebidos')
    op.drop_index(op.f('ix_arquivos_recebidos_lote_id'), table_name='arquivos_recebidos')
    op.drop_index(op.f('ix_arquivos_recebidos_criado_em'), table_name='arquivos_recebidos')
    op.drop_table('arquivos_recebidos')
    op.drop_index(op.f('ix_notas_fiscais_status'), table_name='notas_fiscais')
    op.drop_index(op.f('ix_notas_fiscais_importado_em'), table_name='notas_fiscais')
    op.drop_index(op.f('ix_notas_fiscais_emitente_cnpj'), table_name='notas_fiscais')
    op.drop_index(op.f('ix_notas_fiscais_destinatario_cnpj'), table_name='notas_fiscais')
    op.drop_index(op.f('ix_notas_fiscais_chave_acesso'), table_name='notas_fiscais')
    op.drop_index('ix_nota_status_restaurante', table_name='notas_fiscais')
    op.drop_table('notas_fiscais')
    op.drop_table('lotes_importacao')
    op.drop_index(op.f('ix_usuarios_email'), table_name='usuarios')
    op.drop_table('usuarios')
    op.drop_index(op.f('ix_xml_arquivos_sha256'), table_name='xml_arquivos')
    op.drop_table('xml_arquivos')
    op.drop_index(op.f('ix_restaurantes_cnpj'), table_name='restaurantes')
    op.drop_table('restaurantes')
    op.drop_index(op.f('ix_fornecedores_cnpj'), table_name='fornecedores')
    op.drop_table('fornecedores')
    op.drop_index(op.f('ix_audit_log_usuario_id'), table_name='audit_log')
    op.drop_index(op.f('ix_audit_log_criado_em'), table_name='audit_log')
    op.drop_index(op.f('ix_audit_log_acao'), table_name='audit_log')
    op.drop_table('audit_log')
