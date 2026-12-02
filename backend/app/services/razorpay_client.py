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

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: Optional[dict[str, object]] = None,
        creation_request: bool = False,
    ) -> httpx.Response:
        try:
            response = self._client.request(method, path, json=json)
        except (httpx.TimeoutException, httpx.NetworkError) as error:
            raise RazorpayOutcomeUnknown from error

        if response.status_code == 404:
            raise RazorpayResourceNotFound
        if response.status_code in {408, 429} or response.status_code >= 500:
            raise RazorpayOutcomeUnknown
        if response.is_error:
            if creation_request:
                raise RazorpayRequestRejected
            raise RazorpayResourceNotFound
        return response
