"""Events (docs/contracts/M1.md §8): the kind registry (`kinds`, `kinds.d`), the append wrapper (`append`), listening and the
JSONL mirror (`listen`, `mirror`), the CallRecord observer and call hooks (`calls`) and the data models of the kinds M1 emits
(`models`).

The append API is re-exported here; the other modules are imported by name, so that importing the package loads neither the LLM
facade nor the ledger."""
from ds_agents.events.append import EventError, EventSummaryTooLong, EventTooLarge, UnknownEventKind, append_event
from ds_agents.events.kinds import KindRegistryError, load_event_kinds

__all__ = [
    "EventError", "EventSummaryTooLong", "EventTooLarge", "KindRegistryError", "UnknownEventKind", "append_event",
    "load_event_kinds"]
