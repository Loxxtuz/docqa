"""面向 DOCX 结构化解析结果的分片器，保留标题路径、表头上下文和原文定位。"""

from dataclasses import dataclass, field
import re
from typing import Literal

from pydantic import BaseModel, Field

from docqa.documents.docx.models import (
    DocxImage,
    DocxNote,
    DocxParagraphBlock,
    DocxTableBlock,
    ParsedDocx,
)
from docqa.documents.models import DocxChunkSource

DOCX_CHUNK_VERSION = 2
DEFAULT_MAX_CHARS = 512
DEFAULT_MAX_CONTEXT_CHARS = 128

_NUMBER = r"[〇零一二三四五六七八九十百千万两兩0-9]+"
CLAUSE_START = re.compile(rf"^(?:第\s*{_NUMBER}\s*[条條步]|(?:实验|實驗|步骤|步驟)\s*{_NUMBER}(?=[\s　：:、.]|$))")
SENTENCE_END = re.compile(r"[。！？!?；;]+|\.(?=\s|$)")
BLANK_LINE = re.compile(r"\n[^\S\n]*\n")


class DocxChunkerConfig(BaseModel):
    max_chars: int = Field(default=DEFAULT_MAX_CHARS, ge=64, le=4096)
    max_context_chars: int = Field(default=DEFAULT_MAX_CONTEXT_CHARS, ge=16, le=512)
    include_footnotes: bool = True
    include_endnotes: bool = True
    include_image_ocr: bool = True
    table_rows_per_chunk: int = Field(default=1, ge=1, le=50)


class DocxChunkContext(BaseModel):
    kind: Literal["heading", "caption"]
    text: str
    source: DocxChunkSource


class DocxChunk(BaseModel):
    kind: Literal["text", "table"]
    text: str
    sources: list[DocxChunkSource]
    context: list[DocxChunkContext] = Field(default_factory=list)

    def to_storage_dict(self) -> dict:
        """导出与数据库 document_chunks 表兼容的写入结构。"""
        return self.model_dump(exclude_none=True)


def _truncate_label(value: str, limit: int) -> str:
    cleaned = re.sub(r"[ \r\n]+", " ", value).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit].rstrip()


def _find_split_boundary(text: str, start: int, end: int) -> int:
    middle = (start + end) // 2
    last_blank = None
    for match in BLANK_LINE.finditer(text, middle, end):
        last_blank = match.end()
    if last_blank is not None:
        return last_blank

    newline = text.rfind("\n", middle, end)
    if newline >= 0:
        return newline + 1

    last_stop = None
    for match in SENTENCE_END.finditer(text, middle, end + 1):
        if match.end() <= end:
            last_stop = match.end()
    if last_stop is not None:
        return last_stop

    for separators in ("，、,", " \t"):
        pos = max(text.rfind(ch, middle, end) for ch in separators)
        if pos >= 0:
            return pos + 1
    return end


def _split_long_text(text: str, max_chars: int) -> list[tuple[int, int, str]]:
    """按句子和标点边界切分超长文本，返回相对原串的 [start, end) 区间。"""
    segments: list[tuple[int, int, str]] = []
    pos = 0
    total = len(text)
    while pos < total:
        while pos < total and text[pos] in "\n\r":
            pos += 1
        if pos >= total:
            break
        end = min(pos + max_chars, total)
        if end < total:
            end = _find_split_boundary(text, pos, end)
            if end <= pos:
                end = min(pos + max_chars, total)
        raw = text[pos:end]
        lead = len(raw) - len(raw.lstrip(" \t\n\r"))
        body = raw.strip()
        if body:
            char_start = pos + lead
            segments.append((char_start, char_start + len(body), body))
        pos = end
    return segments


@dataclass
class _PendingBuffer:
    parts: list[str] = field(default_factory=list)
    sources: list[DocxChunkSource] = field(default_factory=list)
    context: list[DocxChunkContext] = field(default_factory=list)
    source_kind: Literal["body", "sdt", "textbox"] | None = None
    section_index: int | None = None
    length: int = 0

    def empty(self) -> bool:
        return not self.parts

    def can_fit(self, text: str, max_chars: int) -> bool:
        extra = len(text) + (1 if self.parts else 0)
        return self.length + extra <= max_chars

    def append(self, text: str, source: DocxChunkSource) -> None:
        if self.parts:
            self.length += 1
        self.parts.append(text)
        self.sources.append(source)
        self.length += len(text)

    def flush(self) -> DocxChunk | None:
        if not self.parts:
            return None
        chunk = DocxChunk(
            kind="text",
            text="\n".join(self.parts),
            sources=list(self.sources),
            context=list(self.context),
        )
        self.parts.clear()
        self.sources.clear()
        self.context.clear()
        self.source_kind = None
        self.section_index = None
        self.length = 0
        return chunk


