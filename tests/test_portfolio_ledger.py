from fastapi.testclient import TestClient


def event(**overrides: object) -> dict[str, object]:
    return {
        "event_type": "BUY",
        "symbol": "VWCE",
        "quantity": "10",
        "unit_price": "100",
        "currency": "PLN",
        "occurred_at": "2024-01-02T10:00:00Z",
        **overrides,
    }


def post_event(client: TestClient, **overrides: object):
    return client.post("/portfolio-ledger/events", json=event(**overrides))


def test_ledger_keeps_legacy_portfolio_unchanged_and_calculates_fifo(client):
    legacy = client.post(
        "/portfolio",
        json={
            "symbol": "VWCE", "quantity": "2", "avg_purchase_price": "90",
            "currency": "PLN",
        },
    ).json()

    bought = post_event(
        client, fee_amount="1", tax_amount="2",
    )
    sold = post_event(
        client,
        event_type="SELL",
        quantity="4",
        unit_price="150",
        fee_amount="0.5",
        tax_amount="1",
        occurred_at="2024-02-02T10:00:00Z",
    )
    dividend = post_event(
        client,
        event_type="DIVIDEND",
        quantity=None,
        unit_price=None,
        gross_amount="10",
        tax_amount="1",
        occurred_at="2024-03-02T10:00:00Z",
    )

    assert bought.status_code == sold.status_code == dividend.status_code == 201
    summary = client.get("/portfolio-ledger/summary").json()
    position = summary["positions"][0]
    assert position["quantity"] == "6.00000000"
    assert position["cost_basis_base"] == "601.80"
    assert position["realized_gain_base"] == "197.30"
    assert position["dividends_net_base"] == "9.00"
    assert position["fees_base"] == "1.50"
    assert position["taxes_base"] == "4.00"

    current_legacy = client.get("/portfolio/VWCE").json()
    assert current_legacy["id"] == legacy["id"]
    assert current_legacy["quantity"] == "2.0000"


def test_ledger_converts_costs_and_proceeds_using_recorded_fx(client):
    bought = post_event(
        client, currency="USD", fx_rate_to_base="4", fee_amount="1",
    )
    sold = post_event(
        client,
        event_type="SELL",
        quantity="5",
        unit_price="110",
        currency="USD",
        fx_rate_to_base="4",
        occurred_at="2024-02-02T10:00:00Z",
    )

    assert bought.status_code == sold.status_code == 201
    position = client.get("/portfolio-ledger/summary").json()["positions"][0]
    assert position["quantity"] == "5.00000000"
    assert position["cost_basis_base"] == "2002.00"
    assert position["realized_gain_base"] == "198.00"


def test_ledger_requires_fx_for_non_base_currency(client):
    response = post_event(client, currency="USD")

    assert response.status_code == 422
    assert "fx_rate_to_base is required" in response.json()["detail"]
    assert client.get("/portfolio-ledger/events").json()["total"] == 0


def test_ledger_rejects_oversell_without_persisting_event(client):
    post_event(client)
    response = post_event(
        client,
        event_type="SELL",
        quantity="11",
        unit_price="100",
        occurred_at="2024-02-02T10:00:00Z",
    )

    assert response.status_code == 409
    assert "oversells VWCE" in response.json()["detail"]
    assert client.get("/portfolio-ledger/events").json()["total"] == 1


def test_ledger_validates_event_shape_and_is_append_only(client):
    invalid = post_event(client, event_type="DIVIDEND")
    assert invalid.status_code == 422

    created = post_event(client)
    assert created.status_code == 201
    event_id = created.json()["id"]
    assert client.patch(f"/portfolio-ledger/events/{event_id}", json={}).status_code == 404
    assert client.delete(f"/portfolio-ledger/events/{event_id}").status_code == 404
