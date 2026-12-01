"""The tracker field drafter's one model call, through a FunctionModel. No provider is reached."""

import asyncio

import pytest
from pydantic_ai import models
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from carousearch.agent.extraction import FieldSpec
from carousearch.market.field_drafter import FieldDrafter
from carousearch.market.tracker_drafting import FIELD_DRAFT_INSTRUCTIONS, build_field_draft_prompt

from tracker_examples import TEMPLATE, drafted_fields

models.ALLOW_MODEL_REQUESTS = False


class RecordingFieldModel:
    """A FunctionModel function that answers every call with `fields` and keeps every prompt and instruction."""

    def __init__(self, fields: list[dict]) -> None:
        self.fields = fields
        self.prompts: list[str] = []
        self.instructions: list[str | None] = []

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        request = messages[-1]
        assert isinstance(request, ModelRequest)
        self.prompts += [part.content for part in request.parts if isinstance(part, UserPromptPart)]
        self.instructions.append(request.instructions)
        return ModelResponse(parts=[ToolCallPart("fields", {"fields": self.fields})])


def draft(model: RecordingFieldModel) -> list[FieldSpec]:
    return asyncio.run(FieldDrafter(FunctionModel(model)).draft_fields(TEMPLATE, "Other item 2", ["Listing 1"]))


def test_the_drafted_fields_come_back_as_field_specs() -> None:
    fields = draft(RecordingFieldModel(drafted_fields()))

    assert fields == [FieldSpec.model_validate(field) for field in drafted_fields()]


def test_the_model_sees_the_prompt_and_the_instructions() -> None:
    model = RecordingFieldModel(drafted_fields())

    draft(model)

    assert model.prompts[0] == build_field_draft_prompt(TEMPLATE, "Other item 2", ["Listing 1"])
    assert model.instructions[0] == FIELD_DRAFT_INSTRUCTIONS.strip()


def test_an_invalid_field_after_the_retry_raises() -> None:
    no_values = {"name": "variant", "type": "enum", "enum_values": [], "hint": "No values."}
    model = RecordingFieldModel(drafted_fields(variant=no_values))

    with pytest.raises(UnexpectedModelBehavior):
        draft(model)

    assert len(model.instructions) == 2  # the first answer and its one retry
