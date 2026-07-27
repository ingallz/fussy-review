from typing import List, Literal
from pydantic import BaseModel, Field

Severity = Literal["blocker", "warning", "nit"]


class InlineComment(BaseModel):
    """One review comment on a specific line of code."""
    model_config = {"populate_by_name": True}

    line_content: str = Field(alias="lineContent", description="The EXACT line from the diff including the leading '+' character")
    rule_id: str = Field(alias="ruleId", default="BEYOND", description="ID of the violated rule (e.g. C2, RS5, P7), or BEYOND for an issue no listed rule covers")
    severity: Severity = Field(default="warning", description="blocker = must fix before merge, warning = should fix, nit = optional polish")
    review_comment: str = Field(alias="reviewComment", description="GitHub Markdown explaining what is wrong and the concrete failure scenario. Do not restate the rule ID or severity.")


class AgentReviewResult(BaseModel):
    """Output from one review agent."""
    reviews: List[InlineComment] = Field(default_factory=list)
