"""Painted ghost_net masks on labelling sessions.

Revision ID: 0007
Revises: 0006

Adds labelling_sessions.net_mask_reference (nullable): where the brush-painted
net mask PNG for that save is stored. Nets are thin, dotted chains, so the
label is a pixel mask rather than a box (see the U-Net decision); the mask is
kept as painted and polygons are only derived from it.

Purely additive.
"""

from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("labelling_sessions", sa.Column("net_mask_reference", sa.String(1000), nullable=True))


def downgrade() -> None:
    op.drop_column("labelling_sessions", "net_mask_reference")
