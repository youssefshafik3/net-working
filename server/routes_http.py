from fastapi import APIRouter, status, Depends
from fastapi.responses import JSONResponse
import server.db as db
import server.auth as auth
from server.registry import registry as reg
from server.config import MIN_USERNAME_LENGTH, MAX_USERNAME_LENGTH, MIN_PASS_LENGTH, MAX_PASS_LENGTH
from server.models import RegisterRequest, LoginRequest, CreateGroupRequest

router = APIRouter()

def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse (
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


@router.post("/api/register", status_code=status.HTTP_201_CREATED)
def register(body: RegisterRequest):
    stripped_username = body.username.strip()
    if (len(stripped_username) < MIN_USERNAME_LENGTH or len(stripped_username) > MAX_USERNAME_LENGTH):
        return error_response (
            status.HTTP_400_BAD_REQUEST,
            "invalid_input",
            f"Username must be between {MIN_USERNAME_LENGTH} and {MAX_USERNAME_LENGTH} characters",
        )
    if (len(body.password) < MIN_PASS_LENGTH or len(body.password) > MAX_PASS_LENGTH): # max length in config.py
        return error_response(
                status.HTTP_400_BAD_REQUEST,
                "invalid_input",
                f"Password must be between {MIN_PASS_LENGTH} and {MAX_PASS_LENGTH} characters",
        )    
    hashed_pass = auth.hash_password(body.password)
    user_id = db.create_user(stripped_username, hashed_pass)
    if (user_id is None):
        return error_response(
                    status.HTTP_409_CONFLICT,
                    "username_taken",
                    "That username already exists",
                )
    return {"user_id": user_id, "username": stripped_username}

@router.post("/api/login",status_code=status.HTTP_200_OK)
def login(body: LoginRequest):
    stripped_username = body.username.strip()
    if (len(stripped_username) < MIN_USERNAME_LENGTH or len(stripped_username) > MAX_USERNAME_LENGTH):
        return error_response (
            status.HTTP_400_BAD_REQUEST,
            "invalid_input",
            f"Username must be between {MIN_USERNAME_LENGTH} and {MAX_USERNAME_LENGTH} characters",
        )
    if (len(body.password) < MIN_PASS_LENGTH or len(body.password) > MAX_PASS_LENGTH): # max length in config.py
        return error_response (
                status.HTTP_400_BAD_REQUEST,
                "invalid_input",
                f"Password must be between {MIN_PASS_LENGTH} and {MAX_PASS_LENGTH} characters",
        )    
    user = auth.authenticate_user(stripped_username, body.password)
    if user is None:
        return error_response (
            status.HTTP_401_UNAUTHORIZED,
            "invalid_credentials",
            "Credentials entered are invalid"
        )
    token = auth.create_token(user["id"])
    return {"token": token, "user_id": user["id"], "username": user["username"]}
    
@router.get("/api/users", status_code=status.HTTP_200_OK)
def get_users(current_user: dict = Depends(auth.get_current_user)):
    raw_users = db.list_users()
    users = [
        {
            "id": user["id"],
            "username": user["username"],
            "online": reg.is_online(user["id"]),
        }
        for user in raw_users
    ]
    return {"users": users}

@router.post("/api/groups", status_code=status.HTTP_201_CREATED)
def create_group_route(body: CreateGroupRequest, current_user: dict = Depends(auth.get_current_user)):
    stripped_group_name = body.name.strip()
    if not stripped_group_name:
        return error_response (
            status.HTTP_400_BAD_REQUEST,
            "invalid_input",
            "Group name is invalid"
        )
    member_set = set(body.member_ids)
    member_set.add(current_user["id"])
    if len(member_set) < 3:
        return error_response (
            status.HTTP_400_BAD_REQUEST,
            "invalid_input",
            "Member count is less than three"
        )
    created_group = db.create_group(stripped_group_name,current_user["id"],body.member_ids)
    if created_group is None:
        return error_response (
                status.HTTP_404_NOT_FOUND,
                "user_not_found",
                "User does not exist"
        )

    return {
        "group_id" : created_group["group_id"],
        "name" : stripped_group_name,
        "member_ids" : created_group["member_ids"]
    }

@router.get("/api/groups", status_code = status.HTTP_200_OK)
def get_groups(current_user: dict = Depends(auth.get_current_user)):
    res_groups = db.show_groups(current_user["id"])
    return {"groups": res_groups}
