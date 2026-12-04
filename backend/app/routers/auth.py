import logging
import time
import threading
from collections import defaultdict, deque
from datetime import timedelta
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func
from sqlalchemy.orm import Session
from ..database import get_db
from ..models import User, UserRole, utc_now
from ..schemas import UserCreate, UserResponse, Token, LoginRequest
from ..auth import hash_password, verify_password, create_access_token, get_current_user, get_optional_current_user
from ..config import settings

logger = logging.getLogger("routex.auth")

router = APIRouter(prefix="/auth", tags=["Authentication"])

# In-memory sliding-window brute-force limiter (failed attempts only)
_LOGIN_FAILURE_WINDOW_SEC = 60
_LOGIN_MAX_FAILURES = 10
_failed_login_attempts: dict[str, deque[float]] = defaultdict(deque)
_rate_limit_lock = threading.Lock()


def _prune_and_check_rate_limit(bucket_key: str) -> None:
    now = time.monotonic()
    with _rate_limit_lock:
        attempts = _failed_login_attempts[bucket_key]
        while attempts and (now - attempts[0]) > _LOGIN_FAILURE_WINDOW_SEC:
            attempts.popleft()
        if len(attempts) >= _LOGIN_MAX_FAILURES:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed login attempts. Please wait 60 seconds and try again.",
                headers={"Retry-After": str(_LOGIN_FAILURE_WINDOW_SEC)},
            )


def _record_login_failure(bucket_key: str) -> None:
    now = time.monotonic()
    with _rate_limit_lock:
        attempts = _failed_login_attempts[bucket_key]
        while attempts and (now - attempts[0]) > _LOGIN_FAILURE_WINDOW_SEC:
            attempts.popleft()
        attempts.append(now)


def _clear_login_failures(bucket_key: str) -> None:
    with _rate_limit_lock:
        _failed_login_attempts.pop(bucket_key, None)


def _authenticate_and_issue_token(
    email_raw: str,
    password_raw: str,
    request: Request,
    db: Session,
    flow_label: str,
) -> dict:
    email_clean = (email_raw or "").strip().lower()
    raw_password = password_raw or ""  # Passwords must not be modified by normalization
    client_host = request.client.host if request.client else "unknown"
    bucket_key = f"{client_host}:{email_clean}"

    _prune_and_check_rate_limit(bucket_key)

    user = db.query(User).filter(func.lower(User.email) == email_clean).first()
    user_exists = bool(user)
    password_valid = verify_password(raw_password, user.hashed_password) if user else False

    logger.info(f"{flow_label} attempt: email={email_clean} | user_exists={user_exists} | password_valid={password_valid}")

    if not user or not password_valid:
        _record_login_failure(bucket_key)
        logger.warning(f"{flow_label} rejected: invalid credentials for email={email_clean}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        logger.warning(f"{flow_label} rejected: inactive account for email={email_clean}")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Inactive user account")

    _clear_login_failures(bucket_key)
    access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = create_access_token(
        data={"sub": user.email, "role": user.role.value, "user_id": user.id},
        expires_delta=access_token_expires
    )
    logger.info(f"{flow_label} granted: email={email_clean} role={user.role.value}")
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": user
    }


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def register_user(
    user_in: UserCreate,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
):
    if user_in.role in (UserRole.OPERATOR, UserRole.ADMIN):
        if not current_user or current_user.role not in (UserRole.OPERATOR, UserRole.ADMIN):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Operator or Admin authorization is required to register privileged accounts"
            )

    email_clean = (user_in.email or "").strip().lower()
    existing = db.query(User).filter(func.lower(User.email) == email_clean).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A user with this email address already exists"
        )
    user = User(
        email=email_clean,
        hashed_password=hash_password(user_in.password),
        full_name=user_in.full_name,
        role=user_in.role,
        is_active=True,
        created_at=utc_now()
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    logger.info(f"User registered successfully: email={email_clean} role={user.role.value}")
    return user


@router.post("/login", response_model=Token)
def login_for_access_token(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    return _authenticate_and_issue_token(
        form_data.username, form_data.password, request, db, "OAuth2 form login"
    )


@router.post("/login/json", response_model=Token)
def login_json(
    request: Request,
    payload: LoginRequest,
    db: Session = Depends(get_db),
):
    return _authenticate_and_issue_token(
        payload.email, payload.password, request, db, "JSON login"
    )


@router.get("/me", response_model=UserResponse)
def read_current_user_profile(current_user: User = Depends(get_current_user)):
    return current_user
