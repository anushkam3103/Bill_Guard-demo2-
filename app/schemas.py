from pydantic import BaseModel, Field


# validate the owner email and optional approval note coming from the UI.
class ApprovalRequest(BaseModel):
    # make owner approval both a valid email-length check and a short audit note.
    owner_email: str = Field(min_length=3, max_length=254)
    note: str | None = Field(default=None, max_length=1000)


class ReviewerCommentRequest(BaseModel):
    reviewer_email: str = Field(min_length=3, max_length=254)
    comment: str = Field(min_length=1, max_length=2000)


# make sure a reply id is included before processing a reply.
class ReplyRequest(BaseModel):
    reply_id: str = Field(min_length=1)
