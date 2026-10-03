"""Labelling screen: labelling_sessions and frame_labels.

Revision ID: 0006
Revises: 0005

Adds:
- labelling_sessions -- one save of one frame by one labeller, with the
  client's open/save timestamps and mode ("hand" | "tool") for the timed
  hand-vs-tool trial. Append-only; a frame's current labels are its newest
  session's.
- frame_labels -- training-class boxes (and net outlines) in frame pixels,
  each tagged with how it was made (prelabel, sam, stamp, manual, unet).

Purely additive: no existing table or row is touched.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "labelling_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("frame_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sonar_frames.id", ondelete="CASCADE"), nullable=False),
        sa.Column("labeller", sa.String(150), nullable=False),
        sa.Column("mode", sa.String(10), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("prelabels_shown", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_labelling_sessions_frame_id", "labelling_sessions", ["frame_id"])
    op.create_table(
        "frame_labels",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "session_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("labelling_sessions.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("label_class", sa.String(30), nullable=False),
        sa.Column("x1", sa.Float(), nullable=False),
        sa.Column("y1", sa.Float(), nullable=False),
        sa.Column("x2", sa.Float(), nullable=False),
        sa.Column("y2", sa.Float(), nullable=False),
        sa.Column("polygon", sa.JSON(), nullable=True),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("model_score", sa.Float(), nullable=True),
    )
    op.create_index("ix_frame_labels_session_id", "frame_labels", ["session_id"])


def downgrade() -> None:
    op.drop_index("ix_frame_labels_session_id", table_name="frame_labels")
    op.drop_table("frame_labels")
    op.drop_index("ix_labelling_sessions_frame_id", table_name="labelling_sessions")
    op.drop_table("labelling_sessions")
