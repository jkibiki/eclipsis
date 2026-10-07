"""Provider-neutral contract for interpretation, Q&A and thesis comparison."""

from briefing.schemas import AnalystContext, AnalystResponse


class LLMAnalystService:
    """Interpret supplied facts without database access or state-changing tools."""

    def analyze(self, context: AnalystContext) -> AnalystResponse:
        """Return untrusted structured narrative for the requested analysis mode.

        Future adapters minimize prompt data, separate instructions from untrusted
        content and enforce timeouts/output schemas. Facts, exposure weights and
        relevance scores are supplied, never invented or calculated by the model.
        """
        raise NotImplementedError("LLM analysis is not implemented")
