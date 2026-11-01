"""Pack-shared pure helpers (``COOKBOOKS.md`` §5.1): the reference evaluators for
CSV decision tables and ``when:`` conditions. Skill packs never import each other;
they may import this package. The compiler in ``ds_agents`` must match these
evaluators bit for bit; the packs' golden tests are the contract."""
