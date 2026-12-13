"""保留旧版独立图的需求类型，仅用于尚无公共契约的安装。"""

from pydantic import BaseModel, Field, field_validator


class TripRequest(BaseModel):
    origin: str = ""
    destinations: list[str] = Field(default_factory=list)
    travel_days: int = Field(default=0, ge=0)
    budget: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    travel_date: str = ""
    preferences: list[str] = Field(default_factory=list)
    is_round_trip: bool = True
    has_special_needs: bool = False
    needs_deep_analysis: bool = False
    is_new_trip: bool = False

    @field_validator("destinations", mode="before")
    @classmethod
    def accept_destination_text(cls, value):
        return [value] if isinstance(value, str) else value
