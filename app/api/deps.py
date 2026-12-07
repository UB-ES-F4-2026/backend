"""Dependencies shared by the API routes."""
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.feature_flags import FlagConfig, current_config, is_enabled
from app.core.security import SESSION_COOKIE, hash_session_token
from app.database import get_db
from app.models.session import UserSession
from app.models.user import User

DbSession = Annotated[Session, Depends(get_db)]


def expired_session_exception() -> HTTPException:
    cookie_response = Response()
    cookie_response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing session",
        headers={"Set-Cookie": cookie_response.headers["set-cookie"]},
    )


def get_current_user(request: Request, db: DbSession) -> User:
    """Protect a route: validate the session cookie and renew its expiry.

    Acts as the authentication middleware for every route that depends on it;
    public routes (login, register, health, docs) simply do not.
    """
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or missing session",
    )
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise unauthorized

    now = datetime.now(UTC)
    session = db.scalar(
        select(UserSession).where(UserSession.token == hash_session_token(token))
    )
    if session is None:
        raise unauthorized

    if session.expires_at <= now:
        db.delete(session)
        db.commit()
        raise expired_session_exception()

    session.touch()
    db.commit()

    user = db.get(User, session.user_id)
    if user is None:
        raise unauthorized
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def get_optional_current_user(request: Request, db: DbSession) -> User | None:
    """Obté l'usuari de la cookie si és vàlida sense exigir autenticació."""
    token = request.cookies.get(SESSION_COOKIE)
    if token is None:
        return None

    now = datetime.now(UTC)
    session = db.scalar(
        select(UserSession).where(UserSession.token == hash_session_token(token))
    )
    if session is None or session.expires_at <= now:
        return None
    return db.get(User, session.user_id)


OptionalCurrentUser = Annotated[User | None, Depends(get_optional_current_user)]


def get_flag_config() -> FlagConfig:
    """Configuració de feature flags del procés; les proves la substitueixen amb `dependency_overrides`."""
    return current_config()


FlagConfigDep = Annotated[FlagConfig, Depends(get_flag_config)]


def require_flag(name: str):
    """Dependència que respon 404 mentre el flag està apagat per a qui fa la petició.

    Amagar un botó al frontend no protegeix res: la ruta comprova el mateix flag.
    """
    def dependency(user: OptionalCurrentUser, config: FlagConfigDep) -> None:
        if not is_enabled(name, user.id if user else None, config):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

    return Depends(dependency)
