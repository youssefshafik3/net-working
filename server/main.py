from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from server.protocols import ws_json
from server import routes_users

import server.db as db
import server.auth as auth
import server.routes_http as routes_http
import server.metrics as metrics


BASE_DIR = Path(__file__).resolve().parent.parent
CLIENT_DIR = BASE_DIR / "client"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Initialize SQLite database and schema tables once when Uvicorn starts
    db.init_db()
    yield


app = FastAPI(title="Net-Working", lifespan=lifespan)

# =============================================================================
# Global Exception Handlers (Member 3: Contract Error Envelopes)
# =============================================================================

@app.exception_handler(auth.AuthError)
async def auth_error_handler(request: Request, exc: auth.AuthError):
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"error": {"code": exc.code, "message": exc.message}},
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={
            "error": {
                "code": "invalid_input",
                "message": "Request body is missing required fields or has invalid types",
            }
        },
    )


# =============================================================================
# Routers & Endpoints (Shared section: each member adds only their own line)
# =============================================================================

# Member 3: Accounts, users, and groups REST endpoints
app.include_router(routes_http.router)

# Member 1: Protocol A WebSocket (/ws) and GET /api/users
app.include_router(ws_json.router)
app.include_router(routes_users.router)

# Member 2: Protocol B SSE/HTTP router -> add here when ready
# Member 4 / Metrics: /api/stats router
app.include_router(metrics.router)


# =============================================================================
# Static Frontend Files (MUST stay last so it never hides /api or /ws routes)
# =============================================================================

if CLIENT_DIR.exists():
    app.mount("/", StaticFiles(directory=CLIENT_DIR, html=True), name="client")