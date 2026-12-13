from hashlib import pbkdf2_hmac
import secrets
import server.db as db
from server.config import TOKEN_LIFETIME
from fastapi import Header
from datetime import datetime, timezone
import time
from . import config

PBKDF2_ITERATIONS = 200_000

def hash_password(password):
    salt = secrets.token_bytes(16)
    dk = pbkdf2_hmac('sha256', password.encode('utf-8'), salt, PBKDF2_ITERATIONS) # creates a key of 32 bytes
    return (dk + salt).hex()

def verify_password(plain_password: str, stored_pass_hash: str) -> bool:
    if not isinstance(plain_password, str) or not isinstance(stored_pass_hash, str):
        return False

    try:
        raw = bytes.fromhex(stored_pass_hash)
    except ValueError:
        return False

    if len(raw) != 48:  # 32-byte SHA-256 derived key + 16-byte salt
        return False

    stored_dk, stored_salt = raw[:32], raw[32:]
    expected_dk = pbkdf2_hmac("sha256", plain_password.encode("utf-8"), stored_salt, PBKDF2_ITERATIONS)
    return secrets.compare_digest(expected_dk, stored_dk)

def authenticate_user(username, plain_password):
    user_info = db.get_user_info(username)
    if user_info is None:
        return None
    ver_res = verify_password(plain_password, user_info["pass_hash"])
    if not ver_res:
        return None
    return {"id": user_info["id"], "username": user_info["username"]}

def create_token(user_id):
    if not db.is_registered_user(user_id):
        return None
    token = secrets.token_hex(16)
    db.create_session(token,user_id)
    return token

def validate_token(token):
    if token is None or not token.strip():
        return None
    session_info = db.lookup_user(token.strip())
    if session_info is None:
        return None
    created_at = session_info["created_at"]
    dt = datetime.strptime(created_at, "%Y-%m-%d %H:%M:%S")
    dt = dt.replace(tzinfo=timezone.utc)
    epoch_seconds = int(dt.timestamp())
    if  (int(time.time()) - epoch_seconds) > TOKEN_LIFETIME:
        db.delete_session(token.strip())
        return None
    return {"id": session_info["id"], "username": session_info["username"]}


    
class AuthError(Exception):
    """Raised when a REST request lacks a valid Bearer session token."""
    def __init__(self, code: str = "unauthenticated", message: str = "Valid Bearer token required"):
        self.code = code
        self.message = message
        super().__init__(message)


def get_current_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization:
        raise AuthError("unauthenticated", "Missing Authorization header")

    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise AuthError("unauthenticated", "Authorization header must be 'Bearer <token>'")

    token = parts[1].strip()
    user = validate_token(token)
    if user is None:
        raise AuthError("unauthenticated", "Session token is invalid or expired")

    return user
# member 2:token lookup

# member 2: token lookup used by sync.py for both protocols
def user_for_token(token: str):
    return validate_token(token)