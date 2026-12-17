from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from knowledge.models import SubjectCategory

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Explanation = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class GeneratedConcept(StrictModel):
    title: Title
    explanation: Explanation
    existing_id: UUID | None
    source_evidence: Explanation | None = Field(
        description='For text sources, a supporting source_passages ID such as passage_1. For prompt sources, null.')


class GeneratedTopic(StrictModel):
    title: Title
    description: Description
    existing_id: UUID | None
    concepts: list[GeneratedConcept] = Field(min_length=1, max_length=20)


class GeneratedSubject(StrictModel):
    title: Title
    category: SubjectCategory = Field(description="The broad discipline for this subject.")
    description: Description
    existing_id: UUID | None
    topics: list[GeneratedTopic] = Field(min_length=1, max_length=8)


class GeneratedKnowledge(StrictModel):
    title: Title
    subjects: list[GeneratedSubject] = Field(max_length=5)

    @model_validator(mode="after")
    def bounded_total(self):
        if sum(len(t.concepts) for s in self.subjects for t in s.topics) > 60:
            raise ValueError("Too many concepts")
        return self
