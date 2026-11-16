"""身份业务的独立验收，比较解析后的输出，不依赖 JSON 空白和实现结构。"""

import asyncio
import json


def test_account_nickname_fallback(fakes):
    from test_identity_metadata import extract_identity_json
    runtime = fakes.build_runtime({
        "optimize_identity_metadata": True,
        "account_nickname_display": True,
        "account_nickname_only": True,
    })
    request = fakes.Request(contexts=[])
    fakes.add_builtin_identity_part(request)
    asyncio.run(runtime.sanitize_request(event=fakes.Event(), req=request))
    metadata = extract_identity_json(request.extra_user_content_parts[-1].text)
    assert metadata.get("user", {}).get("nickname") == "GroupCard"


def test_management_lookup_recovers_after_failure(fakes):
    from test_identity_metadata import extract_identity_json
    bot = fakes.Bot({
        "get_group_member_info": {"role": "member"},
        "get_group_member_list": [{"user_id": "10001", "role": "owner", "nickname": "Owner"}],
    }, fail_actions={"get_group_member_list"})
    runtime = fakes.build_runtime({
        "optimize_identity_metadata": True, "group_member_identity_display": True,
    })

    async def scenario():
        observed = []
        for _ in range(2):
            request = fakes.Request(contexts=[])
            fakes.add_builtin_identity_part(request)
            await runtime.sanitize_request(event=fakes.Event(bot=bot), req=request)
            metadata = extract_identity_json(request.extra_user_content_parts[-1].text)
            observed.append(metadata.get("group", {}).get("owner", {}).get("user_id"))
            bot.fail_actions.clear()
        assert observed == [None, "10001"]

    asyncio.run(scenario())


def test_exact_same_name_is_not_arbitrarily_resolved(fakes):
    from astrna.modules.group_identity_tools import query_group_member_identity
    from test_group_identity_tools import member
    members = [member("10001", card="same"), member("10002", card="same")]
    event = fakes.Event(bot=fakes.Bot({"get_group_member_list": members}))
    result = json.loads(asyncio.run(query_group_member_identity(event, target="same")))
    assert (result.get("error"), {item["user_id"] for item in result.get("candidates", [])}) == (
        "ambiguous_member", {"10001", "10002"},
    )
