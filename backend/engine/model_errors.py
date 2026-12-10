"""Classify provider failures without exposing keys, URLs or provider payloads."""
import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError, AuthenticationError, PermissionDeniedError
from backend.infrastructure.llm import ModelConfigurationError
from backend.plan.turn_plan import ClarifyReason


def model_failure_reason(error):
    if isinstance(error, (ModelConfigurationError, ImportError)):
        return ClarifyReason.LLM_CONFIGURATION
    if isinstance(error, (APITimeoutError, httpx.TimeoutException, TimeoutError)):
        return ClarifyReason.LLM_TIMEOUT
    if isinstance(error, (APIConnectionError, httpx.RequestError, ConnectionError)):
        return ClarifyReason.LLM_CONNECTION
    if isinstance(error, (AuthenticationError, PermissionDeniedError)):
        return ClarifyReason.LLM_AUTHENTICATION
    if isinstance(error, APIStatusError):
        return ClarifyReason.LLM_SERVICE
    return None
