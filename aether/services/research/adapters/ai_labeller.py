"""``Labeller`` over the shared AI layer: ``ai_step`` with the configured ``cheap`` tier (skip-and-report,
no client of its own). The answer carries the provider and its configured model."""
from aether import ai_client, ai_step
from aether.services.research.domain.earnings import LabelAnswer

STEP = "earnings_8k_label"


def _model(provider: str | None) -> str | None:
    try:
        return (ai_client.configured_providers().get(provider) or {}).get("model")
    except Exception:
        return None


class AiStepLabeller:
    def __init__(self, tier: str = "cheap", max_tokens: int = 200):
        self.tier = tier
        self.max_tokens = max_tokens

    def label(self, system: str, text: str) -> LabelAnswer:
        res = ai_step.run(STEP, system, text, tier=self.tier, max_tokens=self.max_tokens, temperature=0.0,
                          notify_on_skip=False)
        if res.text is None:
            return LabelAnswer(None, skipped=res.skipped)
        return LabelAnswer(res.text, provider=res.provider, model=_model(res.provider))
