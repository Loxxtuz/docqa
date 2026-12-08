from collections.abc import Iterable, Iterator, Sequence
from itertools import islice
from uuid import UUID

from sqlalchemy import ColumnElement, delete, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, undefer

from docqa.dao.models import Document, DocumentChunk, DocumentDocx, DocumentPage, DocumentText, KnowledgeBase
from docqa.documents.docx import DocxChunk, ParsedDocx
from docqa.documents.formats import TEXT_MEDIA_TYPES, WORD_MEDIA_TYPES
from docqa.documents.models import Chunk
from docqa.documents.pdf import ParsedPage
from docqa.documents.text import ParsedText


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
        return self.session.scalar(query)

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

    def advance_revision(self, document: Document, *, copy_source: bool = False) -> None:
        previous = document.revision
        document.revision += 1
        if copy_source:
            if document.media_type in TEXT_MEDIA_TYPES:
                model = DocumentText
            elif document.media_type in WORD_MEDIA_TYPES:
                model = DocumentDocx
            else:
                model = DocumentPage
            columns = [col for col in model.__table__.columns if col.name != "revision"]
            source = select(*columns, literal(document.revision)).where(
                model.document_id == document.id, model.revision == previous,
            )
            self.session.execute(insert(model).from_select([*columns, model.revision], source))

    def insert_text(self, document: Document, parsed: ParsedText) -> None:
        self.session.add(DocumentText(document_id=document.id, revision=document.revision, encoding=parsed.encoding,
                                      text=parsed.text, line_count=parsed.line_count))

    def text_encoding(self, document: Document) -> str | None:
        return self.session.scalar(select(DocumentText.encoding).where(
            DocumentText.document_id == document.id, DocumentText.revision == document.revision,
        ))

    def get_text(self, document: Document, revision: int | None = None) -> DocumentText | None:
        return self.session.get(DocumentText, (document.id, revision if revision is not None else document.revision))

    def insert_docx(self, document: Document, parsed: ParsedDocx) -> None:
        self.session.add(DocumentDocx(
            document_id=document.id,
            revision=document.revision,
            block_count=len(parsed.blocks),
            payload=parsed.model_dump(exclude_none=True),
        ))

    def get_docx(self, document: Document, revision: int | None = None) -> DocumentDocx | None:
        return self.session.get(DocumentDocx, (document.id, revision if revision is not None else document.revision))

    def insert_pages(self, document: Document, pages: list[ParsedPage]) -> None:
        self.session.execute(insert(DocumentPage), [
            {"document_id": document.id, "revision": document.revision, "page_number": number,
             **page.model_dump(exclude_none=True)}
            for number, page in enumerate(pages, start=1)
        ])

    def list_pages(self, document: Document, limit: int, offset: int,
                   revision: int | None = None) -> Sequence[DocumentPage]:
        version = document.revision if revision is None else revision
        query = (
            select(DocumentPage).where(DocumentPage.document_id == document.id, DocumentPage.revision == version)
            .order_by(DocumentPage.page_number).limit(limit).offset(offset)
        )
        return self.session.scalars(query).all()

    def parsed_pages(self, document: Document) -> Iterator[tuple[int, ParsedPage]]:
        query = (select(DocumentPage).where(DocumentPage.document_id == document.id,
                                            DocumentPage.revision == document.revision)
                 .order_by(DocumentPage.page_number))
        for page in self.session.scalars(query):
            yield page.page_number, ParsedPage.model_validate(page, from_attributes=True)

    def insert_chunks(self, document: Document, chunks: Iterable[Chunk | DocxChunk]) -> None:
        rows = ({"document_id": document.id, "revision": document.revision, "chunk_number": i,
                 **chunk.model_dump(exclude_none=True)}
                for i, chunk in enumerate(chunks, 1))
        while batch := list(islice(rows, 500)):
            self.session.execute(insert(DocumentChunk), batch)

    def list_chunks(self, document: Document, limit: int, offset: int) -> Sequence[DocumentChunk]:
        query = (select(DocumentChunk).where(DocumentChunk.document_id == document.id,
                                             DocumentChunk.revision == document.revision)
                 .order_by(DocumentChunk.chunk_number).limit(limit).offset(offset))
        return self.session.scalars(query).all()

    def citation(self, document: Document, chunk_id: UUID) -> DocumentChunk | None:
        return self.session.scalar(select(DocumentChunk).where(
            DocumentChunk.document_id == document.id, DocumentChunk.id == chunk_id,
        ))
