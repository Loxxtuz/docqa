"""从本轮检索结果选出能独立核对的原句，为回答逐条编号。"""

from pydantic import BaseModel, ConfigDict, Field

from docqa.chat.evidence import collect_evidence

INSUFFICIENT = "资料中未包含相关内容"


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    evidence_ids: list[int] = Field(max_length=6)


class Verification(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    supported: bool


def answer_question(question, hits, model):
    items = collect_evidence(hits, question)
    insufficient = {"status": "insufficient_evidence", "answer": INSUFFICIENT, "citations": []}
    if not items:
        return insufficient
    evidence = [item.prompt_item(i) for i, item in enumerate(items, 1)]
    for attempt in range(2):
        selected = model.select(question, evidence, retry=bool(attempt))
        if selected == []:
            return insufficient
        if not selected or any(i < 1 or i > len(items) for i in selected) or len(set(selected)) != len(selected):
            continue
        if model.supports(question, evidence, selected):
            citations = []
            statements = []
            for n, item_id in enumerate(selected, 1):
                item = items[item_id - 1]
                citations.append({**item.chunk, "number": n, "quote": item.quote, "quote_sources": item.locations()})
                statements.append(f"{item.statement()} [{n}]")
            return {"status": "answered", "answer": "\n".join(statements), "citations": citations}
    return insufficient
