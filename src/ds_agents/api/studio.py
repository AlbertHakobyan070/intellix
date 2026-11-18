"""The Agent Studio routes and the studio service's setup hook (docs/contracts/M7.md sections 3.2 and 9).

A W0g stub: an empty route table, mounted by `api.routes.add_routes` (section 3.1). M7-9 fills it."""
from aiohttp import web

__all__ = ["routes"]

routes = web.RouteTableDef()
