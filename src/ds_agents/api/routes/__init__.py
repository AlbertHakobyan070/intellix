"""The api's route modules, in the order they are mounted (docs/contracts/M7.md section 3.1, "Modules"; W0g).

Contract:
- `MODULES` lists the eight route modules in section 3.1's order. Each has `routes: web.RouteTableDef` and may define
  `setup(app) -> None` for startup and cleanup hooks, which the server calls at its start (section 2.1), not this module.
- `add_routes(app)` adds each module's table in that order, reading the table at call time. W0g creates every module as a
  stub with an empty table; its package fills it.
"""
from __future__ import annotations

from aiohttp import web

from ds_agents.api import sse, studio, uploads
from ds_agents.api.routes import admin, artifacts, catalogue, core, recipes

__all__ = ["MODULES", "add_routes"]

MODULES = (core, catalogue, admin, artifacts, recipes, sse, uploads, studio)


def add_routes(app: web.Application) -> None:
    for module in MODULES:
        app.add_routes(module.routes)
