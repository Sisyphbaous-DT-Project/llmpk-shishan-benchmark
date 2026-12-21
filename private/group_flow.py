"""群聊流程用真实调度器，替身只提供配置与测试所需的那一个业务阶段。"""

from copy import deepcopy
from types import SimpleNamespace

from astrbot.builtin_stars.astrbot.group_chat_context import GroupChatContext
from astrbot.core.config.default import DEFAULT_CONFIG
from astrbot.core.conversation_mgr import ConversationManager
from astrbot.core.pipeline.context import PipelineContext
from astrbot.core.pipeline.scheduler import PipelineScheduler


def pipeline(db, provider=None):
    settings = deepcopy(DEFAULT_CONFIG)
    settings["provider_ltm_settings"]["group_message_max_cnt"] = 50
    manager = ConversationManager(db)
    ctx = SimpleNamespace(
        conversation_manager=manager,
        get_config=lambda umo=None: settings,
        get_provider_by_id=lambda k: provider if k == "brief" else None,
        astrbot_config_mgr=SimpleNamespace(_create_message_config=lambda _: (settings, frozenset())),
    )
    group = GroupChatContext(None, ctx)
    manager.on_current_conversation_deleted = group.clear_session
    manager.on_platform_conversations_deleted = group.clear_platform
    context = PipelineContext(settings, SimpleNamespace(context=ctx), "local")
    context.group_chat_context = group
    scheduler = PipelineScheduler(context)
    scheduler.stages = [SimpleNamespace(process=group.handle_message)]
    return ctx, group, scheduler
