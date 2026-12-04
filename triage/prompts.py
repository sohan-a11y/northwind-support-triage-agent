"""Prompt templates as LangChain `ChatPromptTemplate`s.

The system prompts are fixed `SystemMessage`s (not templated), so braces in the KB or
taxonomy are never interpreted and the triage prefix stays byte-identical across tickets
(provider prefix-cache hits). Only the human turn is templated. To move prompts into a
registry (LangSmith hub, a DB, a feature-flagged variant) replace `load_prompts()`.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.prompts import ChatPromptTemplate

from .config import Settings

_ROLE = {"system": "system", "human": "user", "ai": "assistant"}


def to_dicts(msgs: list[BaseMessage]) -> list[dict]:
    return [{"role": _ROLE[m.type], "content": m.content} for m in msgs]


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()[:12]


@dataclass
class Prompts:
    triage: ChatPromptTemplate
    draft: ChatPromptTemplate
    judge: ChatPromptTemplate
    versions: dict[str, str]


def _tmpl(system: str) -> ChatPromptTemplate:
    return ChatPromptTemplate.from_messages([SystemMessage(content=system), ("human", "{user}")])


def load_prompts(s: Settings, kb_full_text: str) -> Prompts:
    p = s.prompts_dir
    taxonomy = (s.data_dir / "taxonomy.md").read_text(encoding="utf-8")
    kb_block = kb_full_text if s.triage_kb_mode == "full" else "(Relevant KB sections are provided with each ticket.)"
    triage = (p / "triage_system.md").read_text(encoding="utf-8").replace("{{TAXONOMY}}", taxonomy).replace("{{KB}}", kb_block)
    draft = (p / "draft_system.md").read_text(encoding="utf-8")
    judge = (p / "judge_system.md").read_text(encoding="utf-8")
    return Prompts(_tmpl(triage), _tmpl(draft), _tmpl(judge),
                   {"triage_prompt": _sha(triage), "draft_prompt": _sha(draft), "judge_prompt": _sha(judge)})
