"""Razorpay sandbox only. Never credits collector earnings or real payment documents."""
import hashlib
import hmac
import os
import threading
import uuid

import firebase_admin
from firebase_admin import auth, credentials, firestore
from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
import requests

router = APIRouter(prefix="/payments/test", tags=["Razorpay test only"])
bearer = HTTPBearer(auto_error=False)
init_lock = threading.Lock()
AMOUNT = 100  # INR 1.00, sandbox only; not a real lot quotation
COLLECTION = "razorpay_test_orders"


def test_keys():
    key = os.environ.get("RAZORPAY_KEY_ID", "")
    secret = os.environ.get("RAZORPAY_KEY_SECRET", "")
    if not key.startswith("rzp_test_") or not secret:
        raise HTTPException(503, "Test payment configuration missing or not a test key.")
    return key, secret


def firebase_app():
    with init_lock:
        try:
            return firebase_admin.get_app("recyconnect-payment-test")
        except ValueError:
            try:
                if not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
                    raise ValueError("Missing credentials path")
                return firebase_admin.initialize_app(credentials.ApplicationDefault(), name="recyconnect-payment-test")
            except Exception:
                raise HTTPException(503, "Firebase test payment backend is not configured.")


def test_user(token: HTTPAuthorizationCredentials | None = Depends(bearer)):
    allowed_uid = os.environ.get("PAYMENT_TEST_UID", "").strip()
    if not allowed_uid:
        raise HTTPException(503, "Payment tester is not configured.")
    if not token or token.scheme.lower() != "bearer":
        raise HTTPException(401, "Sign in to test payments.")
    app = firebase_app()
    try:
        uid = auth.verify_id_token(token.credentials, app=app, check_revoked=True)["uid"]
    except Exception:
        raise HTTPException(401, "Invalid or expired login.")
    if uid != allowed_uid:
        raise HTTPException(403, "This account is not an authorized payment tester.")
    return uid


def razorpay(method, path, body=None):
    key, secret = test_keys()
    try:
        response = requests.request(method, "https://api.razorpay.com/v1/" + path,
                                    auth=(key, secret), json=body, timeout=(5, 20))
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError):
        raise HTTPException(502, "Razorpay test API temporarily unavailable; check dashboard before retrying.")


def database():
    return firestore.client(app=firebase_app())


def valid_signature(secret, order_id, payment_id, signature):
    expected = hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def is_captured(payment, order_id, amount):
    return (payment.get("order_id") == order_id and payment.get("amount") == amount
            and payment.get("currency") == "INR" and payment.get("status") == "captured"
            and payment.get("captured") is True and payment.get("amount_refunded", 0) == 0)


class CreateOrder(BaseModel):
    lot_id: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_-]+$")


class VerifyOrder(BaseModel):
    order_id: str = Field(pattern=r"^order_[A-Za-z0-9]+$", max_length=100)
    payment_id: str = Field(pattern=r"^pay_[A-Za-z0-9]+$", max_length=100)
    signature: str = Field(pattern=r"^[a-fA-F0-9]{64}$")


def owned_order(order_id, uid):
    ref = database().collection(COLLECTION).document(order_id)
    doc = ref.get()
    data = doc.to_dict() if doc.exists else None
    if not data or data.get("uid") != uid or data.get("mode") != "test":
        raise HTTPException(404, "Test order not found.")
    return ref, data


def save_verified(ref, payment):
    ref.update({"status": "test_verified", "payment_id": payment["id"],
                "verified_at": firestore.SERVER_TIMESTAMP})
    return {"status": "test_verified", "payment_id": payment["id"], "mode": "test"}


@router.post("/orders")
def create_order(body: CreateOrder, uid: str = Depends(test_user)):
    key, _ = test_keys()
    db = database()
    lot = db.collection("lots").document(body.lot_id).get()
    data = lot.to_dict() if lot.exists else None
    if not data or data.get("userId") != uid:
        raise HTTPException(404, "Your lot was not found. Sync it first.")
    order = razorpay("POST", "orders", {"amount": AMOUNT, "currency": "INR",
        "receipt": "rc-test-" + uuid.uuid4().hex[:24], "partial_payment": False})
    if order.get("amount") != AMOUNT or order.get("currency") != "INR" or not order.get("id"):
        raise HTTPException(502, "Unexpected test order response.")
    db.collection(COLLECTION).document(order["id"]).create({
        "uid": uid, "lot_id": body.lot_id, "mode": "test", "amount": AMOUNT,
        "currency": "INR", "status": "test_pending", "created_at": firestore.SERVER_TIMESTAMP,
    })
    return {"order_id": order["id"], "key_id": key, "amount": AMOUNT, "currency": "INR", "mode": "test"}


@router.post("/verify")
def verify_order(body: VerifyOrder, uid: str = Depends(test_user)):
    _, secret = test_keys()
    ref, data = owned_order(body.order_id, uid)
    if not valid_signature(secret, body.order_id, body.payment_id, body.signature):
        raise HTTPException(400, "Invalid payment signature.")
    payment = razorpay("GET", "payments/" + body.payment_id)
    if not is_captured(payment, body.order_id, data["amount"]):
        return {"status": "test_pending", "mode": "test"}
    return save_verified(ref, payment)


@router.get("/orders/{order_id}")
def reconcile_order(order_id: str, uid: str = Depends(test_user)):
    if not order_id.startswith("order_") or not order_id[6:].isalnum() or len(order_id) > 100:
        raise HTTPException(400, "Invalid order ID.")
    ref, data = owned_order(order_id, uid)
    payments = razorpay("GET", "orders/" + order_id + "/payments")
    for payment in payments.get("items", []):
        if is_captured(payment, order_id, data["amount"]):
            return save_verified(ref, payment)
    return {"status": "test_pending", "mode": "test"}
