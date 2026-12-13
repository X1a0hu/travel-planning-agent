"""公开对话使用消息归并器，调研过程仅保留本轮。"""

from typing import Annotated, Any, Literal, Optional

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages
from typing_extensions import TypedDict

try:
    import travel_agent.contracts as contracts
except ModuleNotFoundError as exc:
    if exc.name != "travel_agent.contracts":
        raise
    contracts = None
    from travel_agent.graph._legacy import TripRequest
else:
    TripRequest = contracts.TripRequest

QueryMode = Literal["simple", "full", "clarify"]
ScenarioType = Literal["simple", "complex", "multi_destination"]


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
    missing_field_codes: list[str]
    itinerary: dict[str, Any] | None
    sources: dict[str, Any]
    error: dict[str, Any] | None
    savings: float | None
    savings_items: list[dict[str, Any]]
    # 工作区与上一次成功的投影分开，避免调研中途覆盖已校验的证据。
    required_calls: list[dict[str, Any]]
    dated_calls: list[dict[str, Any]]
    draft_plan: dict[str, Any] | None
    pending_sources: dict[str, Any]
    previous_request: dict[str, Any]
    reduce_budget: bool
    today: str
