"""The Telegram gateway (docs/contracts/M2a.md §6-§9): handlers, the owner-only access rule, attachments, the card follower and
the outbox consumer. The gateway holds no run state; it writes `core.commands` rows and reads the views the contract names."""
