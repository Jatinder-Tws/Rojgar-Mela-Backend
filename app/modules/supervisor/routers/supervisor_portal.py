"""
Supervisor Portal Router.
Base prefix: /supervisor
"""
from fastapi import APIRouter, Depends, File, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.dependencies import require_supervisor
from app.modules.super_admin.schemas.super_admin import (
    SuperAdminChangePasswordRequest,
    SuperAdminProfileUpdate,
)
from app.modules.super_admin.schemas.supervisor import (
    SupervisorItemOut,
    SupervisorLoginRequest,
    SupervisorLoginResponse,
)
from app.modules.supervisor.controllers.supervisor_portal_controller import (
    change_supervisor_password,
    supervisor_login,
    supervisor_me,
    update_supervisor_profile,
    upload_supervisor_profile_pic,
)
from app.shared.models.user import User

router = APIRouter(prefix="/supervisor", tags=["supervisor-portal"])


@router.post("/login", response_model=SupervisorLoginResponse)
async def api_supervisor_login(
    body: SupervisorLoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    return await supervisor_login(body=body, db=db, request=request)


@router.get("/me", response_model=SupervisorItemOut)
async def api_supervisor_me(
    current_user: User = Depends(require_supervisor),
    db: AsyncSession = Depends(get_db),
):
    return await supervisor_me(current_user=current_user, db=db)


@router.put("/profile", response_model=SupervisorItemOut)
async def api_update_supervisor_profile(
    body: SuperAdminProfileUpdate,
    current_user: User = Depends(require_supervisor),
    db: AsyncSession = Depends(get_db),
):
    return await update_supervisor_profile(current_user=current_user, body=body, db=db)


@router.put("/change-password", response_model=SupervisorItemOut)
async def api_change_supervisor_password(
    body: SuperAdminChangePasswordRequest,
    current_user: User = Depends(require_supervisor),
    db: AsyncSession = Depends(get_db),
):
    return await change_supervisor_password(current_user=current_user, body=body, db=db)


@router.post("/profile-pic", response_model=SupervisorItemOut)
async def api_upload_supervisor_profile_pic(
    file: UploadFile = File(...),
    current_user: User = Depends(require_supervisor),
    db: AsyncSession = Depends(get_db),
):
    return await upload_supervisor_profile_pic(file=file, current_user=current_user, db=db)
