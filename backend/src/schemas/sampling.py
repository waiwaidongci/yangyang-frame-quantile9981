from pydantic import BaseModel, ConfigDict, Field


class Measurement(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    shot_id: str = Field(min_length=1, max_length=64)
    actual_minutes: float = Field(ge=0.01, le=1440)


class ActualsSubmit(BaseModel):
    model_config = ConfigDict(extra='forbid')
    measurements: list[Measurement] = Field(min_length=1, max_length=500)


class SamplingInfo(BaseModel):
    id: int
    run_id: int
    status: str
    created_at: str
    seed: int
    surplus_minutes: int
    leftover_minutes: int
    replicates: int
    shots: list[dict]
    estimate: dict | None
