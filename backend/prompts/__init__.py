"""Prompt and response templates for the facts-only FAQ assistant."""

from __future__ import annotations

from pathlib import Path

PROMPTS_DIR = Path(__file__).resolve().parent


def load_prompt(name: str) -> str:
    """Load a prompt template by filename stem or full filename.

    Examples:
        load_prompt("factual_system")
        load_prompt("refusal.txt")
    """
    path = PROMPTS_DIR / name
    if path.suffix == "":
        path = path.with_suffix(".txt")
    if not path.is_file():
        raise FileNotFoundError(f"Prompt template not found: {path}")
    return path.read_text(encoding="utf-8").strip()


def render_template(name: str, **kwargs: str) -> str:
    """Load a template and replace ``{{key}}`` placeholders."""
    text = load_prompt(name)
    for key, value in kwargs.items():
        text = text.replace(f"{{{{{key}}}}}", value)
    return text
