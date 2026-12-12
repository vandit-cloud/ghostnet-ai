"""Keep the AI's per-frame warnings on the processing job.

Revision ID: 0006
Revises: 0005

Adds processing_jobs.ai_warnings (JSON, default {}): the AI contract's
`warnings` folded into {message: frames that raised it}. Until now the backend
read them and dropped them, so a frame with ping dropout, a non-sonar upload or
a survey with no geometry produced a quiet, plausible-looking result with no
reason attached.

Existing jobs get {} -- their warnings were never kept and cannot be rebuilt
without re-processing.

NOTE: beta/reviewed-learning carries its own 0006/0007 (frame_labels). When
that branch is merged, renumber one chain rather than letting Alembic fork.
"""

from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "processing_jobs",
        sa.Column("ai_warnings", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
    )


def downgrade() -> None:
    op.drop_column("processing_jobs", "ai_warnings")
