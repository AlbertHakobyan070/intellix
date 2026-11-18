"""The core routes: me, home, the dry run, projects, runs, gates and commands (docs/contracts/M7.md sections 3.2 and 5.3).

A W0g stub: an empty route table, mounted by `api.routes.add_routes` (section 3.1), and `home_view`'s frozen signature.
M7-2a fills the table and implements `home_view`, the one builder of both Home routes (F2-5); M7-3's home stream imports it."""
from aiohttp import web
from psycopg import AsyncConnection

from ds_agents.api import ApiDeps
from ds_agents.api.models import HomeView

__all__ = ["home_view", "routes"]

routes = web.RouteTableDef()


async def home_view(conn: AsyncConnection, deps: ApiDeps) -> HomeView:
    raise NotImplementedError("home_view is M7-2a's (docs/contracts/M7.md section 5.3)")
