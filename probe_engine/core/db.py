# -*- coding: utf-8 -*-
"""SQLAlchemy 2.0 持久层（同时支持本地 SQLite 与 MySQL 8.0 幂等写入）。"""
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    delete,
    event,
    func,
    or_,
    select,
    text as sa_text,
    update,
)
from sqlalchemy.dialects.mysql import DOUBLE as MYSQL_DOUBLE_TYPE
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy.schema import CreateColumn

from core.schemas import (
    ArgumentSkeleton,
    BlockDiffRecord,
    BlockType,
    CopyrightPolicy,
    CritiqueCard,
    EvidenceItem,
    GCEMBEntry,
    InterpretationBlock,
    ParagraphNode,
    RecallLink,
    VerdictType,
)


BIGINT_COL = BigInteger().with_variant(Integer, "sqlite")
MYSQL_LONGTEXT = Text().with_variant(LONGTEXT, "mysql")
MYSQL_DOUBLE = Float().with_variant(MYSQL_DOUBLE_TYPE, "mysql")
UPSERT_BATCH_SIZE = 500
_MYSQL_TABLE_OPTS: dict[str, str] = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_unicode_ci",
}


@compiles(CreateColumn, "mysql")
def _compile_mysql_create_column(element: Any, compiler: Any, **kw: Any) -> str:
    ddl = compiler.visit_create_column(element, **kw)
    if element.element.info.get("mysql_on_update_current_timestamp"):
        ddl += " ON UPDATE CURRENT_TIMESTAMP"
    return ddl


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class BookORM(Base):
    __tablename__ = "books"
    __table_args__ = (
        UniqueConstraint("book_id", name="uk_book_id"),
        _MYSQL_TABLE_OPTS,
    )

    id: Mapped[int] = mapped_column(BIGINT_COL, primary_key=True, autoincrement=True)
    book_id: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    author: Mapped[str] = mapped_column(
        String(128), default="", server_default=sa_text("''"), nullable=False
    )
    copyright_policy: Mapped[str] = mapped_column(
        String(32),
        default=CopyrightPolicy.RESTRICTED_SANDBOX.value,
        server_default=sa_text("'RESTRICTED_SANDBOX'"),
        nullable=False,
    )
    source_path: Mapped[str] = mapped_column(
        String(512), default="", server_default=sa_text("''"), nullable=False
    )
    total_chapters: Mapped[int] = mapped_column(
        Integer, default=0, server_default=sa_text("0"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=utc_now,
        server_default=sa_text("CURRENT_TIMESTAMP"),
        nullable=False,
    )


class BookParagraphORM(Base):
    __tablename__ = "book_paragraphs"
    __table_args__ = (
        UniqueConstraint("book_id", "para_id", name="uk_book_para"),
        Index("idx_book_chapter", "book_id", "chapter_no"),
        _MYSQL_TABLE_OPTS,
    )

    id: Mapped[int] = mapped_column(BIGINT_COL, primary_key=True, autoincrement=True)
    book_id: Mapped[str] = mapped_column(String(64), nullable=False)
    chapter_no: Mapped[int] = mapped_column(Integer, nullable=False)
    section_no: Mapped[int] = mapped_column(Integer, nullable=False)
    para_id: Mapped[str] = mapped_column(String(64), nullable=False)
    text: Mapped[str] = mapped_column(MYSQL_LONGTEXT, nullable=False)
    char_len: Mapped[int] = mapped_column(
        Integer, default=0, server_default=sa_text("0"), nullable=False
    )


class ChapterCompileTaskORM(Base):
    __tablename__ = "chapter_compile_tasks"
    __table_args__ = (
        UniqueConstraint("task_id", "chapter_no", name="uk_task_chapter"),
        Index("idx_task_book", "book_id", "chapter_no"),
        _MYSQL_TABLE_OPTS,
    )

    id: Mapped[int] = mapped_column(BIGINT_COL, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(64), nullable=False)
    book_id: Mapped[str] = mapped_column(String(64), nullable=False)
    chapter_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), default="PENDING", server_default=sa_text("'PENDING'"), nullable=False
    )
    key_parse: Mapped[str] = mapped_column(
        String(64), default="", server_default=sa_text("''"), nullable=False
    )
    key_gen: Mapped[str] = mapped_column(
        String(64), default="", server_default=sa_text("''"), nullable=False
    )
    key_eval: Mapped[str] = mapped_column(
        String(64), default="", server_default=sa_text("''"), nullable=False
    )
    key_agg: Mapped[str] = mapped_column(
        String(64), default="", server_default=sa_text("''"), nullable=False
    )
    faithfulness_score: Mapped[Optional[float]] = mapped_column(MYSQL_DOUBLE, nullable=True)
    completeness_score: Mapped[Optional[float]] = mapped_column(MYSQL_DOUBLE, nullable=True)
    conciseness_ratio: Mapped[Optional[float]] = mapped_column(MYSQL_DOUBLE, nullable=True)
    rewrite_rounds: Mapped[int] = mapped_column(
        Integer, default=0, server_default=sa_text("0"), nullable=False
    )
    token_usage_json: Mapped[Optional[list[dict[str, Any]]]] = mapped_column(JSON, nullable=True)
    elapsed_ms: Mapped[int] = mapped_column(
        BIGINT_COL, default=0, server_default=sa_text("0"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=utc_now,
        onupdate=utc_now,
        server_default=sa_text("CURRENT_TIMESTAMP"),
        info={"mysql_on_update_current_timestamp": True},
        nullable=False,
    )


class InterpretationBlockORM(Base):
    __tablename__ = "interpretation_blocks"
    __table_args__ = (
        UniqueConstraint("task_id", "block_id", name="uk_task_block"),
        Index("idx_task_chap_seq", "task_id", "chapter_no", "seq_no"),
        Index("idx_blocks_book_id", "book_id"),
        _MYSQL_TABLE_OPTS,
    )

    id: Mapped[int] = mapped_column(BIGINT_COL, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(64), nullable=False)
    book_id: Mapped[str] = mapped_column(String(64), nullable=False)
    chapter_no: Mapped[int] = mapped_column(Integer, nullable=False)
    seq_no: Mapped[int] = mapped_column(Integer, nullable=False)
    block_id: Mapped[str] = mapped_column(String(64), nullable=False)
    block_type: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[str] = mapped_column(MYSQL_LONGTEXT, nullable=False)
    cited_para_ids_json: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    short_quotes_json: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    recall_links_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    degraded_to_quote: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=sa_text("0"), nullable=False
    )
    rewrite_round: Mapped[int] = mapped_column(
        Integer, default=0, server_default=sa_text("0"), nullable=False
    )


