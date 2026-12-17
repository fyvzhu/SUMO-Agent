from backend.domain.state import DialogueState
from backend.plan.turn_plan import ClarifyReason
from backend.domain.messages import BotMessage


class ClarifyResponder:
    """


    """

    async def respond(self, state: DialogueState, reason: ClarifyReason) -> list[BotMessage]:

        return [BotMessage(text=self.build_clarify_message(reason=reason, state=state))]


    def build_clarify_message(
            self,
            reason: ClarifyReason,
            state: DialogueState,
    ) -> str:
        if reason is ClarifyReason.MULTIPLE_TRACKS:
            return "你这次同时提到了任务和对话问题。你想先办理任务，还是先聊一聊？"

        if reason is ClarifyReason.MISSING_FOCUSED_OBJECT:
            return "请先发送你想咨询的对象，我再继续帮你看。"

        if reason is ClarifyReason.MISSING_TRACK:
            return "你想办理什么任务，还是想先聊一聊？"

        if reason is ClarifyReason.MISSING_TASK_COMMANDS:
            return '请说明要生成、查询还是修改路网，并提供相关需求。'

        if reason is ClarifyReason.OBJECT_REQUIRES_INTENT:
            focused_object = state.focused_object
            if focused_object is not None and focused_object.type in {'network', 'job'}:
                return f'已收到{focused_object.title or focused_object.type}（{focused_object.id}）。你希望了解什么？本轮不会自动分析或启动新任务。'
        if reason is ClarifyReason.LLM_CONFIGURATION:
            return '大模型配置缺失或无效，请检查根目录 .env 的模型配置后重试。'
        if reason is ClarifyReason.LLM_TIMEOUT:
            return '大模型服务响应超时，请稍后重试。本轮未能完成回复，没有提交生成任务。'
        if reason is ClarifyReason.LLM_CONNECTION:
            return '暂时无法连接大模型服务，请检查 API 地址、网络及代理后重试。本轮没有提交生成任务。'
        if reason is ClarifyReason.LLM_AUTHENTICATION:
            return '大模型 API 认证或权限校验失败，请检查密钥和模型访问权限。本轮没有提交生成任务。'
        if reason is ClarifyReason.LLM_SERVICE:
            return '大模型服务暂时不可用或拒绝了请求，请稍后重试。本轮没有提交生成任务。'
        if reason is ClarifyReason.PLAN_SCHEMA:
            return '大模型返回的规划格式连续校验失败，本轮未执行，已保留之前的参数。请换一种说法重新发送需求。'
        if reason is ClarifyReason.INVALID_PLAN:
            return '大模型已返回响应，但规划格式校验未通过。本轮未提交任务，请换一种说法重新发送需求。'
        if reason is ClarifyReason.INVALID_PARAMETERS:
            if state.active_task and state.active_task.flow_id in {'network_query','network_edit'}:
                return ('路网操作参数未通过校验，本轮未执行操作。'
                    + (state.active_task.interaction.get('text') or '请提供路网文件名或选择右侧路网，并给出实际 Edge/Lane ID。'))
            return '参数无效或不完整。请核对当前任务要求的参数，或补充相关信息；本轮未执行操作。'

        return "我还需要再确认一下你的意思，你可以换个更具体的说法告诉我。"
