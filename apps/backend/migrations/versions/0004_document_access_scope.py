"""Add documents.access_scope for retrieval and source authorization.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-07

Every document carries one access scope. Retrieval (both channels) and the
source API return a chunk only when the caller holds its document's scope;
see ADR 006. Existing rows become 'public'. Scope names are lowercase tokens,
enforced by a check constraint so a typo cannot create an unreachable scope
silently.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("access_scope", sa.String(64), nullable=False, server_default="public"),
    )
    op.create_check_constraint(
        "ck_documents_access_scope_format",
        "documents",
        "access_scope ~ '^[a-z0-9][a-z0-9:-]{0,63}$'",
    )
    op.create_index("ix_documents_access_scope", "documents", ["access_scope"])


def downgrade() -> None:
    op.drop_index("ix_documents_access_scope", table_name="documents")
    op.drop_constraint("ck_documents_access_scope_format", "documents", type_="check")
    op.drop_column("documents", "access_scope")
