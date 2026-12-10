"""Lazy model construction: importing the application never makes a model request."""
from functools import lru_cache

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from backend.config.config import settings


class ModelConfigurationError(RuntimeError):
    """Model configuration is absent or cannot construct a client."""


@lru_cache(maxsize=1)
def get_llm() -> BaseChatModel:
    if not settings.llm_model or not settings.llm_api_key:
        raise ModelConfigurationError('尚未配置 LLM_MODEL 和 LLM_API_KEY，请在根目录 .env 中填写。')
    options = {}
    # Qwen thinking is unnecessary for routing and can exceed the request deadline.
    if settings.llm_model.lower().startswith('qwen'):
        options['extra_body'] = {'enable_thinking': False}
    return init_chat_model(
        model=settings.llm_model, model_provider='openai',
        api_key=settings.llm_api_key, base_url=settings.llm_base_url,
        temperature=0, timeout=60, max_retries=1, **options,
    )
