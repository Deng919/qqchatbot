"""Authenticated, read-only source health endpoint."""
from fastapi import Request
from fastapi.responses import JSONResponse

from ..source_health import source_health
from .worker_threads import guarded_to_thread


def add_source_health_routes(app, *, require_login):
    @app.get('/api/source-health')
    async def api_source_health(request: Request):
        require_login(request)
        archive = request.app.state.archive
        config = request.app.state.config

        def read():
            with archive.read_snapshot() as reader:
                return source_health(reader, config)

        # No operation claim: health remains readable while a desktop worker
        # holds the write/activity lock. Disk IO stays off the event loop.
        return JSONResponse(await guarded_to_thread(read), headers={'Cache-Control': 'no-store'})
