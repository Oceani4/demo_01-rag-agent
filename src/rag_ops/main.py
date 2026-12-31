import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from rag_ops import __version__
from rag_ops.api.routes_actions import router as actions_router
from rag_ops.api.routes_chat import router as chat_router
from rag_ops.api.routes_docs import router as docs_router
from rag_ops.api.routes_ops import router as ops_router
from rag_ops.api.schemas import HealthResponse
from rag_ops.config import get_settings
from rag_ops.db.models import Document
from rag_ops.db.session import get_db_session, get_engine

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    yield
    await get_engine().dispose()


def create_app() -> FastAPI:
    app = FastAPI(
        title="NordFlow Support & Ops Copilot",
        version=__version__,
        description=(
            "Hybrid RAG + custom Agent Loop + Human-in-the-Loop + token accounting + MCP adapter."
        ),
        lifespan=lifespan,
    )

    app.include_router(chat_router)
    app.include_router(docs_router)
    app.include_router(actions_router)
    app.include_router(ops_router)

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/health", response_model=HealthResponse, tags=["ops"])
    async def health(
        session: AsyncSession = Depends(get_db_session),
    ) -> HealthResponse | JSONResponse:
        settings = get_settings()
        warnings: list[str] = []

        try:
            await session.execute(text("SELECT 1"))
            ext_result = await session.execute(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            )
            pgvector_version = ext_result.scalar_one_or_none()
            if pgvector_version is None:
                warnings.append("pgvector extension is not installed")

            count_result = await session.execute(
                select(func.count()).select_from(Document).where(Document.status == "indexed")
            )
            indexed_documents = int(count_result.scalar_one() or 0)

            mismatch_result = await session.execute(
                select(func.count())
                .select_from(Document)
                .where(
                    Document.status == "indexed",
                    Document.embedding_model.is_not(None),
                    Document.embedding_model != settings.active_embedding_model,
                )
            )
            mismatched = int(mismatch_result.scalar_one() or 0)
            if mismatched > 0:
                warnings.append(
                    f"{mismatched} indexed document(s) use a different embedding model "
                    f"(active: {settings.active_embedding_model}). Run scripts/reindex.py."
                )

            response = HealthResponse(
                status="ok" if pgvector_version is not None else "degraded",
                version=__version__,
                database="ok",
                pgvector_version=pgvector_version,
                llm_mode=settings.llm_mode,
                llm_model=settings.active_llm_model,
                embedding_mode=settings.embedding_mode,
                embedding_model=settings.active_embedding_model,
                indexed_documents=indexed_documents,
                warnings=warnings,
            )
            if response.status != "ok":
                return JSONResponse(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    content=response.model_dump(),
                )
            return response
        except Exception as exc:
            logger.exception("Health check failed: %s", type(exc).__name__)
            degraded = HealthResponse(
                status="degraded",
                version=__version__,
                database="error",
                llm_mode=settings.llm_mode,
                llm_model=settings.active_llm_model,
                embedding_mode=settings.embedding_mode,
                embedding_model=settings.active_embedding_model,
                warnings=["database unavailable"],
            )
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=degraded.model_dump(),
            )

    return app


app = create_app()