class CritiqueCardORM(Base):
    __tablename__ = "critique_cards"
    __table_args__ = (
        UniqueConstraint("task_id", "card_id", name="uk_task_card"),
        Index("idx_card_task_chap", "task_id", "chapter_no"),
        Index("idx_cards_book_id", "book_id"),
        _MYSQL_TABLE_OPTS,
    )

    id: Mapped[int] = mapped_column(BIGINT_COL, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(64), nullable=False)
    book_id: Mapped[str] = mapped_column(String(64), nullable=False)
    chapter_no: Mapped[int] = mapped_column(Integer, nullable=False)
    card_id: Mapped[str] = mapped_column(String(64), nullable=False)
    claim_text: Mapped[str] = mapped_column(Text, nullable=False)
    skeleton_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    verdict: Mapped[str] = mapped_column(String(32), nullable=False)
    reasoning: Mapped[str] = mapped_column(Text, nullable=False)
    evidences_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)


class CompileJobORM(Base):
    __tablename__ = "compile_jobs"
    __table_args__ = (
        UniqueConstraint("task_id", name="uk_job_task_id"),
        Index("idx_job_book_created", "book_id", "created_at"),
        _MYSQL_TABLE_OPTS,
    )

    id: Mapped[int] = mapped_column(BIGINT_COL, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(64), nullable=False)
    book_id: Mapped[str] = mapped_column(String(64), nullable=False)
    job_type: Mapped[str] = mapped_column(
        String(32),
        default="BOOK_COMPILE",
        server_default=sa_text("'BOOK_COMPILE'"),
        nullable=False,
    )
    target_chapters_json: Mapped[Optional[list[int]]] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(
        String(32), default="QUEUED", server_default=sa_text("'QUEUED'"), nullable=False
    )
    mode: Mapped[str] = mapped_column(
        String(16), default="offline", server_default=sa_text("'offline'"), nullable=False
    )
    enable_track2: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=sa_text("1"), nullable=False
    )
    agg_prompt_version: Mapped[str] = mapped_column(
        String(64), default="", server_default=sa_text("''"), nullable=False
    )
    force_recompute: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=sa_text("0"), nullable=False
    )
    total_chapters: Mapped[int] = mapped_column(
        Integer, default=0, server_default=sa_text("0"), nullable=False
    )
    completed_chapters: Mapped[int] = mapped_column(
        Integer, default=0, server_default=sa_text("0"), nullable=False
    )
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=utc_now,
        server_default=sa_text("CURRENT_TIMESTAMP"),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=utc_now,
        onupdate=utc_now,
        server_default=sa_text("CURRENT_TIMESTAMP"),
        info={"mysql_on_update_current_timestamp": True},
        nullable=False,
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class BookChapterORM(Base):
    __tablename__ = "book_chapters"
    __table_args__ = (
        UniqueConstraint("book_id", "chapter_no", name="uk_book_chapter_meta"),
        _MYSQL_TABLE_OPTS,
    )

    id: Mapped[int] = mapped_column(BIGINT_COL, primary_key=True, autoincrement=True)
    book_id: Mapped[str] = mapped_column(String(64), nullable=False)
    chapter_no: Mapped[int] = mapped_column(Integer, nullable=False)
    chapter_title: Mapped[str] = mapped_column(
        String(255), default="", server_default=sa_text("''"), nullable=False
    )
    section_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default=sa_text("0"), nullable=False
    )
    para_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default=sa_text("0"), nullable=False
    )
    char_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default=sa_text("0"), nullable=False
    )


class BlockRewriteDiffORM(Base):
    __tablename__ = "block_rewrite_diffs"
    __table_args__ = (
        UniqueConstraint("task_id", "round_no", "block_id", name="uk_diff_task_round_block"),
        Index("idx_diff_task_chap", "task_id", "chapter_no"),
        Index("idx_diffs_book_id", "book_id"),
        _MYSQL_TABLE_OPTS,
    )

    id: Mapped[int] = mapped_column(BIGINT_COL, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(64), nullable=False)
    book_id: Mapped[str] = mapped_column(String(64), nullable=False)
    chapter_no: Mapped[int] = mapped_column(Integer, nullable=False)
    round_no: Mapped[int] = mapped_column(Integer, nullable=False)
    block_id: Mapped[str] = mapped_column(String(64), nullable=False)
    before_content: Mapped[str] = mapped_column(MYSQL_LONGTEXT, nullable=False)
    after_content: Mapped[str] = mapped_column(MYSQL_LONGTEXT, nullable=False)
    unified_diff: Mapped[str] = mapped_column(MYSQL_LONGTEXT, nullable=False)
    targeted_error_types_json: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    added_fact_ids_json: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    degraded_to_quote: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=sa_text("0"), nullable=False
    )
    changed: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=sa_text("1"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=utc_now,
        server_default=sa_text("CURRENT_TIMESTAMP"),
        nullable=False,
    )


