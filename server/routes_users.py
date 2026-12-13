"""
Member 1 REST endpoint: GET /api/users for the contact list.
"""

from typing import Optional

from fastapi import APIRouter, Header
from fastapi.responses import JSONResponse

from server import db
from server.models import ErrorDetail, RestErrorResponse, UserSummary, UsersListResponse
from server.registry import registry

router = APIRouter()


def _authenticate_bearer(authorization: Optional[str]) -> Optional[dict]:
    """Extract Bearer token and look up the user (supports dev:<id> for local tests)."""
    if not authorization or not authorization.startswith("Bearer "):
        return None
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        return None

    if token.startswith("dev:"):
        try:
            uid = int(token.split(":", 1)[1])
            for u in db.list_users():
                if u["id"] == uid:
                    return u
        except ValueError:
            return None
        return None

    try:
        return db.lookup_user(token)
    except Exception:
        return None


@router.get("/api/users", response_model=UsersListResponse)
def get_users(authorization: Optional[str] = Header(default=None)):
    user = _authenticate_bearer(authorization)
    if user is None:
        err = RestErrorResponse(
            error=ErrorDetail(code="unauthenticated", message="Missing or invalid token")
        )
        return JSONResponse(status_code=401, content=err.model_dump())

    online_ids = registry.online_user_ids()
    users = [
        UserSummary(
            id=u["id"],
            username=u["username"],
            online=(u["id"] in online_ids),
        )
        for u in db.list_users()
    ]
    return UsersListResponse(users=users)
