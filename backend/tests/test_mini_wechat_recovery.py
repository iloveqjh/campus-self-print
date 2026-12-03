"""Recover a lost Mini Program prepay response without starting a second charge."""

import sqlite3

import pytest

from backend.app.payments_gateway import GatewayError
from backend.tests.test_gateway import config, keys
from backend.tests.test_mini_wechat_payment import create_order, login, school_payment
from backend.tests.test_native_checkout import claim


def test_signed_unpaid_close_after_lost_create_response(school_payment):
    client, transport, _, device, database = school_payment
    owner = login(client, "alice")
    _, path = create_order(client, owner, device)
    transport.create_error = True
    unknown = client.post(path, headers=owner, json={"code": "alice_pay"}).json()
    assert unknown["status"] == "unknown" and unknown["can_close"]
    assert unknown["payment_parameters"] is None

    closed = client.post(path + "/close", headers=owner).json()
    assert closed["status"] == "closed" and closed["order_status"] == "cancelled"
    assert not closed["can_close"] and closed["payment_parameters"] is None
    assert client.post(path, headers=owner, json={"code": "alice_retry"}).json()["status"] == "closed"
    assert [method for method, _ in transport.calls] == ["POST", "GET", "POST"]
    assert transport.calls[-1][1].endswith("/close")
    assert claim(client, device) is None
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT status,prepay_id,transaction_id FROM native_payments").fetchone() == ("closed", None, None)


@pytest.mark.parametrize("openid,expected", [("openid_alice", "pending"), ("openid_bob", "review")])
def test_signed_unpaid_query_only_restores_existing_prepay_for_matching_payer(school_payment, openid, expected):
    client, transport, _, device, database = school_payment
    owner = login(client, "alice")
    _, path = create_order(client, owner, device)
    initial = client.post(path, headers=owner, json={"code": "alice_pay"}).json()
    assert initial["payment_parameters"] is not None

    def timeout():
        raise GatewayError("offline test lost the query response")

    transport.after_query = timeout
    assert client.post(path + "/reconcile", headers=owner).json()["status"] == "unknown"
    transport.after_query = None
    transport.query_result = transport.transaction("NOTPAY", payer={"openid": openid})
    with sqlite3.connect(database) as conn:
        conn.execute("UPDATE native_payments SET last_query_at=NULL")

    assert client.post(path + "/reconcile", headers=owner).json()["status"] == expected
    status = client.post(path, headers=owner, json={"code": "alice_retry"}).json()
    assert (status["payment_parameters"] is not None) == (expected == "pending")
    assert [method for method, _ in transport.calls] == ["POST", "GET", "GET"]
    assert claim(client, device) is None
