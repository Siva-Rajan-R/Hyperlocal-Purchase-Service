import base64
import json
import os
import urllib.parse
from contextvars import ContextVar
from typing import Optional

import httpx
from fastapi import HTTPException, Request

current_user_ctx = ContextVar("current_user_ctx", default={})

ELIGIBLE_DELETE_ROLES = {"OWNER", "SUPER_ADMIN"}


def _decode_jwt_payload(token: str) -> dict:
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return {}
        padded = parts[1] + "=" * ((4 - len(parts[1]) % 4) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


async def verify_delete_eligibility(
    request: Request,
    shop_id: str,
    required_permission: str = "",
) -> str:
    """
    Extract user_id from X-User-Infos, x-user-id, or Bearer JWT sub and verify
    the user's shop role via ShopEmp Service allows deletion (OWNER or SUPER_ADMIN).
    """
    user_id: Optional[str] = None
    extracted_info: Optional[dict] = None

    raw_user_infos = request.headers.get("X-User-Infos") or request.headers.get("x-user-infos")
    if raw_user_infos:
        parsed = None
        for candidate in (raw_user_infos, urllib.parse.unquote(raw_user_infos)):
            try:
                loaded = json.loads(candidate)
                if isinstance(loaded, dict):
                    parsed = loaded
                    break
            except Exception:
                continue
        if parsed:
            extracted_info = parsed
            user_id = parsed.get("user_id") or parsed.get("id") or parsed.get("sub")

    if not user_id:
        header_user_id = request.headers.get("x-user-id")
        if header_user_id and header_user_id.strip():
            user_id = header_user_id.strip()

    if not user_id:
        auth_header = request.headers.get("Authorization") or request.headers.get("authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header.split(" ", 1)[1].strip()
            payload = _decode_jwt_payload(token)
            if payload:
                user_id = payload.get("sub") or payload.get("user_id") or payload.get("id")
                if not extracted_info:
                    extracted_info = {
                        "user_id": user_id,
                        "id": user_id,
                        "name": payload.get("name") or payload.get("entity_name") or "",
                        "email": payload.get("email") or "",
                        "role": payload.get("role") or payload.get("entity_type") or "",
                    }

    if not user_id or not str(user_id).strip():
        raise HTTPException(
            status_code=401,
            detail="User authentication is required for deletion",
        )

    user_id = str(user_id).strip()
    shopemp_url = os.getenv("SHOPEMP_SERVICE_URL", "http://127.0.0.1:8001").strip().rstrip("/")
    role: Optional[str] = None

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{shopemp_url}/employees/internal/role/{shop_id}/{user_id}")
        if resp.status_code != 200:
            raise HTTPException(
                status_code=403,
                detail="You are not eligible to delete records in this shop",
            )
        role = resp.json().get("role")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status_code=403,
            detail="Unable to verify user permissions for deletion",
        )

    normalized_role = str(role).strip().upper() if role else ""
    if not normalized_role or normalized_role not in ELIGIBLE_DELETE_ROLES:
        perm_label = f" ({required_permission})" if required_permission else ""
        raise HTTPException(
            status_code=403,
            detail=f"Insufficient permissions{perm_label}. Only OWNER or SUPER_ADMIN can delete records.",
        )

    existing_ctx = current_user_ctx.get()
    if not isinstance(existing_ctx, dict) or not existing_ctx:
        ctx_data = dict(extracted_info) if isinstance(extracted_info, dict) else {"user_id": user_id}
        if not ctx_data.get("role"):
            ctx_data["role"] = normalized_role
        current_user_ctx.set(ctx_data)
    elif not existing_ctx.get("role"):
        updated_ctx = dict(existing_ctx)
        updated_ctx["role"] = normalized_role
        current_user_ctx.set(updated_ctx)

    return user_id


def get_activity_log_user_info(custom_user_info: Optional[dict] = None) -> dict:
    user_info = custom_user_info if (custom_user_info and isinstance(custom_user_info, dict)) else current_user_ctx.get()
    if not isinstance(user_info, dict):
        user_info = {}
    email = user_info.get("email", "")
    user_name = user_info.get("name") or user_info.get("user_name")
    
    if not user_name and email:
        user_name = email.split("@")[0]
        
    final_name = user_name or "System"
    role = user_info.get("role", "") or user_info.get("user_role", "")
    if not role and final_name != "System":
        role = "Owner"
    
    if email and final_name != email and f"- {email}" not in final_name:
        final_name = f"{final_name} - {email}"
        
    return {
        "user_name": final_name,
        "user_email": email,
        "user_role": role
    }
