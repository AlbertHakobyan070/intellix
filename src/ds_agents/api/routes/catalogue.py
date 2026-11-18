"""The projects, cookbooks, compile preview and evidence routes (docs/contracts/M7.md section 3.2).

A W0g stub: an empty route table, mounted by `api.routes.add_routes` (section 3.1). M7-2b fills it."""
from aiohttp import web

__all__ = ["routes"]

routes = web.RouteTableDef()