class BookConceptORM(Base):
    __tablename__ = "book_concepts"
    __table_args__ = (
        UniqueConstraint("task_id", "concept", name="uk_concept_task_name"),
        Index(
            "idx_concept_book_task",
            "book_id",
            "task_id",
            "first_chapter_no",
            "seq_no",
        ),
        _MYSQL_TABLE_OPTS,
    )

    id: Mapped[int] = mapped_column(BIGINT_COL, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(64), nullable=False)
    book_id: Mapped[str] = mapped_column(String(64), nullable=False)
    seq_no: Mapped[int] = mapped_column(
        Integer, default=1, server_default=sa_text("1"), nullable=False
    )
    concept: Mapped[str] = mapped_column(String(128), nullable=False)
    aliases_json: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    first_chapter_no: Mapped[int] = mapped_column(Integer, nullable=False)
    first_para_id: Mapped[str] = mapped_column(String(64), nullable=False)
    brief_def: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=utc_now,
        server_default=sa_text("CURRENT_TIMESTAMP"),
        nullable=False,
    )


def build_engine(database_url: str) -> Engine:
    """创建数据库引擎；若为本地 SQLite 自动创建父目录并启用 WAL+busy_timeout；若为 MySQL 启用连接池与超时参数。"""
    is_sqlite_memory = database_url.endswith(":memory:")
    if database_url.startswith("sqlite:///") and not is_sqlite_memory:
        db_file = Path(database_url.removeprefix("sqlite:///"))
        db_file.parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {"future": True, "pool_pre_ping": True}
    if database_url.startswith("mysql"):
        kwargs.update(
            {
                "pool_recycle": 1800,
                "pool_size": 5,
                "max_overflow": 10,
                "connect_args": {
                    "connect_timeout": 10,
                    "read_timeout": 30,
                    "write_timeout": 30,
                },
            }
        )
    engine = create_engine(database_url, **kwargs)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_conn: Any, _connection_record: Any) -> None:
            cursor = dbapi_conn.cursor()
            try:
                cursor.execute("PRAGMA busy_timeout=5000")
                if not is_sqlite_memory:
                    cursor.execute("PRAGMA journal_mode=WAL")
            finally:
                cursor.close()
    return engine


def init_db(engine: Engine) -> None:
    """初始化所有探针核心表。"""
    Base.metadata.create_all(engine)


def _dialect_upsert(
    session: Session,
    table: Any,
    values_list: list[dict[str, Any]],
    conflict_cols: list[str],
    update_cols: list[str],
    batch_size: int = UPSERT_BATCH_SIZE,
) -> None:
    if not values_list:
        return
    dialect_name = session.bind.dialect.name if session.bind is not None else "sqlite"
    step = max(1, batch_size)
    for start in range(0, len(values_list), step):
        chunk = values_list[start : start + step]
        if dialect_name == "mysql":
            stmt = mysql_insert(table).values(chunk)
            update_map = {col: stmt.inserted[col] for col in update_cols}
            stmt = stmt.on_duplicate_key_update(**update_map)
        else:
            stmt = sqlite_insert(table).values(chunk)
            update_map = {col: getattr(stmt.excluded, col) for col in update_cols}
            stmt = stmt.on_conflict_do_update(
                index_elements=conflict_cols, set_=update_map
            )
        session.execute(stmt)


def upsert_book(
    engine: Engine,
    book_id: str,
    title: str,
    author: str = "",
    copyright_policy: CopyrightPolicy = CopyrightPolicy.RESTRICTED_SANDBOX,
    source_path: str = "",
    total_chapters: int = 0,
    preserve_existing_metadata: bool = False,
) -> None:
    update_cols = (
        ["total_chapters"]
        if preserve_existing_metadata
        else ["title", "author", "copyright_policy", "source_path", "total_chapters"]
    )
    with Session(engine) as session:
        _dialect_upsert(
            session,
            BookORM.__table__,
            [
                {
                    "book_id": str(book_id or "")[:64],
                    "title": str(title or "")[:255],
                    "author": str(author or "")[:128],
                    "copyright_policy": copyright_policy.value,
                    "source_path": str(source_path or "")[:512],
                    "total_chapters": total_chapters,
                    "created_at": utc_now(),
                }
            ],
            conflict_cols=["book_id"],
            update_cols=update_cols,
        )
        session.commit()


def replace_chapter_paragraphs(
    engine: Engine,
    book_id: str,
    chapter_no: int,
    paragraphs: list[ParagraphNode],
) -> None:
    """按 (book_id, chapter_no) 原子替换整章原文段落，删除章节缩短后的残留尾段。"""
    current_ids = [p.para_id for p in paragraphs]
    rows = [
        {
            "book_id": p.book_id,
            "chapter_no": p.chapter_no,
            "section_no": p.section_no,
            "para_id": p.para_id,
            "text": p.text,
            "char_len": p.char_len,
        }
        for p in paragraphs
    ]
    with Session(engine) as session:
        if current_ids:
            session.execute(
                delete(BookParagraphORM).where(
                    BookParagraphORM.book_id == book_id,
                    BookParagraphORM.chapter_no == chapter_no,
                    BookParagraphORM.para_id.notin_(current_ids),
                )
            )
        else:
            session.execute(
                delete(BookParagraphORM).where(
                    BookParagraphORM.book_id == book_id,
                    BookParagraphORM.chapter_no == chapter_no,
                )
            )
        _dialect_upsert(
            session,
            BookParagraphORM.__table__,
            rows,
            conflict_cols=["book_id", "para_id"],
            update_cols=["chapter_no", "section_no", "text", "char_len"],
        )
        session.commit()


