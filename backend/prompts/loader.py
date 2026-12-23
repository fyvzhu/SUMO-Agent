"""Compile only trusted, bundled instructions. Conversation data is never a template."""
from functools import lru_cache
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined


_templates = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "jinja2"),
    undefined=StrictUndefined,
    autoescape=False,
)


@lru_cache(maxsize=1)
def system_prompt() -> str:
    return _templates.get_template("system.jinja2").render()


def context_prompt(facts: str, *, has_task: bool, read: bool, final: bool) -> str:
    return _templates.get_template("context.jinja2").render(facts=facts, has_task=has_task, read=read, final=final)


@lru_cache(maxsize=2)
def review_prompt(*, intent: bool = False) -> str:
    prompt = _templates.get_template("verification/review.jinja2").render()
    if intent:
        prompt += "\n" + _templates.get_template("verification/intent.jinja2").render()
    return prompt


@lru_cache(maxsize=1)
def replanning_prompt() -> str:
    return _templates.get_template("verification/replanning.jinja2").render()
