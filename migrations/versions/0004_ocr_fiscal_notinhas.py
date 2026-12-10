"""OCR Fiscal Inteligente: notinhas fotografadas, catálogo de produtos do Asura e vínculos memorizados.

- documentos_compra / _paginas / _itens: a notinha, as fotos originais (conteúdo
  imutável por trigger) e os itens extraídos/corrigidos.
- produtos_asura / vinculos_produto: espelho do catálogo do Asura, cadastros novos
  pendentes de aprovação e relacionamentos aprovados (reaproveitados pelo agente).
- lancamentos_asura passa a aceitar notinhas (referencia = chave de idempotência).
- intervencoes passa a aceitar notinhas.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-10 13:43:34.051390
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# Fotos originais são evidência: o conteúdo não pode ser trocado nem a página apagada.
TRIGGER_SQL = """
CREATE OR REPLACE FUNCTION bpo_bloquear_troca_de_imagem() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' OR NEW.conteudo IS DISTINCT FROM OLD.conteudo OR NEW.sha256 IS DISTINCT FROM OLD.sha256 THEN
        RAISE EXCEPTION 'Tabela % é somente inclusão: % não permitido.', TG_TABLE_NAME, TG_OP
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_paginas_compra_imutavel ON documentos_compra_paginas;
CREATE TRIGGER trg_paginas_compra_imutavel
    BEFORE UPDATE OR DELETE ON documentos_compra_paginas
    FOR EACH ROW EXECUTE FUNCTION bpo_bloquear_troca_de_imagem();
