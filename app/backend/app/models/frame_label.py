import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class LabellingSession(Base):
    """One save of one frame by one labeller -- the unit the timed trial counts.

    Append-only: re-labelling a frame adds a session rather than rewriting the
    last one, and a frame's current labels are its newest session's. The old
    sessions are the record of what a correction changed, which is what the
    reviewed-learning loop will feed on.

    `mode` is "hand" (no pre-labels, no click tools) or "tool". The pair of
    timestamps comes from the client: it is when the labeller opened and saved
    the frame, which the server cannot observe.
    """

    __tablename__ = "labelling_sessions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    frame_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sonar_frames.id", ondelete="CASCADE"), nullable=False)
    labeller: Mapped[str] = mapped_column(String(150), nullable=False)
    mode: Mapped[str] = mapped_column(String(10), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    prelabels_shown: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: Storage reference of the painted ghost_net mask (PNG, frame-sized, net
    #: pixels non-zero), or None. The MASK is the ground truth for nets -- the
    #: polygons on frame_labels are derived from it for display and box export,
    #: and lose detail on dotted chains that the pixels keep.
    net_mask_reference: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    labels: Mapped[list["FrameLabel"]] = relationship(back_populates="session", cascade="all, delete-orphan")


class FrameLabel(Base):
    """A training label: one box (plus an outline for nets) in frame pixels.

    `label_class` is a TRAINING class (wreck, plane, debris, ghost_pot,
    ghost_net), not a contract class -- the contract folds wreck, plane and
    ghost_pot into debris, and a label that cannot tell a wreck from a pot is
    no use for training. `source` records how the box was made (prelabel,
    sam, stamp, manual, unet), so the trial can say which tool earned its keep.
    """

    __tablename__ = "frame_labels"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("labelling_sessions.id", ondelete="CASCADE"), nullable=False
    )
    label_class: Mapped[str] = mapped_column(String(30), nullable=False)
    x1: Mapped[float] = mapped_column(Float, nullable=False)
    y1: Mapped[float] = mapped_column(Float, nullable=False)
    x2: Mapped[float] = mapped_column(Float, nullable=False)
    y2: Mapped[float] = mapped_column(Float, nullable=False)
    polygon: Mapped[list | None] = mapped_column(JSON, nullable=True)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    model_score: Mapped[float | None] = mapped_column(Float, nullable=True)

    session: Mapped[LabellingSession] = relationship(back_populates="labels")
