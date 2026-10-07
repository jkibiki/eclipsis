"""Contract for preparing the daily yesterday/today Telegram briefing."""

from briefing.schemas import BriefInput, BriefOutput


class DailyBriefGenerator:
    """Coordinate narrative, validation and factual fallback without sending it."""

    def generate(self, brief_input: BriefInput) -> BriefOutput:
        """Use prepared context; validate output and limits, never mutate portfolio.

        Future implementation delegates interpretation to LLMAnalystService and
        returns a deterministic fallback on unavailable or invalid LLM output.
        Persistence, scheduling and Telegram delivery remain outside this method.
        """
        raise NotImplementedError("Daily briefing generation is not implemented")
