from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from rag_ops.db.session import get_engine
from rag_ops.main import create_app


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as async_client:
        yield async_client
    await get_engine().dispose()
