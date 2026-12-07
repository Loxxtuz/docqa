from collections.abc import Iterable, Iterator, Sequence
from itertools import islice
from uuid import UUID

from sqlalchemy import ColumnElement, delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, undefer

from docqa.dao.models import Document, DocumentChunk, DocumentPage, DocumentText, KnowledgeBase
from docqa.documents.chunking import Chunk
from docqa.documents.parsers.pdf import ParsedPage
from docqa.documents.parsers.text import ParsedText


class DocumentDAO:
    """所有操作都限定在当前用户的知识库中。事务由调用方管理。"""

    def __init__(self, session: Session, owner: str):
        self.session = session
        self.owner = owner

    def create_base(self, name: str) -> KnowledgeBase:
        base = KnowledgeBase(owner_id=self.owner, name=name)
        self.session.add(base)
        self.session.flush()
        return base

    def list_bases(self, limit: int, offset: int) -> Sequence[KnowledgeBase]:
        query = (
            select(KnowledgeBase)
            .where(KnowledgeBase.owner_id == self.owner)
            .order_by(KnowledgeBase.created_at.desc(), KnowledgeBase.id)
            .limit(limit).offset(offset)
        )
        return self.session.scalars(query).all()

    def get_base(self, base_id: UUID) -> KnowledgeBase | None:
        return self.session.scalar(select(KnowledgeBase).where(
            KnowledgeBase.owner_id == self.owner, KnowledgeBase.id == base_id,
        ))

    def insert_document(self, base: KnowledgeBase, name: str, media_type: str, content: bytes,
                        digest: str, key: str | None) -> Document | None:
        statement = (
            insert(Document)
            .values(
                knowledge_base_id=base.id, filename=name, original_name=name, media_type=media_type,
                size_bytes=len(content), sha256=digest, content=content, upload_key=key,
            )
            .on_conflict_do_nothing(index_elements=[Document.knowledge_base_id, Document.upload_key])
            .returning(Document)
        )
        return self.session.scalar(statement)

    def find_upload(self, base: KnowledgeBase, key: str) -> Document | None:
        query = select(Document).where(Document.knowledge_base_id == base.id, Document.upload_key == key)
        return self.session.scalar(query.with_for_update(read=True))

    def list_documents(self, base: KnowledgeBase, limit: int, offset: int) -> Sequence[Document]:
        query = (
            select(Document)
            .where(Document.knowledge_base_id == base.id)
            .order_by(Document.uploaded_at.desc(), Document.id)
            .limit(limit).offset(offset)
        )
        return self.session.scalars(query).all()

    def _owned_document(self, document_id: UUID) -> ColumnElement[bool]:
        bases = select(KnowledgeBase.id).where(KnowledgeBase.owner_id == self.owner)
        return (Document.id == document_id) & Document.knowledge_base_id.in_(bases)

    def get_document(self, document_id: UUID, *, download: bool = False,
                     for_update: bool = False) -> Document | None:
        query = select(Document).where(self._owned_document(document_id))
        if download:
            query = query.options(undefer(Document.content))
        if for_update:
            query = query.with_for_update().execution_options(populate_existing=True)
        return self.session.scalar(query)

    def delete_document(self, document_id: UUID) -> bool:
        statement = delete(Document).where(self._owned_document(document_id)).returning(Document.id)
        return self.session.scalar(statement) is not None

    def save_text(self, document: Document, parsed: ParsedText) -> None:
        values = {"encoding": parsed.encoding, "text": parsed.text, "line_count": parsed.line_count}
        statement = insert(DocumentText).values(document_id=document.id, **values)
        self.session.execute(statement.on_conflict_do_update(
            index_elements=[DocumentText.document_id], set_={name: statement.excluded[name] for name in values},
        ))

    def text_encoding(self, document: Document) -> str | None:
        return self.session.scalar(select(DocumentText.encoding).where(DocumentText.document_id == document.id))

    def get_text(self, document: Document) -> DocumentText | None:
        return self.session.get(DocumentText, document.id)

    def replace_pages(self, document: Document, pages: list[ParsedPage]) -> None:
        self.session.execute(delete(DocumentPage).where(DocumentPage.document_id == document.id))
        self.session.execute(insert(DocumentPage), [
            {"document_id": document.id, "page_number": number, **page.model_dump(exclude_none=True)}
            for number, page in enumerate(pages, start=1)
        ])

    def list_pages(self, document: Document, limit: int, offset: int) -> Sequence[DocumentPage]:
        query = (
            select(DocumentPage).where(DocumentPage.document_id == document.id)
            .order_by(DocumentPage.page_number).limit(limit).offset(offset)
        )
        return self.session.scalars(query).all()

    def parsed_pages(self, document: Document) -> Iterator[tuple[int, ParsedPage]]:
        query = (select(DocumentPage).where(DocumentPage.document_id == document.id)
                 .order_by(DocumentPage.page_number))
        for page in self.session.scalars(query):
            yield page.page_number, ParsedPage.model_validate(page, from_attributes=True)

    def replace_chunks(self, document: Document, chunks: Iterable[Chunk]) -> None:
        self.session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document.id))
        rows = ({"document_id": document.id, "chunk_number": i, **chunk.model_dump(exclude_none=True)}
                for i, chunk in enumerate(chunks, 1))
        while batch := list(islice(rows, 500)):
            self.session.execute(insert(DocumentChunk), batch)

    def list_chunks(self, document: Document, limit: int, offset: int) -> Sequence[DocumentChunk]:
        query = (select(DocumentChunk).where(DocumentChunk.document_id == document.id)
                 .order_by(DocumentChunk.chunk_number).limit(limit).offset(offset))
        return self.session.scalars(query).all()
