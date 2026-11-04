"""The system of record's access layer (docs/contracts/M1.md §5).

``ds_agents.db.pool`` opens connections and pools; ``ds_agents.db.migrate`` applies the SQL files of
``ds_agents.db.migrations`` (``dsa db migrate``). Nothing is imported here, so importing a submodule loads only what it needs.
"""
