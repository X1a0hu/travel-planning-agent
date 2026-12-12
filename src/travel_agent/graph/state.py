"""公开对话使用消息归并器，调研过程仅保留本轮。"""

from typing import Annotated, Any, Literal, Optional

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field, field_validator
from typing_extensions import TypedDict

QueryMode = Literal["simple", "full", "clarify"]
ScenarioType = Literal["simple", "complex", "multi_destination"]


class TripRequest(BaseModel):
    origin: str = ""
    destinations: list[str] = Field(default_factory=list)
    travel_days: int = 0
    budget: float = 0.0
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


class TravelAgentState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    trip_request: dict[str, Any]
    query_mode: QueryMode
    scenario_type: ScenarioType
    missing_fields: list[str]
    r1_strategy: Optional[dict[str, Any]]
    r1_warning: Optional[str]
    research_messages: list[AnyMessage]
    tool_trace: list[dict[str, Any]]
    research_steps: int
    max_research_steps: int
    final_answer: str
