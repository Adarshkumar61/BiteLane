import re
from dataclasses import dataclass
from typing import Optional
from urllib.parse import quote

import httpx


_RAZORPAY_API_BASE = "https://api.razorpay.com/v1"
_REQUEST_TIMEOUT = httpx.Timeout(10.0, connect=3.0)


class RazorpayRequestRejected(Exception):
    """The provider definitively rejected a request."""


class RazorpayOutcomeUnknown(Exception):
    """The request may have reached the provider, but its result is unknown."""


class RazorpayResourceNotFound(Exception):
    """The requested provider resource does not exist."""


class RazorpayRefundMismatch(RazorpayOutcomeUnknown):
    """The provider returned refund details that do not match the request."""


@dataclass(frozen=True)
class RazorpayOrder:
    id: str
    amount: int
    currency: str
    receipt: str


@dataclass(frozen=True)
class RazorpayPayment:
    id: str
    order_id: str
    amount: int
    currency: str
    status: str


@dataclass(frozen=True)
class RazorpayRefund:
    id: str
    payment_id: str
    amount: int
    currency: str
    status: str


_REFUND_ID_PATTERN = re.compile(r"rfnd_[A-Za-z0-9_]{1,123}\Z")
_PAYMENT_ID_PATTERN = re.compile(r"pay_[A-Za-z0-9_]{1,124}\Z")
_REFUND_STATUSES = {"created", "pending", "processed", "failed"}


class RazorpayClient:
    def __init__(
        self,
        key_id: str,
        key_secret: str,
        *,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self._client = httpx.Client(
            base_url=_RAZORPAY_API_BASE,
            auth=(key_id, key_secret),
            timeout=_REQUEST_TIMEOUT,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def create_order(
        self,
        *,
        amount_paise: int,
        receipt: str,
    ) -> RazorpayOrder:
        response = self._request(
            "POST",
            "orders",
            json={
                "amount": amount_paise,
                "currency": "INR",
                "receipt": receipt,
            },
            creation_request=True,
        )
        try:
            data = response.json()
        except ValueError as error:
            raise RazorpayOutcomeUnknown from error
        if not isinstance(data, dict):
            raise RazorpayOutcomeUnknown

        provider_order_id = data.get("id")
        amount = data.get("amount")
        currency = data.get("currency")
        response_receipt = data.get("receipt")
        if (
            not isinstance(provider_order_id, str)
            or not provider_order_id
            or len(provider_order_id) > 128
            or not isinstance(amount, int)
            or isinstance(amount, bool)
            or amount != amount_paise
            or currency != "INR"
            or response_receipt != receipt
        ):
            raise RazorpayOutcomeUnknown
        return RazorpayOrder(
            id=provider_order_id,
            amount=amount,
            currency=currency,
            receipt=response_receipt,
        )

    def fetch_payment(self, payment_id: str) -> RazorpayPayment:
        response = self._request("GET", f"payments/{quote(payment_id, safe='')}")
        try:
            data = response.json()
        except ValueError as error:
            raise RazorpayOutcomeUnknown from error
        if not isinstance(data, dict):
            raise RazorpayOutcomeUnknown

        provider_payment_id = data.get("id")
        provider_order_id = data.get("order_id")
        amount = data.get("amount")
        currency = data.get("currency")
        payment_status = data.get("status")
        if (
            not isinstance(provider_payment_id, str)
            or not provider_payment_id
            or len(provider_payment_id) > 128
            or not isinstance(provider_order_id, str)
            or not provider_order_id
            or len(provider_order_id) > 128
            or not isinstance(amount, int)
            or isinstance(amount, bool)
            or amount < 0
            or not isinstance(currency, str)
            or len(currency) != 3
            or not isinstance(payment_status, str)
        ):
            raise RazorpayOutcomeUnknown
        return RazorpayPayment(
            id=provider_payment_id,
            order_id=provider_order_id,
            amount=amount,
            currency=currency,
            status=payment_status,
        )

    def create_refund(
        self,
        *,
        payment_id: str,
        amount_paise: int,
        idempotency_key: str,
    ) -> RazorpayRefund:
        if (
            _PAYMENT_ID_PATTERN.fullmatch(payment_id) is None
            or type(amount_paise) is not int
            or amount_paise <= 0
            or not idempotency_key
            or len(idempotency_key) > 128
        ):
            raise ValueError("Invalid refund request.")
        response = self._request(
            "POST",
            f"payments/{quote(payment_id, safe='')}/refund",
            json={"amount": amount_paise, "currency": "INR"},
            headers={"X-Refund-Idempotency-Key": idempotency_key},
            creation_request=True,
            conflict_is_unknown=True,
        )
        try:
            data = response.json()
        except ValueError as error:
            raise RazorpayOutcomeUnknown from error
        if not isinstance(data, dict):
            raise RazorpayOutcomeUnknown

        refund_id = data.get("id")
        response_payment_id = data.get("payment_id")
        amount = data.get("amount")
        currency = data.get("currency")
        refund_status = data.get("status")
        if (
            not isinstance(refund_id, str)
            or _REFUND_ID_PATTERN.fullmatch(refund_id) is None
            or response_payment_id != payment_id
            or type(amount) is not int
            or amount != amount_paise
            or currency != "INR"
            or not isinstance(refund_status, str)
            or refund_status not in _REFUND_STATUSES
        ):
            raise RazorpayRefundMismatch
        return RazorpayRefund(
            id=refund_id,
            payment_id=response_payment_id,
            amount=amount,
            currency=currency,
            status=refund_status,
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: Optional[dict[str, object]] = None,
        headers: Optional[dict[str, str]] = None,
        creation_request: bool = False,
        conflict_is_unknown: bool = False,
    ) -> httpx.Response:
        try:
            response = self._client.request(
                method,
                path,
                json=json,
                headers=headers,
            )
        except (httpx.TimeoutException, httpx.NetworkError) as error:
            raise RazorpayOutcomeUnknown from error

        if response.status_code == 409 and conflict_is_unknown:
            raise RazorpayOutcomeUnknown
        if response.status_code == 404:
            raise RazorpayResourceNotFound
        if response.status_code in {408, 429} or response.status_code >= 500:
            raise RazorpayOutcomeUnknown
        if response.is_error:
            if creation_request:
                raise RazorpayRequestRejected
            raise RazorpayResourceNotFound
        return response
