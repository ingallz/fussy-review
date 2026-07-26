from typing import List, Literal
from pydantic import BaseModel, Field


class InlineComment(BaseModel):
    """One review comment on a specific line of code."""
    model_config = {"populate_by_name": True}

    line_content: str = Field(alias="lineContent", description="The EXACT line from the diff including the leading '+' character")
    review_comment: str = Field(alias="reviewComment", description="GitHub Markdown review comment explaining the issue")
    category: Literal["bug", "security", "performance", "style", "suggestion"] = Field(default="suggestion", description="One of: bug, security, performance, style, suggestion")


class AgentReviewResult(BaseModel):
    """Output from one review agent."""
    reviews: List[InlineComment] = Field(default_factory=list)
