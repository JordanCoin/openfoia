"""agencies: FOIA.gov directory id, parent agency and published response times

Revision ID: 010
Revises: 009
Create Date: 2026-12-08

`openfoia agency sync` fills these from the FOIA.gov agency directory.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "010"
down_revision: str | None = "009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agencies", sa.Column("foiagov_id", sa.String(36), nullable=True))
    op.add_column("agencies", sa.Column("parent_agency", sa.String(255), nullable=True))
    op.add_column("agencies", sa.Column("median_days_simple", sa.Float(), nullable=True))
    op.add_column("agencies", sa.Column("median_days_complex", sa.Float(), nullable=True))
    op.add_column("agencies", sa.Column("stats_year", sa.Integer(), nullable=True))
    op.add_column("agencies", sa.Column("directory_synced_at", sa.DateTime(), nullable=True))
    op.create_index("ix_agencies_foiagov_id", "agencies", ["foiagov_id"])


def downgrade() -> None:
    op.drop_index("ix_agencies_foiagov_id", table_name="agencies")
    with op.batch_alter_table("agencies") as batch:
        for column in (
            "directory_synced_at",
            "stats_year",
            "median_days_complex",
            "median_days_simple",
            "parent_agency",
            "foiagov_id",
        ):
            batch.drop_column(column)
