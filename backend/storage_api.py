
import os
import re
import hashlib
from io import BytesIO

import requests
from PIL import Image, ImageOps
from firebase_admin import auth
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from fastapi.responses import Response
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from payment_test import firebase_app

router = APIRouter(prefix="/storage", tags=["Photo Storage"])

bearer = HTTPBearer(auto_error=False)

BUCKET = "e-waste-lots"
MAX_SIZE = 5 * 1024 * 1024


def current_user(
    token: HTTPAuthorizationCredentials = Depends(bearer)
):
    if not token:
        raise HTTPException(401, "Please login first.")

    app = firebase_app()

    try:
        decoded = auth.verify_id_token(
            token.credentials,
            app=app,
            check_revoked=True,
        )
        return decoded["uid"]

    except Exception as e:
     print(
        "Firebase Auth Error:",
        type(e).__name__,
        "| Code:",
        getattr(e, "code", None),
        flush=True,
    )
    raise HTTPException(401, "Invalid or expired login.")


def storage_config():
    url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_KEY", "")

    if not url or not key:
        raise HTTPException(503, "Storage is not configured.")

    return url, key


def object_path(uid, lot_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", lot_id):
        raise HTTPException(400, "Invalid lot ID.")

    owner = hashlib.sha256(uid.encode()).hexdigest()

    return f"{owner}/{lot_id}.jpg"


@router.post("/lots/{lot_id}/photo")
def upload_photo(
    lot_id: str,
    file: UploadFile = File(...),
    uid: str = Depends(current_user),
):
    path = object_path(uid, lot_id)
    url, key = storage_config()

    image_bytes = file.file.read(MAX_SIZE + 1)

    if not image_bytes:
        raise HTTPException(400, "Image is empty.")

    if len(image_bytes) > MAX_SIZE:
        raise HTTPException(413, "Image exceeds 5 MB.")

    try:
        with Image.open(BytesIO(image_bytes)) as source:
            if source.format not in ("JPEG", "PNG", "WEBP"):
                raise ValueError("Unsupported image format")

            if source.width * source.height > 25_000_000:
                raise ValueError("Image dimensions too large")

            image = ImageOps.exif_transpose(source).convert("RGB")
            image.thumbnail((2048, 2048))

            output = BytesIO()
            image.save(output, format="JPEG", quality=82)
            data = output.getvalue()

    except Exception:
        raise HTTPException(400, "Invalid or unsupported image.")

    if len(data) > MAX_SIZE:
        raise HTTPException(413, "Processed image exceeds 5 MB.")

    try:
        response = requests.post(
            f"{url}/storage/v1/object/{BUCKET}/{path}",
            headers={
                "apikey": key,
                "Content-Type": "image/jpeg",
                "x-upsert": "true",
            },
            data=data,
            timeout=(5, 45),
            allow_redirects=False,
        )

        if not 200 <= response.status_code < 300:
            print("Supabase upload error:", response.status_code, response.text.replace(key, "[REDACTED]")[:500], flush=True)
            raise HTTPException(502, "Photo upload failed.")

    except requests.RequestException:
        raise HTTPException(502, "Storage temporarily unavailable.")

    return {
        "success": True,
        "photoPath": path,
        "photoUrl": (
            "https://recyconnect-me23.onrender.com"
            f"/storage/lots/{lot_id}/photo"
        ),
    }


@router.get("/lots/{lot_id}/photo")
def download_photo(
    lot_id: str,
    uid: str = Depends(current_user),
):
    path = object_path(uid, lot_id)
    url, key = storage_config()

    try:
        response = requests.get(
            f"{url}/storage/v1/object/authenticated/{BUCKET}/{path}",
            headers={"apikey": key},
            timeout=(5, 30),
            allow_redirects=False,
        )

    except requests.RequestException:
        raise HTTPException(502, "Storage temporarily unavailable.")

    if response.status_code != 200:
        raise HTTPException(502, "Photo could not be retrieved.")

    return Response(
        content=response.content,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, no-store"},
    )