class DocxChunker:
    """将 ParsedDocx 切分为带层级上下文和精确位置的结构化片段。"""

    def __init__(self, config: DocxChunkerConfig | None = None):
        self.config = config or DocxChunkerConfig()

    def split(self, parsed: ParsedDocx) -> list[DocxChunk]:
        chunks: list[DocxChunk] = []
        heading_stack: list[tuple[int, DocxChunkContext]] = []
        buffer = _PendingBuffer()
        note_contexts: dict[tuple[str, str], tuple[int, int, list[DocxChunkContext]]] = {}

        def flush_buffer() -> None:
            emitted = buffer.flush()
            if emitted is not None:
                chunks.append(emitted)

        def active_headings(exclude_level: int | None = None) -> list[DocxChunkContext]:
            if exclude_level is None:
                return [ctx for _, ctx in heading_stack]
            return [ctx for lvl, ctx in heading_stack if lvl < exclude_level]

        for block in parsed.blocks:
            if block.kind == "paragraph":
                self._process_paragraph(
                    block,
                    chunks=chunks,
                    heading_stack=heading_stack,
                    buffer=buffer,
                    note_contexts=note_contexts,
                    flush_buffer=flush_buffer,
                    active_headings=active_headings,
                )
            else:
                flush_buffer()
                self._process_table(block, chunks=chunks, headings=active_headings())

        flush_buffer()

        if self.config.include_footnotes:
            self._append_notes(parsed.footnotes, chunks=chunks, note_contexts=note_contexts)
        if self.config.include_endnotes:
            self._append_notes(parsed.endnotes, chunks=chunks, note_contexts=note_contexts)

        return chunks

    def _process_paragraph(
        self,
        block: DocxParagraphBlock,
        *,
        chunks: list[DocxChunk],
        heading_stack: list[tuple[int, DocxChunkContext]],
        buffer: _PendingBuffer,
        note_contexts: dict[tuple[str, str], tuple[int, int, list[DocxChunkContext]]],
        flush_buffer,
        active_headings,
    ) -> None:
        text = block.display_text.strip()
        if not text:
            if self.config.include_image_ocr and block.images:
                flush_buffer()
                self._append_image_ocr_chunks(
                    block.images,
                    chunks=chunks,
                    headings=active_headings(),
                    block_index=block.block_index,
                    section_index=block.section_index,
                    paragraph_index=block.paragraph_index,
                )
            return

        para_source = DocxChunkSource(
            block_index=block.block_index,
            section_index=block.section_index,
            paragraph_index=block.paragraph_index,
            char_start=0,
            char_end=len(text),
            source=block.source,
        )

        # 记录正文引用的脚注/尾注上下文，供后续脚注片段继承所属章节。
        if block.note_refs:
            ref_headings = active_headings(block.heading_level)
            for ref in block.note_refs:
                note_contexts.setdefault((ref.kind, ref.note_id), (block.block_index, block.section_index, ref_headings))

        if block.heading_level is not None:
            level = block.heading_level
            ancestor_contexts = active_headings(level)
            heading_ctx = DocxChunkContext(
                kind="heading",
                text=_truncate_label(text, self.config.max_context_chars),
                source=para_source,
            )

            # 连续的上下级短标题允许同片开启，为正文保留至少一半长度预算。
            can_attach_child = (
                not buffer.empty()
                and buffer.source_kind == block.source
                and buffer.section_index == block.section_index
                and bool(heading_stack)
                and heading_stack[-1][0] < level
                and buffer.length + 1 + len(text) <= self.config.max_chars // 2
                and all(src.paragraph_index is not None for src in buffer.sources)
            )
            if not can_attach_child:
                flush_buffer()
                buffer.context = ancestor_contexts
                buffer.source_kind = block.source
                buffer.section_index = block.section_index

            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, heading_ctx))

            if len(text) <= self.config.max_chars and buffer.can_fit(text, self.config.max_chars):
                buffer.append(text, para_source)
            else:
                flush_buffer()
                for c_start, c_end, seg in _split_long_text(text, self.config.max_chars):
                    chunks.append(
                        DocxChunk(
                            kind="text",
                            text=seg,
                            sources=[para_source.model_copy(update={"char_start": c_start, "char_end": c_end})],
                            context=ancestor_contexts,
                        )
                    )
            if self.config.include_image_ocr and block.images:
                flush_buffer()
                self._append_image_ocr_chunks(
                    block.images,
                    chunks=chunks,
                    headings=active_headings(),
                    block_index=block.block_index,
                    section_index=block.section_index,
                    paragraph_index=block.paragraph_index,
                )
            return

        current_headings = active_headings()
        is_clause_boundary = bool(CLAUSE_START.match(text))

        if (
            is_clause_boundary
            or buffer.source_kind != block.source
            or buffer.section_index != block.section_index
            or not buffer.can_fit(text, self.config.max_chars)
        ):
            flush_buffer()

        if len(text) > self.config.max_chars:
            flush_buffer()
            for c_start, c_end, seg in _split_long_text(text, self.config.max_chars):
                chunks.append(
                    DocxChunk(
                        kind="text",
                        text=seg,
                        sources=[para_source.model_copy(update={"char_start": c_start, "char_end": c_end})],
                        context=current_headings,
                    )
                )
            if self.config.include_image_ocr and block.images:
                self._append_image_ocr_chunks(
                    block.images,
                    chunks=chunks,
                    headings=current_headings,
                    block_index=block.block_index,
                    section_index=block.section_index,
                    paragraph_index=block.paragraph_index,
                )
            return

        if buffer.empty():
            buffer.context = current_headings
            buffer.source_kind = block.source
            buffer.section_index = block.section_index
        buffer.append(text, para_source)

        if self.config.include_image_ocr and block.images:
            flush_buffer()
            self._append_image_ocr_chunks(
                block.images,
                chunks=chunks,
                headings=current_headings,
                block_index=block.block_index,
                section_index=block.section_index,
                paragraph_index=block.paragraph_index,
            )

    def _process_table(
        self,
        block: DocxTableBlock,
        *,
        chunks: list[DocxChunk],
        headings: list[DocxChunkContext],
    ) -> None:
        matrix = block.filled_rows or block.rows
        if not matrix:
            return

        table_context = list(headings)
        if block.caption:
            table_context.append(
                DocxChunkContext(
                    kind="caption",
                    text=_truncate_label(block.caption, self.config.max_context_chars),
                    source=DocxChunkSource(
                        block_index=block.caption_block_index or block.block_index,
                        section_index=block.section_index,
                        source=block.source,
                    ),
                )
            )

        header_count = min(block.header_row_count, len(matrix))
        for row_num in range(1, header_count + 1):
            header_line = _format_table_row(matrix[row_num - 1])
            if header_line:
                table_context.append(
                    DocxChunkContext(
                        kind="caption",
                        text=_truncate_label(header_line, self.config.max_context_chars),
                        source=DocxChunkSource(
                            block_index=block.block_index,
                            section_index=block.section_index,
                            table_index=block.table_index,
                            row_number=row_num,
                            source=block.source,
                        ),
                    )
                )

        data_start = header_count + 1
        data_rows: list[tuple[int, str]] = []
        for row_num in range(data_start, len(matrix) + 1):
            rendered = _format_table_row(matrix[row_num - 1])
            if rendered:
                data_rows.append((row_num, rendered))

        if not data_rows:
            # 仅有表头/单行信息框表格时保留原始内容，不丢弃信息。
            fallback_lines = [
                (row_num, line)
                for row_num, row in enumerate(matrix, 1)
                if (line := _format_table_row(row))
            ]
            if fallback_lines:
                row_nums = [
                    DocxChunkSource(
                        block_index=block.block_index,
                        section_index=block.section_index,
                        table_index=block.table_index,
                        row_number=rn,
                        source=block.source,
                    )
                    for rn, _ in fallback_lines
                ]
                body = "\n".join(line for _, line in fallback_lines)
                chunks.append(DocxChunk(kind="table", text=body[: self.config.max_chars], sources=row_nums, context=list(headings)))
            if self.config.include_image_ocr and block.images:
                self._append_image_ocr_chunks(
                    block.images,
                    chunks=chunks,
                    headings=table_context,
                    block_index=block.block_index,
                    section_index=block.section_index,
                    table_index=block.table_index,
                )
            return

        group_size = self.config.table_rows_per_chunk
        pending_lines: list[str] = []
        pending_sources: list[DocxChunkSource] = []
        pending_len = 0

        def flush_rows() -> None:
            nonlocal pending_len
            if not pending_lines:
                return
            chunks.append(
                DocxChunk(
                    kind="table",
                    text="\n".join(pending_lines),
                    sources=list(pending_sources),
                    context=list(table_context),
                )
            )
            pending_lines.clear()
            pending_sources.clear()
            pending_len = 0

        for row_num, row_text in data_rows:
            row_source = DocxChunkSource(
                block_index=block.block_index,
                section_index=block.section_index,
                table_index=block.table_index,
                row_number=row_num,
                source=block.source,
            )
            if len(row_text) > self.config.max_chars:
                flush_rows()
                for c_start, c_end, seg in _split_long_text(row_text, self.config.max_chars):
                    chunks.append(
                        DocxChunk(
                            kind="table",
                            text=seg,
                            sources=[row_source.model_copy(update={"char_start": c_start, "char_end": c_end})],
                            context=list(table_context),
                        )
                    )
                continue

            extra = len(row_text) + (1 if pending_lines else 0)
            if pending_lines and (len(pending_lines) >= group_size or pending_len + extra > self.config.max_chars):
                flush_rows()
            pending_lines.append(row_text)
            pending_sources.append(row_source)
            pending_len += extra

        flush_rows()
        if self.config.include_image_ocr and block.images:
            self._append_image_ocr_chunks(
                block.images,
                chunks=chunks,
                headings=table_context,
                block_index=block.block_index,
                section_index=block.section_index,
                table_index=block.table_index,
            )

    def _append_image_ocr_chunks(
        self,
        images: list[DocxImage],
        *,
        chunks: list[DocxChunk],
        headings: list[DocxChunkContext],
        block_index: int,
        section_index: int,
        paragraph_index: int | None = None,
        table_index: int | None = None,
    ) -> None:
        for image in images:
            ocr_text = (image.ocr_text or "").strip()
            if not ocr_text:
                continue
            base_source = DocxChunkSource(
                block_index=block_index,
                section_index=section_index,
                paragraph_index=paragraph_index,
                table_index=table_index,
                source="image_ocr",
            )
            ctx = list(headings)
            if image.alt_text and image.alt_text.strip() and image.alt_text.strip() not in ocr_text:
                ctx.append(
                    DocxChunkContext(
                        kind="caption",
                        text=_truncate_label(image.alt_text, self.config.max_context_chars),
                        source=base_source,
                    )
                )
            for c_start, c_end, seg in _split_long_text(ocr_text, self.config.max_chars):
                chunks.append(
                    DocxChunk(
                        kind="text",
                        text=seg,
                        sources=[base_source.model_copy(update={"char_start": c_start, "char_end": c_end})],
                        context=ctx,
                    )
                )

    def _append_notes(
        self,
        notes: list[DocxNote],
        *,
        chunks: list[DocxChunk],
        note_contexts: dict[tuple[str, str], tuple[int, int, list[DocxChunkContext]]],
    ) -> None:
        for note in notes:
            prefix = f"[脚注{note.label}]" if note.kind == "footnote" else f"[尾注{note.label}]"
            full_text = f"{prefix} {note.text.strip()}".strip()
            ref_block, ref_section, ctx = note_contexts.get((note.kind, note.note_id), (0, 1, []))
            base_source = DocxChunkSource(
                block_index=ref_block,
                section_index=ref_section,
                source=note.kind,
                note_id=note.note_id,
            )
            for c_start, c_end, seg in _split_long_text(full_text, self.config.max_chars):
                chunks.append(
                    DocxChunk(
                        kind="text",
                        text=seg,
                        sources=[base_source.model_copy(update={"char_start": c_start, "char_end": c_end})],
                        context=list(ctx),
                    )
                )


def _format_table_row(row: list[str]) -> str:
    cleaned = [cell.replace("\n", " ").strip() for cell in row]
    if not any(cleaned):
        return ""
    return "\t".join(cleaned)


def split_docx(parsed: ParsedDocx, config: DocxChunkerConfig | None = None) -> list[DocxChunk]:
    """将已解析的 DOCX 文档切分为可索引、可引用的片段列表。"""
    return DocxChunker(config).split(parsed)