def upsert_paragraphs(engine: Engine, paragraphs: list[ParagraphNode]) -> None:
    if not paragraphs:
        return
    rows = [
        {
            "book_id": p.book_id,
            "chapter_no": p.chapter_no,
            "section_no": p.section_no,
            "para_id": p.para_id,
            "text": p.text,
            "char_len": p.char_len,
        }
        for p in paragraphs
    ]
    with Session(engine) as session:
        _dialect_upsert(
            session,
            BookParagraphORM.__table__,
            rows,
            conflict_cols=["book_id", "para_id"],
            update_cols=["chapter_no", "section_no", "text", "char_len"],
        )
        session.commit()


def upsert_chapter_task(
    engine: Engine,
    task_id: str,
    book_id: str,
    chapter_no: int,
    status: str,
    key_parse: str = "",
    key_gen: str = "",
    key_eval: str = "",
    key_agg: str = "",
    faithfulness_score: Optional[float] = None,
    completeness_score: Optional[float] = None,
    conciseness_ratio: Optional[float] = None,
    rewrite_rounds: int = 0,
    token_usage_json: Optional[list[dict[str, Any]]] = None,
    elapsed_ms: int = 0,
) -> None:
    with Session(engine) as session:
        _dialect_upsert(
            session,
            ChapterCompileTaskORM.__table__,
            [
                {
                    "task_id": task_id,
                    "book_id": book_id,
                    "chapter_no": chapter_no,
                    "status": status,
                    "key_parse": key_parse,
                    "key_gen": key_gen,
                    "key_eval": key_eval,
                    "key_agg": key_agg,
                    "faithfulness_score": faithfulness_score,
                    "completeness_score": completeness_score,
                    "conciseness_ratio": conciseness_ratio,
                    "rewrite_rounds": rewrite_rounds,
                    "token_usage_json": token_usage_json,
                    "elapsed_ms": elapsed_ms,
                    "updated_at": utc_now(),
                }
            ],
            conflict_cols=["task_id", "chapter_no"],
            update_cols=[
                "book_id",
                "status",
                "key_parse",
                "key_gen",
                "key_eval",
                "key_agg",
                "faithfulness_score",
                "completeness_score",
                "conciseness_ratio",
                "rewrite_rounds",
                "token_usage_json",
                "elapsed_ms",
                "updated_at",
            ],
        )
        session.commit()


def get_chapter_task(
    engine: Engine, task_id: str, chapter_no: int
) -> Optional[dict[str, Any]]:
    with Session(engine) as session:
        row = session.scalar(
            select(ChapterCompileTaskORM).where(
                ChapterCompileTaskORM.task_id == task_id,
                ChapterCompileTaskORM.chapter_no == chapter_no,
            )
        )
        if row is None:
            return None
        return {
            "task_id": row.task_id,
            "book_id": row.book_id,
            "chapter_no": row.chapter_no,
            "status": row.status,
            "key_parse": row.key_parse,
            "key_gen": row.key_gen,
            "key_eval": row.key_eval,
            "key_agg": row.key_agg,
            "faithfulness_score": row.faithfulness_score,
            "completeness_score": row.completeness_score,
            "conciseness_ratio": row.conciseness_ratio,
            "rewrite_rounds": row.rewrite_rounds,
            "token_usage_json": row.token_usage_json,
            "elapsed_ms": row.elapsed_ms,
        }


def replace_chapter_blocks(
    engine: Engine,
    task_id: str,
    book_id: str,
    chapter_no: int,
    blocks: list[InterpretationBlock],
) -> None:
    """按 (task_id, chapter_no) 幂等替换整章解读块。"""
    with Session(engine) as session:
        session.execute(
            delete(InterpretationBlockORM).where(
                InterpretationBlockORM.task_id == task_id,
                InterpretationBlockORM.chapter_no == chapter_no,
            )
        )
        rows = [
            {
                "task_id": task_id,
                "book_id": book_id,
                "chapter_no": chapter_no,
                "seq_no": b.seq_no,
                "block_id": b.block_id,
                "block_type": b.block_type.value,
                "content": b.content,
                "cited_para_ids_json": b.cited_para_ids,
                "short_quotes_json": b.short_quotes,
                "recall_links_json": [rl.model_dump() for rl in b.recall_links],
                "degraded_to_quote": b.degraded_to_quote,
                "rewrite_round": b.rewrite_round,
            }
            for b in blocks
        ]
        _dialect_upsert(
            session,
            InterpretationBlockORM.__table__,
            rows,
            conflict_cols=["task_id", "block_id"],
            update_cols=[
                "book_id",
                "chapter_no",
                "seq_no",
                "block_type",
                "content",
                "cited_para_ids_json",
                "short_quotes_json",
                "recall_links_json",
                "degraded_to_quote",
                "rewrite_round",
            ],
        )
        session.commit()


def replace_chapter_critique_cards(
    engine: Engine,
    task_id: str,
    book_id: str,
    chapter_no: int,
    cards: list[CritiqueCard],
) -> None:
    """按 (task_id, chapter_no) 幂等替换整章批判核验卡片。"""
    with Session(engine) as session:
        session.execute(
            delete(CritiqueCardORM).where(
                CritiqueCardORM.task_id == task_id,
                CritiqueCardORM.chapter_no == chapter_no,
            )
        )
        rows = [
            {
                "task_id": task_id,
                "book_id": book_id,
                "chapter_no": chapter_no,
                "card_id": c.card_id,
                "claim_text": c.claim_text,
                "skeleton_json": c.argument_skeleton.model_dump(),
                "verdict": c.verdict.value,
                "reasoning": c.reasoning,
                "evidences_json": [e.model_dump() for e in c.evidences],
            }
            for c in cards
        ]
        _dialect_upsert(
            session,
            CritiqueCardORM.__table__,
            rows,
            conflict_cols=["task_id", "card_id"],
            update_cols=[
                "book_id",
                "chapter_no",
                "claim_text",
                "skeleton_json",
                "verdict",
                "reasoning",
                "evidences_json",
            ],
        )
        session.commit()


