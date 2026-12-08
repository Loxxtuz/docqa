"""组织可供单轮问答选择的原文摘录及其定位。"""

from dataclasses import dataclass
import itertools
import json
import re

from docqa.infrastructure.settings import get_settings

MAX_EXCERPTS = 48


@dataclass
class Excerpt:
    chunk: dict
    quote: str
    start: int

    def locations(self):
        text = self.chunk["text"]
        sources = self.chunk["sources"]
        end = self.start + len(self.quote)
        if len(sources) == 1 and "start_line" in sources[0]:
            source = sources[0]
            if source["end_offset"] - source["start_offset"] == len(text):
                return [{"start_line": source["start_line"] + text.count("\n", 0, self.start),
                         "end_line": source["start_line"] + text.count("\n", 0, end - 1),
                         "start_offset": source["start_offset"] + self.start,
                         "end_offset": source["start_offset"] + end}]
        if sources and all("block_index" in s for s in sources):
            if (self.chunk["kind"] == "table"
                    or any(s.get("char_start") is None or s.get("char_end") is None for s in sources)):
                return sources
            # DOCX 文本片段可合并多段，段间以单个换行符分隔，按各段记录的字符区间精确截取。
            span_lengths = [s["char_end"] - s["char_start"] for s in sources]
            if sum(span_lengths) + len(sources) - 1 != len(text):
                return sources
            locations = []
            pos = 0
            for span_len, source in zip(span_lengths, sources):
                left, right = max(self.start, pos), min(end, pos + span_len)
                if left < right:
                    locations.append({**source, "char_start": source["char_start"] + left - pos,
                                      "char_end": source["char_start"] + right - pos})
                pos += span_len + 1
            return locations or sources
        # PDF 文本片段按原行保存块内位置，表格及只有页码的旧数据使用原有定位。
        lines = text.split("\n")
        if len(lines) != len(sources) or any(s.get("char_start") is None or s.get("char_end") is None
                                             for s in sources):
            return sources
        locations = []
        pos = 0
        for line, source in zip(lines, sources):
            if source["char_end"] - source["char_start"] != len(line):
                return sources
            left, right = max(self.start, pos), min(end, pos + len(line))
            if left < right:
                locations.append({**source, "char_start": source["char_start"] + left - pos,
                                  "char_end": source["char_start"] + right - pos})
            pos += len(line) + 1
        return locations

    def context(self):
        return [h["text"] for h in self.chunk["context"]]

    def statement(self):
        if self.chunk["kind"] == "table":
            for heading in reversed(self.chunk["context"]):
                if heading["kind"] == "caption" and heading["text"] not in self.quote:
                    return heading["text"] + "\n" + self.quote
        return self.quote

    def prompt_item(self, number):
        return {"id": number, "file": self.chunk["filename"], "chunk": self.chunk["chunk_number"],
                "context": self.context(), "text": self.quote}


def _excerpts(chunk):
    if chunk["kind"] == "table":
        yield Excerpt(chunk, chunk["text"], 0)
        return
    # 保留完整句子的否定词和条件。限制同一片段内重复句子占用的名额。
    seen = set()
    for match in re.finditer(r"[^。！？!?\n]+[。！？!?]*", chunk["text"]):
        quote = match[0].strip()
        if quote and quote not in seen:
            seen.add(quote)
            yield Excerpt(chunk, quote, match.start() + len(match[0]) - len(match[0].lstrip()))


def collect_evidence(hits, question: str) -> list[Excerpt]:
    chunks = {}
    for hit in hits:
        chunks[hit["chunk_id"]] = hit
    for hit in hits:
        for neighbor in hit.get("neighbors", []):
            chunks.setdefault(neighbor["chunk_id"], neighbor)
    evidence = []
    # 用序列化后的字节数保守估算输入，并为系统指令、聊天模板和输出预留空间。
    remaining = get_settings().chat.context_tokens - 800 - len(json.dumps(question, ensure_ascii=False).encode())
    # 分轮从各片段取原句，给后续命中和同条例外保留空间。
    for group in itertools.zip_longest(*(_excerpts(chunk) for chunk in chunks.values())):
        for item in group:
            if item is None:
                continue
            cost = len(json.dumps(item.prompt_item(len(evidence) + 1), ensure_ascii=False).encode()) + 2
            if cost <= remaining:
                evidence.append(item)
                remaining -= cost
                if len(evidence) == MAX_EXCERPTS:
                    return evidence
    return evidence
