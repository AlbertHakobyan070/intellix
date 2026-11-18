"""The run stream, the polling route and the home stream (docs/contracts/M7.md sections 3.2 and 5).

A W0g stub: an empty route table, mounted by `api.routes.add_routes` (section 3.1). M7-3 fills it."""
from aiohttp import web

__all__ = ["routes"]

routes = web.RouteTableDef()
