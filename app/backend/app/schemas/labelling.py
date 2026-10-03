import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

#: [x1, y1, x2, y2] in frame pixels, top-left origin -- the same frame the
#: detections' bbox lives in, but corners rather than x/y/w/h, because that is
#: what a drag produces and what YOLO export converts from.
Box = list[float]


class LabellingConfigOut(BaseModel):
    classes: list[str]
    routes: dict[str, str]
    stamps: dict[str, dict[str, float]]


class PrelabelOut(BaseModel):
    id: str
    label_class: str
    box: Box
    polygon: list[list[float]] | None = None
    score: float
    below_floor: bool
    source: str


class ClickIn(BaseModel):
    label_class: str
    x: float = Field(ge=0)
    y: float = Field(ge=0)


class ClickOut(BaseModel):
    route: str
    box: Box | None
    source: str
    score: float | None
    #: True: add as a finished label. False: show as a suggestion to adjust.
    autofill: bool


class LabelIn(BaseModel):
    label_class: str
    box: Box = Field(min_length=4, max_length=4)
    polygon: list[list[float]] | None = None
    source: str
    model_score: float | None = None


class LabelOut(LabelIn):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID


class SaveLabelsIn(BaseModel):
    mode: str
    started_at: datetime
    finished_at: datetime
    prelabels_shown: int = Field(0, ge=0)
    labels: list[LabelIn]
    #: The painted ghost_net layer: base64 PNG at the frame's exact size, net
    #: pixels non-transparent. When present, it replaces any ghost_net boxes.
    net_mask_png: str | None = Field(None, max_length=20_000_000)
    #: "brush" if a person painted or edited it, "unet" if the model's outline
    #: was accepted untouched -- the trial needs to tell the two apart.
    net_mask_source: str | None = None


class LabellingSessionOut(BaseModel):
    id: uuid.UUID
    frame_id: uuid.UUID
    labeller: str
    mode: str
    started_at: datetime
    finished_at: datetime
    seconds: float
    prelabels_shown: int
    has_net_mask: bool = False
    labels: list[LabelOut]


class LabellingFrameOut(BaseModel):
    id: uuid.UUID
    frame_id: str
    survey_id: uuid.UUID
    n_sessions: int
    n_labels: int | None
    last_labelled_at: datetime | None
