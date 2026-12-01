"""The tracker field drafter: one structured Pydantic AI call that adapts a template's fields to a new item.

I/O: the model provider, through the injected Model (tests pass a FunctionModel). The prompt and the checks are in
market/tracker_drafting.py.
"""

from collections.abc import Sequence

from pydantic_ai import Agent, ToolOutput, UsageLimits
from pydantic_ai.models import Model

from carousearch.agent.extraction import FieldSpec
from carousearch.market.tracker_drafting import FIELD_DRAFT_INSTRUCTIONS, DraftedFields, build_field_draft_prompt
from carousearch.market.tracker_spec import TrackerSpec

FIELD_DRAFTER_RETRIES = 1  # one retry covers an answer that fails validation, as agent/worker.py
FIELD_DRAFTER_REQUEST_LIMIT = 3


class FieldDrafter:
    def __init__(self, model: Model) -> None:
        self._agent = Agent(
            model,
            output_type=ToolOutput(DraftedFields, name="fields"),
            instructions=FIELD_DRAFT_INSTRUCTIONS,
            retries=FIELD_DRAFTER_RETRIES,
        )

    async def draft_fields(self, template: TrackerSpec, title: str, listing_titles: Sequence[str]) -> list[FieldSpec]:
        """The model's fields for the new tracker, unchecked (tracker_drafting.adapted_fields checks them)."""
        result = await self._agent.run(
            build_field_draft_prompt(template, title, listing_titles),
            usage_limits=UsageLimits(request_limit=FIELD_DRAFTER_REQUEST_LIMIT),
        )
        return result.output.fields
