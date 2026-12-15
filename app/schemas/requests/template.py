
"""Message template request schemas."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

TemplateChannel = Literal["whatsapp"]

VariableMode = Literal["dynamic", "custom"]

VariableSource = Literal[
    "worker.full_name",
    "project.name",
    "department.name",
    "work_item.title",
    "work_item.priority",
    "work_item.status",
    "work_item.due_at",
]

_VARIABLE_NAME = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


class TemplateVariableConfig(BaseModel):
    """Configuration for one template variable."""

    mode: VariableMode = "dynamic"
    source: VariableSource | None = None
    custom_value: str | None = None

    @model_validator(mode="after")
    def validate_configuration(self) -> TemplateVariableConfig:
        if self.mode == "dynamic" and self.source is None:
            raise ValueError("Dynamic variables require a source")

        if self.mode == "custom" and self.custom_value is None:
            raise ValueError("Custom variables require a custom value")

        return self


class TemplateCreateRequest(BaseModel):
    """Create a project-scoped message template."""

    name: str = Field(min_length=1, max_length=255)
    channel: TemplateChannel = "whatsapp"
    body: str = Field(min_length=1, max_length=10000)
    variable_schema: dict[str, TemplateVariableConfig] = Field(default_factory=dict)
    provider_template_name: str | None = Field(None, min_length=1, max_length=512)
    provider_template_language: str | None = Field(None, min_length=2, max_length=32)

    @field_validator("variable_schema")
    @classmethod
    def validate_variable_names(
        cls,
        value: dict[str, TemplateVariableConfig],
    ) -> dict[str, TemplateVariableConfig]:
        invalid = sorted(name for name in value if not _VARIABLE_NAME.fullmatch(name))
        if invalid:
            raise ValueError(f"Invalid template variable name: {invalid[0]}")
        return value
    @model_validator(mode="after")
    def validate_provider_template_pair(self) -> TemplateCreateRequest:
        has_name = bool(self.provider_template_name)
        has_language = bool(self.provider_template_language)

        if has_name != has_language:
            raise ValueError(
            "Provider template name and language must be configured together"
            )

        return self


class TemplateUpdateRequest(BaseModel):
    """Partially update an active message template."""

    name: str | None = Field(None, min_length=1, max_length=255)
    channel: TemplateChannel | None = None
    body: str | None = Field(None, min_length=1, max_length=10000)
    variable_schema: dict[str, TemplateVariableConfig] | None = None
    provider_template_name: str | None = Field(None, min_length=1, max_length=512)
    provider_template_language: str | None = Field(None, min_length=2, max_length=32)

    @field_validator("variable_schema")
    @classmethod
    def validate_variable_names(
        cls,
        value: dict[str, TemplateVariableConfig] | None,
    ) -> dict[str, TemplateVariableConfig] | None:
        if value is None:
            return value

        invalid = sorted(name for name in value if not _VARIABLE_NAME.fullmatch(name))
        if invalid:
            raise ValueError(f"Invalid template variable name: {invalid[0]}")

        return value

    @model_validator(mode="after")
    def validate_provider_template_pair(self) -> TemplateUpdateRequest:
        has_name = bool(self.provider_template_name)
        has_language = bool(self.provider_template_language)

        if has_name != has_language:
            raise ValueError(
                "Provider template name and language must be configured together"
            )

        return self


__all__ = [
    "TemplateChannel",
    "VariableMode",
    "VariableSource",
    "TemplateVariableConfig",
    "TemplateCreateRequest",
    "TemplateUpdateRequest",
]