_ALLOWED_CHAPTER_TASK_PATCH_FIELDS = frozenset(
    {
        "status",
        "key_parse",
        "key_gen",
        "key_eval",
        "key_agg",
        "faithfulness_score",
        "completeness_score",
        "conciseness_ratio",
        "rewrite_rounds",
        "token_usage_json",
        "elapsed_ms",
    }
)


def get_chapter_paragraphs(
    engine: Engine, book_id: str, chapter_no: int
) -> list[ParagraphNode]:
    """按 section_no、para_id 升序读取指定章节的原文段落。"""
    with Session(engine) as session:
        rows = session.scalars(
            select(BookParagraphORM)
            .where(
                BookParagraphORM.book_id == book_id,
                BookParagraphORM.chapter_no == chapter_no,
            )
            .order_by(
                BookParagraphORM.section_no.asc(),
                BookParagraphORM.para_id.asc(),
            )
        ).all()
        return [
            ParagraphNode(
                book_id=r.book_id,
                chapter_no=r.chapter_no,
                section_no=r.section_no,
                para_id=r.para_id,
                text=r.text,
                char_len=r.char_len,
            )
            for r in rows
        ]


def get_chapter_blocks(
    engine: Engine, task_id: str, chapter_no: int
) -> list[InterpretationBlock]:
    """按 seq_no 升序读取指定任务与章节的双源解读块。"""
    with Session(engine) as session:
        rows = session.scalars(
            select(InterpretationBlockORM)
            .where(
                InterpretationBlockORM.task_id == task_id,
                InterpretationBlockORM.chapter_no == chapter_no,
            )
            .order_by(InterpretationBlockORM.seq_no.asc())
        ).all()
        return [
            InterpretationBlock(
                block_id=r.block_id,
                chapter_no=r.chapter_no,
                seq_no=r.seq_no,
                block_type=BlockType(r.block_type),
                content=r.content,
                cited_para_ids=list(r.cited_para_ids_json or []),
                short_quotes=list(r.short_quotes_json or []),
                recall_links=[
                    RecallLink.model_validate(rl)
                    for rl in (r.recall_links_json or [])
                ],
                degraded_to_quote=bool(r.degraded_to_quote),
                rewrite_round=int(r.rewrite_round),
            )
            for r in rows
        ]


def get_task_summary(engine: Engine, task_id: str) -> list[dict[str, Any]]:
    """按 chapter_no 升序返回指定任务所有章节的状态与指标摘要。"""
    with Session(engine) as session:
        rows = session.scalars(
            select(ChapterCompileTaskORM)
            .where(ChapterCompileTaskORM.task_id == task_id)
            .order_by(ChapterCompileTaskORM.chapter_no.asc())
        ).all()
        return [
            {
                "task_id": r.task_id,
                "book_id": r.book_id,
                "chapter_no": r.chapter_no,
                "status": r.status,
                "key_parse": r.key_parse,
                "key_gen": r.key_gen,
                "key_eval": r.key_eval,
                "key_agg": r.key_agg,
                "faithfulness_score": r.faithfulness_score,
                "completeness_score": r.completeness_score,
                "conciseness_ratio": r.conciseness_ratio,
                "rewrite_rounds": r.rewrite_rounds,
                "token_usage_json": r.token_usage_json,
                "elapsed_ms": r.elapsed_ms,
            }
            for r in rows
        ]


def patch_chapter_task(
    engine: Engine,
    task_id: str,
    book_id: str,
    chapter_no: int,
    **fields: Any,
) -> None:
    """局部增量原子更新章节任务字段，保留未传入列（如 key_parse）；不存在时按默认值插入。"""
    unknown = set(fields.keys()) - _ALLOWED_CHAPTER_TASK_PATCH_FIELDS
    if unknown:
        raise ValueError(
            f"Unsupported ChapterCompileTaskORM patch field(s): {sorted(unknown)}"
        )

    now = utc_now()
    row_values: dict[str, Any] = {
        "task_id": task_id,
        "book_id": book_id,
        "chapter_no": chapter_no,
        "status": "PENDING",
        "key_parse": "",
        "key_gen": "",
        "key_eval": "",
        "key_agg": "",
        "faithfulness_score": None,
        "completeness_score": None,
        "conciseness_ratio": None,
        "rewrite_rounds": 0,
        "token_usage_json": None,
        "elapsed_ms": 0,
        "updated_at": now,
    }
    row_values.update(fields)
    update_cols = ["book_id", "updated_at"] + [
        col for col in fields.keys() if col not in ("book_id", "updated_at")
    ]
    with Session(engine) as session:
        _dialect_upsert(
            session,
            ChapterCompileTaskORM.__table__,
            [row_values],
            conflict_cols=["task_id", "chapter_no"],
            update_cols=update_cols,
        )
        session.commit()


