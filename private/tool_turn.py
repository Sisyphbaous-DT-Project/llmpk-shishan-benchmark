"""离线执行实际 AgentTurn，分别读取模型请求、平台输出和持久消息。"""

from types import SimpleNamespace

from astrbot.core.agent.events import TurnFinished
from astrbot.core.agent.runtime import AgentInput, AgentPermissions, AgentTurn
from astrbot.core.agent_output import present_turn
from astrbot.core.astr_agent_runtime.execution import execute_native_loop
from astrbot.core.provider.entities import LLMResponse, ProviderRequest
from chat import begin, save, start


def answer(text):
    return LLMResponse(role="assistant", completion_text=text)


def tool(name, params, key, text=""):
    return LLMResponse(
        role="assistant", completion_text=text, tools_call_name=[name],
        tools_call_args=[params], tools_call_ids=[key],
    )


async def play(rt, db, event, provider, executor, tools, mode="full", *, timeout=None):
    store = db.conversation_store
    conv, writer = await begin(store, event)
    req = ProviderRequest(prompt=event.message_str, func_tool=tools, contexts=[], conversation=conv)
    sent = []

    async def deliver(chain):
        sent.append(chain.get_plain_text())

    event.send = deliver
    runner = await start(rt, event, req, provider, writer=writer, mode=mode, executor=executor)
    if timeout is not None:
        runner.run_context.tool_call_timeout = timeout
    session = SimpleNamespace(runtime_name="astrbot", id=conv.cid, umo=event.unified_msg_origin)
    turn = AgentTurn(session, AgentInput(event=event, permissions=AgentPermissions.from_event(event)))
    result = await execute_native_loop(runner, turn, 10)
    await save(req, runner, writer)
    await writer.finish_turn("completed")
    turn.emit(TurnFinished(result=result))
    async for chain in present_turn(
        turn, streaming=False, show_tool_use=True, show_tool_call_result=False,
        show_reasoning=False, buffer_intermediate_messages=False, context=None,
    ):
        if chain is not None:
            sent.append(chain.get_plain_text())
    rt.end_request_activity(event)
    return sent, (await store.read(conv.cid)).messages
