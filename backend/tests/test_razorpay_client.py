import httpx
import pytest

from app.services.razorpay_client import RazorpayClient, RazorpayRefundMismatch


def test_create_refund_uses_documented_request_and_validates_response() -> None:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "id": "rfnd_test_123",
                "payment_id": "pay_test_123",
                "amount": 1000,
                "currency": "INR",
                "status": "processed",
            },
        )

    client = RazorpayClient(
        "test_key",
        "test_secret",
        transport=httpx.MockTransport(handle),
    )
    try:
        refund = client.create_refund(
            payment_id="pay_test_123",
            amount_paise=1000,
            idempotency_key="blref_test",
        )
    finally:
        client.close()

    assert refund.id == "rfnd_test_123"
    assert refund.payment_id == "pay_test_123"
    assert refund.amount == 1000
    assert refund.currency == "INR"
    assert refund.status == "processed"
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/payments/pay_test_123/refund"
    assert request.headers["X-Refund-Idempotency"] == "blref_test"
    assert "X-Refund-Idempotency-Key" not in request.headers
    assert request.content == b'{"amount":1000}'


@pytest.mark.parametrize(
    "response_data",
    [
        {
            "id": "invalid",
            "payment_id": "pay_test_123",
            "amount": 1000,
            "currency": "INR",
            "status": "processed",
        },
        {
            "id": "rfnd_test_123",
            "payment_id": "pay_other_123",
            "amount": 1000,
            "currency": "INR",
            "status": "processed",
        },
        {
            "id": "rfnd_test_123",
            "payment_id": "pay_test_123",
            "amount": 999,
            "currency": "INR",
            "status": "processed",
        },
        {
            "id": "rfnd_test_123",
            "payment_id": "pay_test_123",
            "amount": 1000,
            "currency": "USD",
            "status": "processed",
        },
        {
            "id": "rfnd_test_123",
            "payment_id": "pay_test_123",
            "amount": 1000,
            "currency": "INR",
            "status": "unknown",
        },
    ],
    ids=["refund-id", "payment-id", "amount", "currency", "status"],
)
def test_create_refund_rejects_mismatched_provider_response(
    response_data: dict[str, object],
) -> None:
    client = RazorpayClient(
        "test_key",
        "test_secret",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json=response_data)
        ),
    )
    try: 
        with pytest.raises(RazorpayRefundMismatch):
            client.create_refund(
                payment_id="pay_test_123",
                amount_paise=1000,
                idempotency_key="blref_test",
            )
    finally:
        client.close()