def count_table_rows(
    engine: Engine, task_id: str, chapter_no: Optional[int] = None
) -> dict[str, int]:
    """统计指定任务（及可选章节）在任务、解读块、批判卡片三张表中的行数。"""
    with Session(engine) as session:
        task_q = select(func.count(ChapterCompileTaskORM.id)).where(
            ChapterCompileTaskORM.task_id == task_id
        )
        block_q = select(func.count(InterpretationBlockORM.id)).where(
            InterpretationBlockORM.task_id == task_id
        )
        card_q = select(func.count(CritiqueCardORM.id)).where(
            CritiqueCardORM.task_id == task_id
        )
        if chapter_no is not None:
            task_q = task_q.where(ChapterCompileTaskORM.chapter_no == chapter_no)
            block_q = block_q.where(InterpretationBlockORM.chapter_no == chapter_no)
            card_q = card_q.where(CritiqueCardORM.chapter_no == chapter_no)
        return {
            "tasks": int(session.scalar(task_q) or 0),
            "blocks": int(session.scalar(block_q) or 0),
            "critique_cards": int(session.scalar(card_q) or 0),
        }


def get_chapter_critique_cards(
    engine: Engine, task_id: str, chapter_no: int
) -> list[CritiqueCard]:
    """按 card_id 升序读取指定任务与章节的第二轨批判核验卡片。"""
    with Session(engine) as session:
        rows = session.scalars(
            select(CritiqueCardORM)
            .where(
                CritiqueCardORM.task_id == task_id,
                CritiqueCardORM.chapter_no == chapter_no,
            )
            .order_by(CritiqueCardORM.card_id.asc())
        ).all()
        return [
            CritiqueCard(
                card_id=r.card_id,
                chapter_no=r.chapter_no,
                claim_text=r.claim_text,
                argument_skeleton=ArgumentSkeleton.model_validate(r.skeleton_json),
                verdict=VerdictType(r.verdict),
                reasoning=r.reasoning,
                evidences=[
                    EvidenceItem.model_validate(ev)
                    for ev in (r.evidences_json or [])
                ],
            )
            for r in rows
        ]


_ALLOWED_COMPILE_JOB_PATCH_FIELDS = frozenset(
    {
        "book_id",
        "job_type",
        "target_chapters_json",
        "status",
        "mode",
        "enable_track2",
        "agg_prompt_version",
        "force_recompute",
        "total_chapters",
        "completed_chapters",
        "error_message",
        "finished_at",
    }
)


def _serialize_compile_job(row: CompileJobORM) -> dict[str, Any]:
    return {
        "task_id": row.task_id,
        "book_id": row.book_id,
        "job_type": row.job_type,
        "target_chapters": (
            list(row.target_chapters_json)
            if row.target_chapters_json is not None
            else None
        ),
        "status": row.status,
        "mode": row.mode,
        "enable_track2": bool(row.enable_track2),
        "agg_prompt_version": row.agg_prompt_version,
        "force_recompute": bool(row.force_recompute),
        "total_chapters": int(row.total_chapters),
        "completed_chapters": int(row.completed_chapters),
        "error_message": row.error_message,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "finished_at": row.finished_at,
    }


def get_book(engine: Engine, book_id: str) -> Optional[dict[str, Any]]:
    """按 book_id 读取图书元数据。"""
    with Session(engine) as session:
        row = session.scalar(select(BookORM).where(BookORM.book_id == book_id))
        if row is None:
            return None
        return {
            "book_id": row.book_id,
            "title": row.title,
            "author": row.author,
            "copyright_policy": row.copyright_policy,
            "source_path": row.source_path,
            "total_chapters": int(row.total_chapters),
            "created_at": row.created_at,
        }


def upsert_compile_job(
    engine: Engine,
    task_id: str,
    book_id: str,
    job_type: str = "BOOK_COMPILE",
    target_chapters: Optional[list[int]] = None,
    status: str = "QUEUED",
    mode: str = "offline",
    enable_track2: bool = True,
    agg_prompt_version: str = "",
    force_recompute: bool = False,
    total_chapters: int = 0,
    completed_chapters: int = 0,
    error_message: Optional[str] = None,
    finished_at: Optional[datetime] = None,
) -> None:
    """幂等创建或更新整书/单章异步编译任务记录（compile_jobs）。"""
    now = utc_now()
    with Session(engine) as session:
        _dialect_upsert(
            session,
            CompileJobORM.__table__,
            [
                {
                    "task_id": task_id[:64],
                    "book_id": book_id[:64],
                    "job_type": job_type[:32],
                    "target_chapters_json": (
                        list(target_chapters) if target_chapters is not None else None
                    ),
                    "status": status[:32],
                    "mode": mode[:16],
                    "enable_track2": bool(enable_track2),
                    "agg_prompt_version": (agg_prompt_version or "")[:64],
                    "force_recompute": bool(force_recompute),
                    "total_chapters": int(total_chapters),
                    "completed_chapters": int(completed_chapters),
                    "error_message": error_message,
                    "created_at": now,
                    "updated_at": now,
                    "finished_at": finished_at,
                }
            ],
            conflict_cols=["task_id"],
            update_cols=[
                "book_id",
                "job_type",
                "target_chapters_json",
                "status",
                "mode",
                "enable_track2",
                "agg_prompt_version",
                "force_recompute",
                "total_chapters",
                "completed_chapters",
                "error_message",
                "updated_at",
                "finished_at",
            ],
        )
        session.commit()


def patch_compile_job(engine: Engine, task_id: str, **fields: Any) -> bool:
    """局部更新 compile_jobs 字段；返回任务是否存在并已更新。"""
    unknown = set(fields.keys()) - _ALLOWED_COMPILE_JOB_PATCH_FIELDS
    if unknown:
        raise ValueError(
            f"Unsupported CompileJobORM patch field(s): {sorted(unknown)}"
        )
    with Session(engine) as session:
        row = session.scalar(
            select(CompileJobORM).where(CompileJobORM.task_id == task_id)
        )
        if row is None:
            return False
        for key, val in fields.items():
            if key == "agg_prompt_version" and val is not None:
                val = str(val)[:64]
            elif key == "status" and val is not None:
                val = str(val)[:32]
            elif key == "job_type" and val is not None:
                val = str(val)[:32]
            elif key == "mode" and val is not None:
                val = str(val)[:16]
            setattr(row, key, val)
        row.updated_at = utc_now()
        session.commit()
        return True


