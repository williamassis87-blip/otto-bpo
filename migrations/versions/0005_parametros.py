"""Parâmetros configuráveis pela administração (relatórios: tempo manual de referência e prazos por etapa).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10 21:00:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "parametros",
        sa.Column("chave", sa.String(length=80), nullable=False),
        sa.Column("valor", sa.String(length=300), nullable=False),
        sa.Column("atualizado_por_id", sa.Integer(), nullable=True),
        sa.Column("atualizado_em", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["atualizado_por_id"], ["usuarios.id"]),
        sa.PrimaryKeyConstraint("chave"),
    )


def downgrade() -> None:
    op.drop_table("parametros")
