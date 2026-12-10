from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser
from backend.domain.messages import UserMessage, BotMessage
from backend.domain.state import Turn
from backend.prompts.history_builder import HistoryBuilder
from backend.prompts.loader import load_prompt
from backend.infrastructure.llm import get_llm


class ChitChatResponder:
    def __init__(self, llm=None):
        self.llm = llm

    async def respond(self,
                      user_message: UserMessage,
                      recent_turns: list[Turn]):
        user_message = HistoryBuilder._render_user_message(user_message)
        history = HistoryBuilder.build(recent_turns)

        prompt_text = load_prompt("chitchat_respond")
        prompt = ChatPromptTemplate.from_messages([
            ('system', prompt_text), ('human', '{{ user_message }}'),
        ], template_format='jinja2')
        chain = prompt | (self.llm if self.llm is not None else get_llm()) | StrOutputParser()
        response = await chain.ainvoke({
            "user_message": user_message,
            "history": history,
        })
        return [BotMessage(text=response)]
