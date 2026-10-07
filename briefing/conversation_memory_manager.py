"""Contracts for scoped, expiring conversation summaries and working theses."""

from datetime import datetime

from briefing.schemas import ConversationMemorySummary, MemoryScope, ThesisRecord


class ConversationMemoryManager:
    """Own memory retention and explicit deletion, never portfolio state."""

    def load_summary(
        self, *, scope: MemoryScope, as_of: datetime
    ) -> ConversationMemorySummary | None:
        """Read only authorized, unexpired memory; absence is not reconstructed."""
        raise NotImplementedError("Conversation memory reading is not implemented")

    def load_theses(
        self, *, scope: MemoryScope, as_of: datetime
    ) -> tuple[ThesisRecord, ...]:
        """Read scoped, unexpired working theses with their original provenance."""
        raise NotImplementedError("Thesis reading is not implemented")

    def store_thesis(self, *, scope: MemoryScope, thesis: ThesisRecord) -> None:
        """Persist only after application policy validates scope, sources and expiry.

        LLM suggestions do not automatically qualify for long-term storage.
        """
        raise NotImplementedError("Thesis storage is not implemented")

    def forget(self, *, scope: MemoryScope) -> None:
        """Delete scoped memory and derivatives; user-wide requests cover all chats."""
        raise NotImplementedError("Conversation memory deletion is not implemented")
