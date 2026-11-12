"""The migration files: ``NNNN_name.sql``, applied by ``ds_agents.db.migrate`` in number order.

Append-only: a merged file is never edited (the runner refuses a changed one). Numbers are allotted per milestone
(docs/contracts/M1.md §5.4): M1 0001-0009, M2 0010-0029, and so on. This package exists so that ``importlib.resources`` finds the
files, in a source checkout and in an installed wheel alike.
"""
