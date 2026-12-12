
from typing import Literal, Optional
from pydantic import BaseModel, Field
from server.config import MAX_MSG_ID_LEN


# =============================================================================
# SHARED ERROR CLASSES 
# =============================================================================

class ErrorDetail(BaseModel):
    """errors with their explanation"""
    code: str
    message: str


class RestErrorResponse(BaseModel):
    """REST error envelope: {"error": {"code": ..., "message": ...}}"""
    error: ErrorDetail


# =============================================================================
# MEMBER 1: Send, Ack, Deliver, WS Error, and GET /api/users
# =============================================================================

class SendMessage(BaseModel):
    """
    Client -> Server: send a new chat message.

    We didn't modify text AKA body (and we check MAX_MESSAGE_LEN in reliability.py
    so we can return the exact error
    'message_too_long' rather than a generic error).
    """
    type: Literal["send"] = "send"
    id: str = Field(..., min_length=1, max_length=MAX_MSG_ID_LEN)
    kind: Literal["dm", "group"]
    target: int = Field(..., ge=1)
    text: str
    ts: int  # Sender's timestamp in milliseconds


class AckMessage(BaseModel):
    """
    Server -> Client: confirms the server stored message id with
    global sequence number. If the client retries the same id, the
    server replies with the exact same seq.
    """
    type: Literal["ack"] = "ack"
    id: str
    seq: int


class DeliverMessage(BaseModel):
    """
    Server -> Client: delivers a stored message (either live or during replay)
    to a recipient or to the sender's other connected devices.
    """
    type: Literal["deliver"] = "deliver"
    seq: int
    id: str
    sender: int
    sender_name: str
    kind: Literal["dm", "group"]
    target: int
    text: str
    ts: int


class WsErrorMessage(BaseModel):
    """
    Server -> Client: reports a protocol or validation error over WebSocket
    (or SSE) without crashing the connection unless it was fatal
    """
    type: Literal["error"] = "error"
    code: str
    message: str
    ref_id: Optional[str] = None


class UserSummary(BaseModel):
    """One entry in the GET /api/users contact list"""
    id: int
    username: str
    online: bool


class UsersListResponse(BaseModel):
    """Response body for GET /api/users"""
    users: list[UserSummary]

# =============================================================================
# MEMBER 2: Sync & Protocol B models
# =============================================================================
# Member 2: add sync / SSE models here.


# =============================================================================
# MEMBER 3: Accounts, users, and groups REST models
# =============================================================================
class RegisterRequest(BaseModel):
    username: str
    password: str
class RegisterResponse(BaseModel):
    user_id: int
    username: str
class LoginRequest(BaseModel):
    username: str
    password: str
class LoginResponse(BaseModel):
    token: str
    user_id: int
    username: str
class UserSummary(BaseModel):
    id: int
    username: str
    online: bool
class UsersListResponse(BaseModel):
    users: list[UserSummary]
class CreateGroupRequest(BaseModel):
    name: str
    member_ids: list[int] = Field(default_factory=list)
class CreateGroupResponse(BaseModel):
    group_id: int
    name: str
    member_ids: list[int]
class GroupSummary(BaseModel):
    id: int
    name: str
    member_ids: list[int]
class GroupsListResponse(BaseModel):
    groups: list[GroupSummary]