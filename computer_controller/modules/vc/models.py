from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints

TurnMode = Literal["continuous", "ptt"]

SpokenText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: TurnMode = "continuous"


class SayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: SpokenText


class ListenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Provisional: the 30 s default and 600 s upper bound have no source; settle with S6_CLIENT_AND_SKILL's listen loop.
    timeout_s: float = Field(default=30.0, gt=0, le=600)


class ToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on: StrictBool


class HealthResponse(BaseModel):
    status: str
    service: str
