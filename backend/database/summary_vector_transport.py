"""Single-attempt, cancellable Pinecone requests for optional owner summaries only."""

import asyncio
from copy import copy
from functools import partial
from typing import Any

from pinecone import Pinecone

from config.summary_context import context_stage


class SummaryVectorIndex:
    """Keep owner routing outside the transport; never mutate the shared index."""

    def __init__(self, index: Any):
        self.index = index

    def query(self, *, _request_timeout: float, **kwargs: Any) -> Any:
        async def request() -> Any:
            # Pinecone 7.3.0's aiohttp transport ignores _request_timeout. The
            # outer cancellation scope bounds connection, response body and cleanup.
            async with asyncio.timeout(_request_timeout):
                config = copy(self.index._openapi_config)
                config.retries = None
                controller: Any = Pinecone(api_key=self.index._config.api_key)
                # 7.3.0 rejects the retired openapi_config constructor keyword.
                # This is a new private controller, never the shared one.
                controller._openapi_config = config
                host = self.index._config.host
                try:
                    async_index = controller.IndexAsyncio(host=host)
                except ValueError:
                    # Pinecone 7.3.0's check_realistic_host() rejects single-label Docker
                    # service hostnames (e.g. http://omi-backend:8090) that lack a dot.
                    from pinecone.db_data import _IndexAsyncio
                    from pinecone.utils import normalize_host

                    async_index = _IndexAsyncio(
                        host=normalize_host(host),
                        api_key=self.index._config.api_key,
                        openapi_config=config,
                        source_tag=controller.config.source_tag,
                    )
                async with async_index as client:
                    # Pinned 7.3.0 has no public redirect option. This handle is
                    # private to one summary request; redirects must not add IO.
                    transport: Any = client._api_client.rest_client._retry_client
                    transport._retry_options = type(transport._retry_options)(attempts=1)
                    transport.request = partial(transport.request, allow_redirects=False)
                    return await client.query(**kwargs)

        with context_stage('vector'):
            return asyncio.run(request())
