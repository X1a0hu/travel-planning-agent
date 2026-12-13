import json
from unittest.mock import AsyncMock, Mock

import pytest

from travel_agent import cli


@pytest.fixture
def runtime(monkeypatch):
    manager = Mock(aclose=AsyncMock())
    saver = Mock(adelete_thread=AsyncMock())
    invoke = AsyncMock(return_value={"final_answer": "答复", "missing_field_codes": ["origin"],
                                     "research_messages": ["内部调研"]})
    monkeypatch.setattr(cli, "MCPManager", lambda: manager)
    monkeypatch.setattr(cli, "MemorySaver", lambda: saver)
    monkeypatch.setattr(cli, "build_travel_graph", Mock(return_value="graph"))
    monkeypatch.setattr(cli, "invoke_travel_graph", invoke)
    return manager, saver, invoke


async def test_query_and_json_projection(runtime, capsys):
    manager, _, invoke = runtime
    await cli.run("杭州")
    assert capsys.readouterr().out.strip() == "答复"
    await cli.run("杭州", output_json=True)
    assert json.loads(capsys.readouterr().out) == {"final_answer": "答复", "missing_field_codes": ["origin"]}
    assert invoke.await_count == manager.aclose.await_count == 2


async def test_interactive_reset_quit(runtime, monkeypatch, capsys):
    manager, saver, invoke = runtime
    monkeypatch.setattr("builtins.input", Mock(side_effect=[" ", "杭州三天", "上海", "/reset", "青岛", "/quit"]))
    await cli.run(None)
    first, second, last = [c.kwargs["thread_id"] for c in invoke.await_args_list]
    assert first == second and first != last
    saver.adelete_thread.assert_awaited_once_with(first)
    manager.aclose.assert_awaited_once()
    assert "已清空" in capsys.readouterr().out


async def test_close_on_failure(runtime):
    manager, _, invoke = runtime
    invoke.side_effect = RuntimeError("离线")
    with pytest.raises(RuntimeError):
        await cli.run("杭州")
    manager.aclose.assert_awaited_once()
