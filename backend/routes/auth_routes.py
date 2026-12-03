"""
Auth Routes

POST /api/auth/register  register a distribution; the person registering becomes its admin (and is logged in)
POST /api/auth/login     log in with email and password
POST /api/auth/logout    log out
GET  /api/auth/me        who is logged in (401 when nobody)

Login is a random token in an HttpOnly cookie (SameSite=Lax): scripts on the page cannot read it, and another
website cannot make the browser send it with a POST.
"""

import asyncpg
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status

import config
from controllers.auth_controller import AuthController
from dependencies import get_current_user, get_db
from schemas.auth import LoginRequest, RegisterRequest, UserResponse
from utils.errors import EmailAlreadyRegistered, InvalidCredentials
from utils.helpers import request_id_from_header, safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

router = APIRouter(prefix="/api/auth", tags=["Auth"])


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=config.SESSION_COOKIE_NAME,
        value=token,
        max_age=config.SESSION_DAYS * 24 * 3600,
        httponly=True,
        samesite="lax",
        secure=config.SESSION_COOKIE_SECURE,
        path="/",
    )


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register(
    body: RegisterRequest,
    response: Response,
    conn: asyncpg.Connection = Depends(get_db),
    x_request_id: str | None = Header(default=None),
):
    """Registers a distribution and its admin, and logs the admin in."""
    request_id = request_id_from_header(x_request_id)
    try:
        user, token = await AuthController(request_id=request_id, conn=conn).register(body)
    except EmailAlreadyRegistered:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This email is already registered.") from None
    except Exception as e:
        logger.error("request_id: '%s' Error in POST /api/auth/register", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Registration failed. Please try again.") from None
    _set_session_cookie(response, token)
    return user


@router.post("/login", response_model=UserResponse)
async def login(
    body: LoginRequest,
    response: Response,
    conn: asyncpg.Connection = Depends(get_db),
    x_request_id: str | None = Header(default=None),
):
    """Logs in with email and password."""
    request_id = request_id_from_header(x_request_id)
    try:
        user, token = await AuthController(request_id=request_id, conn=conn).login(body)
    except InvalidCredentials:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Wrong email or password.") from None
    except Exception as e:
        logger.error("request_id: '%s' Error in POST /api/auth/login", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Login failed. Please try again.") from None
    _set_session_cookie(response, token)
    return user


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    conn: asyncpg.Connection = Depends(get_db),
    x_request_id: str | None = Header(default=None),
):
    """Logs out: the session is deleted on the server and the cookie is cleared."""
    request_id = request_id_from_header(x_request_id)
    try:
        await AuthController(request_id=request_id, conn=conn).logout(request.cookies.get(config.SESSION_COOKIE_NAME))
    except Exception as e:
        logger.error("request_id: '%s' Error in POST /api/auth/logout", request_id, exc_info=safe_exc_info(e))
        raise HTTPException(status_code=500, detail="Logout failed. Please try again.") from None
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.delete_cookie(config.SESSION_COOKIE_NAME, path="/")
    return response


@router.get("/me", response_model=UserResponse)
async def me(user: UserResponse = Depends(get_current_user)):
    """The logged-in person. The web app calls this when it opens, to know whether to show the login page."""
    return user
