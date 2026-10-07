"""Contract for minimizing prepared analytical data before LLM use."""

from briefing.schemas import AnalystContext, MemoryScope


class PortfolioContextBuilder:
    """Select task-relevant facts and memory, without collecting or writing data."""

    def build(
        self, *, scope: MemoryScope, available_context: AnalystContext
    ) -> AnalystContext:
        """Filter prepared snapshots, events, reports and theses for the task.

        Future implementation enforces trusted ownership/conversation scope,
        expiry, memory preferences and token limits while preserving warnings.
        Exposure calculations and event ranking are deterministic upstream inputs.
        """
        raise NotImplementedError("Portfolio context building is not implemented")