def get_compile_job(engine: Engine, task_id: str) -> Optional[dict[str, Any]]:
    """按 task_id 读取编译作业记录。"""
    with Session(engine) as session:
        row = session.scalar(
            select(CompileJobORM).where(CompileJobORM.task_id == task_id)
        )
        return _serialize_compile_job(row) if row is not None else None


def list_book_compile_jobs(
    engine: Engine, book_id: str, limit: int = 50
) -> list[dict[str, Any]]:
    """按 created_at 降序读取指定图书的编译作业历史。"""
    with Session(engine) as session:
        rows = session.scalars(
            select(CompileJobORM)
            .where(CompileJobORM.book_id == book_id)
            .order_by(CompileJobORM.created_at.desc(), CompileJobORM.id.desc())
            .limit(max(1, limit))
        ).all()
        return [_serialize_compile_job(r) for r in rows]


def fail_stale_running_jobs(
    engine: Engine,
    reason: str = "Interrupted by service restart",
) -> int:
    """服务启动时将遗留的 QUEUED/RUNNING 作业收敛为 FAILED，避免任务永久卡死。"""
    now = utc_now()
    with Session(engine) as session:
        result = session.execute(
            update(CompileJobORM)
            .where(CompileJobORM.status.in_(("QUEUED", "RUNNING")))
            .values(
                status="FAILED",
                error_message=reason,
                updated_at=now,
                finished_at=now,
            )
        )
        session.commit()
        return int(result.rowcount or 0)


def count_completed_chapter_tasks(engine: Engine, task_id: str) -> int:
    """统计指定任务中处于 COMPLETED* 或 EVALUATED_* 状态的章节数。"""
    with Session(engine) as session:
        count = session.scalar(
            select(func.count(ChapterCompileTaskORM.id)).where(
                ChapterCompileTaskORM.task_id == task_id,
                or_(
                    ChapterCompileTaskORM.status.like("COMPLETED%"),
                    ChapterCompileTaskORM.status.like("EVALUATED_%"),
                ),
            )
        )
        return int(count or 0)


def get_task_owner_book_id(engine: Engine, task_id: str) -> Optional[str]:
    """查询 chapter_compile_tasks 中 task_id 已绑定的 book_id（不存在则返回 None）。"""
    with Session(engine) as session:
        row = session.scalar(
            select(ChapterCompileTaskORM.book_id)
            .where(ChapterCompileTaskORM.task_id == task_id)
            .limit(1)
        )
        return str(row) if row is not None else None


def upsert_book_chapters(engine: Engine, parsed_book: Any) -> None:
    """幂等写入图书章节目录元数据（book_chapters）。"""
    chapters = list(getattr(parsed_book, "chapters", None) or [])
    if not chapters:
        return
    book_id = str(getattr(parsed_book, "book_id"))[:64]
    rows: list[dict[str, Any]] = []
    for ch in chapters:
        paras = list(getattr(ch, "paragraphs", None) or [])
        section_count = len({p.section_no for p in paras}) if paras else 0
        para_count = len(paras)
        char_count = sum(int(p.char_len) for p in paras)
        rows.append(
            {
                "book_id": book_id,
                "chapter_no": int(ch.chapter_no),
                "chapter_title": str(getattr(ch, "chapter_title", "") or "")[:255],
                "section_count": section_count,
                "para_count": para_count,
                "char_count": char_count,
            }
        )
    with Session(engine) as session:
        _dialect_upsert(
            session,
            BookChapterORM.__table__,
            rows,
            conflict_cols=["book_id", "chapter_no"],
            update_cols=["chapter_title", "section_count", "para_count", "char_count"],
        )
        session.commit()


def get_book_chapters(engine: Engine, book_id: str) -> list[dict[str, Any]]:
    """按 chapter_no 升序读取指定图书的章节目录元数据。"""
    with Session(engine) as session:
        rows = session.scalars(
            select(BookChapterORM)
            .where(BookChapterORM.book_id == book_id)
            .order_by(BookChapterORM.chapter_no.asc())
        ).all()
        return [
            {
                "book_id": r.book_id,
                "chapter_no": int(r.chapter_no),
                "chapter_title": r.chapter_title,
                "section_count": int(r.section_count),
                "para_count": int(r.para_count),
                "char_count": int(r.char_count),
            }
            for r in rows
        ]


def replace_chapter_block_diffs(
    engine: Engine,
    task_id: str,
    book_id: str,
    chapter_no: int,
    diffs: list[BlockDiffRecord],
) -> None:
    """按 (task_id, chapter_no) 幂等替换整章坐标级重写 Diff 记录。"""
    deduped: dict[tuple[int, str], BlockDiffRecord] = {}
    for d in diffs:
        deduped[(int(d.round_no), str(d.block_id)[:64])] = d
    now = utc_now()
    rows = [
        {
            "task_id": task_id[:64],
            "book_id": book_id[:64],
            "chapter_no": int(chapter_no),
            "round_no": round_no,
            "block_id": block_id,
            "before_content": d.before_content,
            "after_content": d.after_content,
            "unified_diff": d.unified_diff,
            "targeted_error_types_json": list(d.targeted_error_types),
            "added_fact_ids_json": list(d.added_fact_ids),
            "degraded_to_quote": bool(d.degraded_to_quote),
            "changed": bool(d.changed),
            "created_at": now,
        }
        for (round_no, block_id), d in deduped.items()
    ]
    with Session(engine) as session:
        session.execute(
            delete(BlockRewriteDiffORM).where(
                BlockRewriteDiffORM.task_id == task_id,
                BlockRewriteDiffORM.chapter_no == chapter_no,
            )
        )
        _dialect_upsert(
            session,
            BlockRewriteDiffORM.__table__,
            rows,
            conflict_cols=["task_id", "round_no", "block_id"],
            update_cols=[
                "book_id",
                "chapter_no",
                "before_content",
                "after_content",
                "unified_diff",
                "targeted_error_types_json",
                "added_fact_ids_json",
                "degraded_to_quote",
                "changed",
            ],
        )
        session.commit()