"""


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('produtos_asura',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('codigo', sa.String(length=60), nullable=True),
    sa.Column('descricao', sa.String(length=300), nullable=False),
    sa.Column('descricao_normalizada', sa.String(length=300), nullable=False),
    sa.Column('unidade', sa.String(length=10), nullable=False),
    sa.Column('ean', sa.String(length=14), nullable=True),
    sa.Column('situacao', sa.Enum('ATIVO', 'PENDENTE_APROVACAO', 'APROVADO_SEM_CODIGO', 'RECUSADO', 'INATIVO', name='situacaoproduto', native_enum=False, length=30), nullable=False),
    sa.Column('origem', sa.String(length=30), nullable=False),
    sa.Column('solicitado_por_id', sa.Integer(), nullable=True),
    sa.Column('decidido_por_id', sa.Integer(), nullable=True),
    sa.Column('decidido_em', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observacao', sa.Text(), nullable=True),
    sa.Column('criado_em', sa.DateTime(timezone=True), nullable=False),
    sa.Column('atualizado_em', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['decidido_por_id'], ['usuarios.id'], ),
    sa.ForeignKeyConstraint(['solicitado_por_id'], ['usuarios.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('codigo')
    )
    op.create_index(op.f('ix_produtos_asura_descricao_normalizada'), 'produtos_asura', ['descricao_normalizada'], unique=False)
    op.create_index(op.f('ix_produtos_asura_ean'), 'produtos_asura', ['ean'], unique=False)
    op.create_index(op.f('ix_produtos_asura_situacao'), 'produtos_asura', ['situacao'], unique=False)
    op.create_table('documentos_compra',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('restaurante_id', sa.Integer(), nullable=False),
    sa.Column('status', sa.Enum('RECEBIDO', 'ERRO_LEITURA', 'EM_CONFERENCIA', 'AGUARDANDO_RESTAURANTE', 'AGUARDANDO_BPO', 'APROVADO', 'LIBERADO', 'LANCADO', 'RECUSADO', name='statusdocumentocompra', native_enum=False, length=30), nullable=False),
    sa.Column('tipo', sa.Enum('NFCE', 'NFE', 'CUPOM_SAT', 'COMPROVANTE', 'INDEFINIDO', name='tipodocumentocompra', native_enum=False, length=20), nullable=False),
    sa.Column('origem', sa.Enum('UPLOAD', 'PASTA', 'EMAIL', 'WHATSAPP', 'API', name='origemimportacao', native_enum=False, length=20), nullable=False),
    sa.Column('remetente', sa.String(length=300), nullable=True),
    sa.Column('estabelecimento', sa.String(length=200), nullable=True),
    sa.Column('cnpj_emitente', sa.String(length=14), nullable=True),
    sa.Column('data_emissao', sa.DateTime(timezone=True), nullable=True),
    sa.Column('numero', sa.String(length=20), nullable=True),
    sa.Column('serie', sa.String(length=5), nullable=True),
    sa.Column('chave_acesso', sa.String(length=44), nullable=True),
    sa.Column('qrcode', sa.Text(), nullable=True),
    sa.Column('consumidor_documento', sa.String(length=14), nullable=True),
    sa.Column('valor_bruto', sa.Numeric(precision=15, scale=2), nullable=True),
    sa.Column('valor_total', sa.Numeric(precision=15, scale=2), nullable=True),
    sa.Column('valor_desconto', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_acrescimo', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_itens', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('divergente', sa.Boolean(), nullable=False),
    sa.Column('divergencias', sa.Text(), nullable=True),
    sa.Column('avisos', sa.Text(), nullable=True),
    sa.Column('situacao_fiscal', sa.Enum('NAO_VERIFICADA', 'AUTORIZADA', 'CANCELADA', 'DENEGADA', 'INEXISTENTE', 'ERRO', name='situacaosefaz', native_enum=False, length=20), nullable=True),
    sa.Column('situacao_fiscal_detalhe', sa.String(length=300), nullable=True),
    sa.Column('nota_fiscal_id', sa.Integer(), nullable=True),
    sa.Column('assinatura', sa.String(length=64), nullable=True),
    sa.Column('duplicado_de_id', sa.Integer(), nullable=True),
    sa.Column('texto_ocr', sa.Text(), nullable=True),
    sa.Column('confianca_ocr', sa.Numeric(precision=5, scale=2), nullable=True),
    sa.Column('processamento_ms', sa.Integer(), nullable=False),
    sa.Column('processado_em', sa.DateTime(timezone=True), nullable=True),
    sa.Column('intervencoes_humanas', sa.Integer(), nullable=False),
    sa.Column('enviado_por_id', sa.Integer(), nullable=True),
    sa.Column('criado_em', sa.DateTime(timezone=True), nullable=False),
    sa.Column('confirmado_por_id', sa.Integer(), nullable=True),
    sa.Column('confirmado_em', sa.DateTime(timezone=True), nullable=True),
    sa.Column('confirmacao_obs', sa.Text(), nullable=True),
    sa.Column('confirmacao_ip', sa.String(length=64), nullable=True),
    sa.Column('aprovado_por_id', sa.Integer(), nullable=True),
    sa.Column('aprovado_em', sa.DateTime(timezone=True), nullable=True),
    sa.Column('aprovacao_obs', sa.Text(), nullable=True),
    sa.Column('recusado_por_id', sa.Integer(), nullable=True),
    sa.Column('recusado_em', sa.DateTime(timezone=True), nullable=True),
    sa.Column('motivo_recusa', sa.Text(), nullable=True),
    sa.Column('concluido_em', sa.DateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['aprovado_por_id'], ['usuarios.id'], ),
    sa.ForeignKeyConstraint(['confirmado_por_id'], ['usuarios.id'], ),
    sa.ForeignKeyConstraint(['duplicado_de_id'], ['documentos_compra.id'], ),
    sa.ForeignKeyConstraint(['enviado_por_id'], ['usuarios.id'], ),
    sa.ForeignKeyConstraint(['nota_fiscal_id'], ['notas_fiscais.id'], ),
    sa.ForeignKeyConstraint(['recusado_por_id'], ['usuarios.id'], ),
    sa.ForeignKeyConstraint(['restaurante_id'], ['restaurantes.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_documentos_compra_assinatura'), 'documentos_compra', ['assinatura'], unique=False)
    op.create_index(op.f('ix_documentos_compra_chave_acesso'), 'documentos_compra', ['chave_acesso'], unique=False)
    op.create_index(op.f('ix_documentos_compra_cnpj_emitente'), 'documentos_compra', ['cnpj_emitente'], unique=False)
    op.create_index(op.f('ix_documentos_compra_criado_em'), 'documentos_compra', ['criado_em'], unique=False)
    op.create_index(op.f('ix_documentos_compra_restaurante_id'), 'documentos_compra', ['restaurante_id'], unique=False)
    op.create_index(op.f('ix_documentos_compra_status'), 'documentos_compra', ['status'], unique=False)
    op.create_table('vinculos_produto',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('fornecedor_cnpj', sa.String(length=14), nullable=False),
    sa.Column('texto_normalizado', sa.String(length=300), nullable=False),
    sa.Column('codigo_fornecedor', sa.String(length=60), nullable=True),
    sa.Column('descricao_exemplo', sa.String(length=300), nullable=False),
    sa.Column('produto_id', sa.Integer(), nullable=False),
    sa.Column('unidade_origem', sa.String(length=10), nullable=True),
    sa.Column('fator_conversao', sa.Numeric(precision=15, scale=6), nullable=False),
    sa.Column('aprovado_por_id', sa.Integer(), nullable=True),
    sa.Column('aprovado_em', sa.DateTime(timezone=True), nullable=False),
    sa.Column('usos', sa.Integer(), nullable=False),
    sa.Column('ultimo_uso_em', sa.DateTime(timezone=True), nullable=True),
    sa.Column('ativo', sa.Boolean(), nullable=False),
    sa.ForeignKeyConstraint(['aprovado_por_id'], ['usuarios.id'], ),
    sa.ForeignKeyConstraint(['produto_id'], ['produtos_asura.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('fornecedor_cnpj', 'texto_normalizado', name='uq_vinculo_texto')
    )
    op.create_index(op.f('ix_vinculos_produto_fornecedor_cnpj'), 'vinculos_produto', ['fornecedor_cnpj'], unique=False)
    op.create_index(op.f('ix_vinculos_produto_produto_id'), 'vinculos_produto', ['produto_id'], unique=False)
    op.create_table('documentos_compra_itens',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('documento_id', sa.Integer(), nullable=False),
    sa.Column('ordem', sa.Integer(), nullable=False),
    sa.Column('codigo', sa.String(length=60), nullable=True),
    sa.Column('ean', sa.String(length=14), nullable=True),
    sa.Column('descricao_ocr', sa.String(length=300), nullable=True),
    sa.Column('descricao', sa.String(length=300), nullable=False),
    sa.Column('quantidade', sa.Numeric(precision=15, scale=4), nullable=False),
    sa.Column('unidade', sa.String(length=6), nullable=False),
    sa.Column('valor_unitario', sa.Numeric(precision=21, scale=10), nullable=False),
    sa.Column('valor_desconto', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('valor_total', sa.Numeric(precision=15, scale=2), nullable=False),
    sa.Column('confianca', sa.Numeric(precision=5, scale=2), nullable=True),
    sa.Column('corrigido', sa.Boolean(), nullable=False),
    sa.Column('produto_id', sa.Integer(), nullable=True),
    sa.Column('fator_conversao', sa.Numeric(precision=15, scale=6), nullable=True),
    sa.Column('vinculo_tipo', sa.String(length=30), nullable=True),
    sa.Column('vinculo_score', sa.Numeric(precision=5, scale=3), nullable=True),
    sa.Column('sugestoes', sa.Text(), nullable=True),
    sa.ForeignKeyConstraint(['documento_id'], ['documentos_compra.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['produto_id'], ['produtos_asura.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_documentos_compra_itens_documento_id'), 'documentos_compra_itens', ['documento_id'], unique=False)
    op.create_table('documentos_compra_paginas',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('documento_id', sa.Integer(), nullable=False),
    sa.Column('ordem', sa.Integer(), nullable=False),
    sa.Column('nome_arquivo', sa.String(length=300), nullable=False),
    sa.Column('mime', sa.String(length=60), nullable=False),
    sa.Column('sha256', sa.String(length=64), nullable=False),
    sa.Column('tamanho_bytes', sa.Integer(), nullable=False),
    sa.Column('conteudo', sa.LargeBinary(), nullable=False),
    sa.Column('largura', sa.Integer(), nullable=True),
    sa.Column('altura', sa.Integer(), nullable=True),
    sa.Column('angulo_correcao', sa.Numeric(precision=6, scale=2), nullable=True),
    sa.Column('qualidade', sa.Numeric(precision=6, scale=2), nullable=True),
    sa.Column('texto_ocr', sa.Text(), nullable=True),
    sa.Column('confianca_ocr', sa.Numeric(precision=5, scale=2), nullable=True),
    sa.Column('criado_em', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['documento_id'], ['documentos_compra.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_documentos_compra_paginas_documento_id'), 'documentos_compra_paginas', ['documento_id'], unique=False)
    op.create_index(op.f('ix_documentos_compra_paginas_sha256'), 'documentos_compra_paginas', ['sha256'], unique=False)
    with op.batch_alter_table("intervencoes") as b:
        b.add_column(sa.Column("documento_compra_id", sa.Integer(), nullable=True))
        b.alter_column("nota_id", existing_type=sa.Integer(), nullable=True)
        b.create_index("ix_intervencoes_documento_compra_id", ["documento_compra_id"])
        b.create_foreign_key("fk_intervencao_documento", "documentos_compra", ["documento_compra_id"], ["id"])

    with op.batch_alter_table("lancamentos_asura") as b:
        b.add_column(sa.Column("documento_compra_id", sa.Integer(), nullable=True))
        b.add_column(sa.Column("referencia", sa.String(length=60), nullable=True))
        b.alter_column("nota_id", existing_type=sa.Integer(), nullable=True)
        b.alter_column("chave_acesso", existing_type=sa.String(length=44), nullable=True)
    op.execute("UPDATE lancamentos_asura SET referencia = chave_acesso")
    with op.batch_alter_table("lancamentos_asura") as b:
        b.alter_column("referencia", existing_type=sa.String(length=60), nullable=False)
        b.create_unique_constraint("uq_lancamentos_asura_referencia", ["referencia"])
        b.create_unique_constraint("uq_lancamentos_asura_documento", ["documento_compra_id"])
        b.create_foreign_key("fk_lancamento_documento", "documentos_compra", ["documento_compra_id"], ["id"])

    if op.get_bind().dialect.name == "postgresql":
        op.execute(TRIGGER_SQL)


def downgrade() -> None:
    op.execute("DELETE FROM lancamentos_asura WHERE nota_id IS NULL")
    with op.batch_alter_table("lancamentos_asura") as b:
        b.drop_constraint("fk_lancamento_documento", type_="foreignkey")
        b.drop_constraint("uq_lancamentos_asura_documento", type_="unique")
        b.drop_constraint("uq_lancamentos_asura_referencia", type_="unique")
        b.drop_column("referencia")
        b.drop_column("documento_compra_id")
        b.alter_column("nota_id", existing_type=sa.Integer(), nullable=False)
        b.alter_column("chave_acesso", existing_type=sa.String(length=44), nullable=False)
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_paginas_compra_imutavel ON documentos_compra_paginas")
    with op.batch_alter_table("intervencoes") as b:
        b.drop_constraint("fk_intervencao_documento", type_="foreignkey")
        b.drop_index("ix_intervencoes_documento_compra_id")
        b.drop_column("documento_compra_id")
    for idx, tab in (("ix_documentos_compra_paginas_sha256", "documentos_compra_paginas"),
                     ("ix_documentos_compra_paginas_documento_id", "documentos_compra_paginas")):
        op.drop_index(idx, table_name=tab)
    op.drop_table("documentos_compra_paginas")
    op.drop_index("ix_documentos_compra_itens_documento_id", table_name="documentos_compra_itens")
    op.drop_table("documentos_compra_itens")
    op.drop_index("ix_vinculos_produto_produto_id", table_name="vinculos_produto")
    op.drop_index("ix_vinculos_produto_fornecedor_cnpj", table_name="vinculos_produto")
    op.drop_table("vinculos_produto")
    for idx in ("status", "restaurante_id", "criado_em", "cnpj_emitente", "chave_acesso", "assinatura"):
        op.drop_index(f"ix_documentos_compra_{idx}", table_name="documentos_compra")
    op.drop_table("documentos_compra")
    for idx in ("situacao", "ean", "descricao_normalizada"):
        op.drop_index(f"ix_produtos_asura_{idx}", table_name="produtos_asura")
    op.drop_table("produtos_asura")
