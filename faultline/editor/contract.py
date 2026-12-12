from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class CodePatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    plain_explanation: Annotated[str, StringConstraints(min_length=1, max_length=700)]
    target_file: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    start_line: Annotated[int, Field(ge=1)]
    end_line: Annotated[int, Field(ge=1)]
    replacement_lines: Annotated[list[Annotated[str, StringConstraints(max_length=2000)]], Field(max_length=25)]
    confidence: Literal["low", "medium", "high"]