def get_chapter_block_diffs(
    engine: Engine, task_id: str, chapter_no: int
) -> list[dict[str, Any]]:
    """按 round_no、block_id 升序读取指定任务与章节的坐标级重写 Diff 记录。"""
    with Session(engine) as session:
        rows = session.scalars(
            select(BlockRewriteDiffORM)
            .where(
                BlockRewriteDiffORM.task_id == task_id,
                BlockRewriteDiffORM.chapter_no == chapter_no,
            )
            .order_by(
                BlockRewriteDiffORM.round_no.asc(),
                BlockRewriteDiffORM.block_id.asc(),
            )
        ).all()
        return [
            {
                "task_id": r.task_id,
                "book_id": r.book_id,
                "chapter_no": int(r.chapter_no),
                "round_no": int(r.round_no),
                "block_id": r.block_id,
                "before_content": r.before_content,
                "after_content": r.after_content,
                "unified_diff": r.unified_diff,
                "targeted_error_types": list(r.targeted_error_types_json or []),
                "added_fact_ids": list(r.added_fact_ids_json or []),
                "degraded_to_quote": bool(r.degraded_to_quote),
                "changed": bool(r.changed),
                "created_at": r.created_at,
            }
            for r in rows
        ]


def _concept_dedup_key(name: str) -> str:
    """Unicode NFKD 去变音符号 + casefold 规范化键（对齐 MySQL utf8mb4_unicode_ci 去重行为）。"""
    decomposed = unicodedata.normalize("NFKD", name)
    folded = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return folded.casefold()


def replace_book_concepts(
    engine: Engine,
    task_id: str,
    book_id: str,
    entries: list[GCEMBEntry],
    max_entries: int = 80,
) -> int:
    """按 task_id 幂等替换整书 GCEMB 概念词典（NFKD 折叠+大小写无关去重，硬上限 max_entries）。"""
    safe_task_id = task_id[:64]
    safe_book_id = book_id[:64]
    limit = max(0, int(max_entries))

    deduped: list[GCEMBEntry] = []
    seen_keys: set[str] = set()
    for entry in entries:
        raw_name = (entry.concept or "").strip()
        if not raw_name:
            continue
        truncated_name = raw_name[:128]
        norm_key = _concept_dedup_key(truncated_name)
        if norm_key in seen_keys:
            continue
        seen_keys.add(norm_key)
        deduped.append(entry)
        if len(deduped) >= limit:
            break

    now = utc_now()
    rows = [
        {
            "task_id": safe_task_id,
            "book_id": safe_book_id,
            "seq_no": idx,
            "concept": entry.concept.strip()[:128],
            "aliases_json": [
                str(a).strip() for a in (entry.aliases or []) if str(a).strip()
            ],
            "first_chapter_no": max(1, int(entry.first_chapter_no)),
            "first_para_id": (entry.first_para_id or "").strip()[:64],
            "brief_def": (entry.brief_def or "").strip(),
            "created_at": now,
        }
        for idx, entry in enumerate(deduped, start=1)
    ]

    with Session(engine) as session:
        session.execute(
            delete(BookConceptORM).where(BookConceptORM.task_id == safe_task_id)
        )
        _dialect_upsert(
            session,
            BookConceptORM.__table__,
            rows,
            conflict_cols=["task_id", "concept"],
            update_cols=[
                "book_id",
                "seq_no",
                "aliases_json",
                "first_chapter_no",
                "first_para_id",
                "brief_def",
                "created_at",
            ],
        )
        session.commit()
    return len(rows)


def list_book_concepts(
    engine: Engine,
    book_id: str,
    task_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    """读取指定图书（及可选 task_id）的 GCEMB 概念词典；缺省取最新存在概念的任务。"""
    with Session(engine) as session:
        resolved_task_id = task_id
        if resolved_task_id is None:
            resolved_task_id = session.scalar(
                select(BookConceptORM.task_id)
                .where(BookConceptORM.book_id == book_id)
                .order_by(BookConceptORM.created_at.desc(), BookConceptORM.id.desc())
                .limit(1)
            )
            if not resolved_task_id:
                return []
        rows = session.scalars(
            select(BookConceptORM)
            .where(
                BookConceptORM.book_id == book_id,
                BookConceptORM.task_id == resolved_task_id,
            )
            .order_by(
                BookConceptORM.first_chapter_no.asc(),
                BookConceptORM.seq_no.asc(),
                BookConceptORM.id.asc(),
            )
        ).all()
        return [
            {
                "task_id": r.task_id,
                "book_id": r.book_id,
                "seq_no": int(r.seq_no),
                "concept": r.concept,
                "aliases": list(r.aliases_json or []),
                "first_chapter_no": int(r.first_chapter_no),
                "first_para_id": r.first_para_id,
                "brief_def": r.brief_def,
                "created_at": r.created_at,
            }
            for r in rows
        ]
