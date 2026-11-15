from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from models import (
    Instrument, Portfolio, PortfolioLedgerEvent, PriceHistory, WatchedInstrument,
)
from services.fx_reports import (
    currency_exposure, fx_impact, ledger_weekly_results, weekly_results,
)


T0 = datetime(2026, 10, 20)
T1 = datetime(2026, 10, 23)


def quote(db, symbol, price, currency, timestamp, fetched_at=None):
    db.add(PriceHistory(
        symbol=symbol, price=Decimal(price), currency=currency,
        timestamp=timestamp, fetched_at=fetched_at or timestamp, source="test",
    ))


def holding(db, currency="USD", economic=None):
    db.add(Instrument(
        symbol="TEST", name="Test", asset_type="ETF", currency=currency,
        nominal_currency=currency, economic_currency=economic,
    ))
    db.add(PortfolioLedgerEvent(
        event_type="BUY", symbol="TEST", broker="TEST", account_type="STANDARD",
        quantity=2, unit_price=100, currency=currency,
        fx_rate_to_base=Decimal("1") if currency == "PLN" else Decimal("4"),
        occurred_at=T0,
    ))
    db.add(Portfolio(
        symbol="TEST", quantity=2, avg_purchase_price=100, currency=currency,
    ))


def test_impact_decomposition_and_no_future_fx(db):
    holding(db)
    quote(db, "TEST", "100", "USD", T0)
    quote(db, "TEST", "110", "USD", T1)
    quote(db, "USD/PLN", "4", "PLN", T0)
    quote(db, "USD/PLN", "5", "PLN", T1)
    quote(db, "USD/PLN", "99", "PLN", datetime(2026, 10, 24))
    db.commit()

    result = fx_impact(db)

    assert result.period == {"from": T0, "to": T1}
    assert result.total.price_effect == Decimal(80)
    assert result.total.fx_effect == Decimal(220)
    assert result.total.total_change == Decimal(300)
    assert result.total.price_effect + result.total.fx_effect == result.total.total_change
    assert result.positions[0].currency == "USD"
    assert result.period_fx_rates[0].start_rate == Decimal(4)
    assert result.period_fx_rates[0].end_rate == Decimal(5)
    assert result.period_fx_rates[0].change_percent == Decimal(25)


def test_impact_header_ignores_fx_after_instrument_window(db):
    holding(db)
    quote(db, "TEST", "100", "USD", T0)
    quote(db, "TEST", "100", "USD", T1)
    quote(db, "USD/PLN", "4", "PLN", T0)
    quote(db, "USD/PLN", "4", "PLN", T1)
    next_day = T1 + timedelta(days=1)
    quote(db, "USD/PLN", "4.001", "PLN", next_day)
    db.commit()

    result = fx_impact(db)

    assert result.period == {"from": T0, "to": T1}
    assert result.total.price_effect == Decimal(0)
    assert result.total.fx_effect == Decimal(0)
    assert result.period_fx_rates[0].start_rate == Decimal(4)
    assert result.period_fx_rates[0].end_rate == Decimal(4)
    assert result.period_fx_rates[0].change_percent == Decimal(0)
    assert result.daily_fx_rates[0].latest_date == next_day.date()


def test_impact_header_matches_carried_friday_rates_on_monday(db):
    holding(db)
    thursday = datetime(2026, 10, 29)
    friday = datetime(2026, 10, 30)
    monday = datetime(2026, 11, 2)
    quote(db, "TEST", "100", "USD", friday)
    quote(db, "TEST", "110", "USD", monday)
    quote(db, "USD/PLN", "4", "PLN", thursday)
    quote(db, "USD/PLN", "4.001", "PLN", friday)
    db.commit()

    result = fx_impact(db)

    assert result.total.fx_effect == Decimal(0)
    assert result.daily_fx_rates[0].change_percent == Decimal("0.025")
    rate, = result.period_fx_rates
    assert rate.start_rate == rate.end_rate == Decimal("4.001")
    assert rate.change_percent == Decimal(0)


def test_impact_preserves_small_fx_changes_in_report_window(db):
    holding(db)
    for timestamp, rate in ((T0, "4"), (T1, "4.001")):
        quote(db, "TEST", "100", "USD", timestamp)
        quote(db, "USD/PLN", rate, "PLN", timestamp)
    db.commit()

    result = fx_impact(db)

    assert result.total.fx_effect == Decimal("0.2")
    assert result.total.total_change == Decimal("0.2")
    assert result.period_fx_rates[0].change_percent == Decimal("0.025")


def test_economic_currency_converts_quote_not_relabels_it(db):
    holding(db, economic="JPY")
    for timestamp, price, usd, jpy in [
        (T0, "100", "4", ".02"), (T1, "110", "5", ".025"),
    ]:
        quote(db, "TEST", price, "USD", timestamp)
        quote(db, "USD/PLN", usd, "PLN", timestamp)
        quote(db, "JPY/PLN", jpy, "PLN", timestamp)
    db.commit()

    result = fx_impact(db)
    position = result.positions[0]
    assert position.currency == "JPY"
    assert not position.fallback_used
    assert position.value_start == Decimal(800)
    assert position.value_end == Decimal(1100)
    assert position.price_effect == Decimal(80)
    assert position.fx_effect == Decimal(220)
    exposure = currency_exposure(db)
    assert exposure.by_currency[0].currency == "JPY"
    assert exposure.by_currency[0].value == Decimal(1100)
    assert exposure.by_currency[0].share == Decimal(1)


def test_fallback_reports_missing_economic_pairs_and_registers_tracking(db):
    holding(db, economic="JPY")
    for timestamp in (T0, T1):
        quote(db, "TEST", "100", "USD", timestamp)
        quote(db, "USD/PLN", "4", "PLN", timestamp)
    db.commit()

    result = fx_impact(db)
    assert result.positions[0].currency == "USD"
    assert result.positions[0].fallback_used
    assert "JPY/PLN" in result.missing_fx_pairs
    assert "JPY/PLN" in result.auto_added_fx_pairs
    assert result.positions[0].unpriced_reasons
    assert fx_impact(db).auto_added_fx_pairs == []


def test_no_usd_intermediate_and_unpriced(db):
    holding(db, currency="JPY")
    for timestamp in (T0, T1):
        quote(db, "TEST", "100", "JPY", timestamp)
        quote(db, "JPY/USD", ".01", "USD", timestamp)
        quote(db, "USD/PLN", "4", "PLN", timestamp)
    db.commit()

    result = fx_impact(db)
    assert result.positions[0].status == "unpriced"
    assert result.total.value_end == 0
    assert result.unpriced_reasons[0]["symbol"] == "TEST"
    assert "JPY/PLN" in result.missing_fx_pairs


def test_eur_cross_including_inverse_pair(db):
    holding(db, currency="GBP")
    for timestamp in (T0, T1):
        quote(db, "TEST", "100", "GBP", timestamp)
        quote(db, "EUR/GBP", ".8", "GBP", timestamp)
        quote(db, "EUR/PLN", "4", "PLN", timestamp)
    db.commit()
    result = fx_impact(db)
    assert result.total.value_end == Decimal(1000)
    assert result.missing_fx_pairs == []
    assert result.period_fx_rates[0].start_rate == Decimal(5)
    assert result.period_fx_rates[0].end_rate == Decimal(5)
    assert result.period_fx_rates[0].change_percent == Decimal(0)


def test_exposure_needs_one_reading_and_pln_needs_no_fx(db):
    holding(db, currency="PLN")
    quote(db, "TEST", "100", "PLN", T1)
    db.commit()
    exposure = currency_exposure(db)
    assert exposure.total.value == Decimal(200)
    assert exposure.period == {"from": None, "to": T1}
    # avg_purchase_price=100, qty=2 → cost 200; mark 200 → flat result
    assert exposure.total.value_start == Decimal(200)
    assert exposure.total.total_change == Decimal(0)
    assert exposure.positions[0].value_start == Decimal(200)
    result = fx_impact(db)
    assert result.period["from"] is None
    assert result.positions[0].status == "unpriced"
    assert result.missing_fx_pairs == []


def test_exposure_portfolio_result_uses_cost_basis_not_previous_day(db):
    holding(db, currency="PLN")
    quote(db, "TEST", "100", "PLN", T0)
    quote(db, "TEST", "110", "PLN", T1)
    db.commit()

    result = currency_exposure(db)

    assert result.period == {"from": None, "to": T1}
    assert result.total.value == Decimal(220)
    # Cost is qty×avg (2×100), not the previous close (also 200 by coincidence).
    assert result.total.value_start == Decimal(200)
    assert result.total.total_change == Decimal(20)
    assert result.positions[0].value_start == Decimal(200)
    assert result.positions[0].total_change == Decimal(20)


def test_exposure_portfolio_result_converts_foreign_cost_at_valuation_fx(db):
    holding(db, currency="USD")
    quote(db, "TEST", "110", "USD", T1)
    quote(db, "USD/PLN", "4", "PLN", T1)
    db.commit()

    result = currency_exposure(db)

    # Mark: 2×110×4 = 880; cost: 2×100×4 = 800; wynik +80 (+10%).
    assert result.total.value == Decimal(880)
    assert result.total.value_start == Decimal(800)
    assert result.total.total_change == Decimal(80)


def test_report_boundaries_and_quote_selection_use_trade_day_not_fetch_time(db):
    holding(db, currency="PLN")
    fetched0 = datetime(2026, 10, 24, 18)
    fetched1 = datetime(2026, 10, 25, 18)
    # Newer fetch of an older trade day must not become the period end.
    quote(db, "TEST", "100", "PLN", T0, fetched1)
    quote(db, "TEST", "110", "PLN", T1, fetched0)
    db.commit()

    result = fx_impact(db)

    assert result.period == {"from": T0, "to": T1}
    assert result.positions[0].price_observations[0]["timestamp"] == T0
    assert result.positions[0].price_observations[0]["fetched_at"] == fetched1
    assert result.positions[0].price_observations[1]["timestamp"] == T1
    assert result.positions[0].price_observations[1]["fetched_at"] == fetched0
    assert result.total.value_start == Decimal(200)
    assert result.total.value_end == Decimal(220)


def test_reports_endpoints_read_positions_from_ledger(client, db):
    assert client.get("/portfolio-ledger/fx-impact").status_code == 200
    assert client.get("/portfolio-ledger/currency-exposure").json()["total"]["value"] == "0"
    assert client.get("/portfolio/results").json()["weeks"] == []
    assert client.get("/portfolio-ledger/results").json()["weeks"] == []
    db.add(PortfolioLedgerEvent(
        event_type="BUY", symbol="OLD", broker="TEST", account_type="STANDARD",
        quantity=3, unit_price=10, currency="PLN", fx_rate_to_base=1,
        occurred_at=T0,
    ))
    quote(db, "OLD", "10", "PLN", T0)
    quote(db, "OLD", "11", "PLN", T1)
    db.commit()
    impact = client.get("/portfolio-ledger/fx-impact").json()
    assert Decimal(impact["total"]["total_change"]) == 3
    assert Decimal(impact["total"]["fx_effect"]) == 0
    assert impact["positions"][0]["currency"] == "PLN"
    exposure = client.get("/portfolio-ledger/currency-exposure").json()
    assert Decimal(exposure["by_currency"][0]["share"]) == 1
    assert isinstance(client.get("/portfolio/results").json()["weeks"], list)


def test_weekly_results_last_20_iso_weeks_monday_start_newest_first(db):
    holding(db)
    # Week W43 2026: Mon 19.10 – Sun 25.10; prior Sunday 18.10; end Sunday 25.10
    as_of = date(2026, 10, 29)  # Thursday of W44
    current_monday = date(2026, 10, 26)
    for day, price, rate in [
        (date(2026, 10, 18), "100", "4"),
        (date(2026, 10, 25), "110", "5"),
    ]:
        quote(db, "TEST", price, "USD", datetime.combine(day, datetime.min.time()))
        quote(db, "USD/PLN", rate, "PLN", datetime.combine(day, datetime.min.time()))
    db.commit()

    result = weekly_results(db, weeks=20, as_of=as_of)

    # Weeks without boundary quotes are omitted (current W44 has no Sun end yet).
    assert [week.week_label for week in result.weeks] == ["W43"]
    assert [week.week_start for week in result.weeks] == [date(2026, 10, 19)]
    w43 = result.weeks[0]
    assert w43.status == "priced"
    assert w43.price_effect == Decimal(80)  # 2 * (110-100) * 4
    assert w43.fx_effect == Decimal(220)  # total 300 - price 80
    assert w43.fx_by_currency == {"USD": Decimal(220)}
    assert w43.total_change == Decimal(300)
    assert result.fx_currencies == ["USD"]
    assert current_monday not in {week.week_start for week in result.weeks}


def test_ledger_weekly_results_uses_open_quantity_and_ignores_dividends_and_fees(db, client):
    db.add(Instrument(
        symbol="TEST", name="Test", asset_type="ETF", currency="USD",
        nominal_currency="USD", economic_currency="USD",
    ))
    # Legacy portfolio quantities must not leak into the ledger report.
    db.add(Portfolio(
        symbol="TEST", quantity=100, avg_purchase_price=100, currency="USD",
    ))
    db.add_all([
        PortfolioLedgerEvent(
            event_type="BUY", symbol="TEST", broker="XTB", account_type="STANDARD",
            quantity=2, unit_price=100, currency="USD", fx_rate_to_base=4,
            occurred_at=datetime(2026, 10, 10),
        ),
        PortfolioLedgerEvent(
            event_type="SELL", symbol="TEST", broker="XTB", account_type="STANDARD",
            quantity=1, unit_price=105, currency="USD", fx_rate_to_base=4.5,
            occurred_at=datetime(2026, 10, 17),
        ),
        PortfolioLedgerEvent(
            event_type="DIVIDEND", symbol="TEST", broker="XTB", account_type="STANDARD",
            gross_amount=100, tax_amount=10, fx_fee_amount=5, fx_fee_currency="PLN",
            currency="USD", fx_rate_to_base=5,
            occurred_at=datetime(2026, 10, 20),
        ),
        PortfolioLedgerEvent(
            event_type="BUY", symbol="CLOSED", broker="XTB", account_type="STANDARD",
            quantity=1, unit_price=10, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2026, 10, 10),
        ),
        PortfolioLedgerEvent(
            event_type="SELL", symbol="CLOSED", broker="XTB", account_type="STANDARD",
            quantity=1, unit_price=10, currency="PLN", fx_rate_to_base=1,
            occurred_at=datetime(2026, 10, 17),
        ),
    ])
    as_of = date.today()
    current_monday = as_of - timedelta(days=as_of.weekday())
    week_start = current_monday - timedelta(weeks=1)
    for day, price, rate in [
        (week_start - timedelta(days=1), "100", "4"),
        (week_start + timedelta(days=6), "110", "5"),
    ]:
        stamp = datetime.combine(day, datetime.min.time())
        quote(db, "TEST", price, "USD", stamp)
        quote(db, "USD/PLN", rate, "PLN", stamp)
    db.commit()

    result = ledger_weekly_results(db, weeks=20, as_of=as_of)

    assert [week.week_label for week in result.weeks] == [
        f"W{week_start.isocalendar().week:02d}"
    ]
    week = result.weeks[0]
    assert week.status == "priced"
    assert week.price_effect == Decimal(40)
    assert week.fx_effect == Decimal(110)
    assert week.fx_by_currency == {"USD": Decimal(110)}
    assert week.total_change == Decimal(150)
    response = client.get("/portfolio-ledger/results")
    assert response.status_code == 200
    api_week = response.json()["weeks"][0]
    assert api_week["week_start"] == week_start.isoformat()
    assert Decimal(api_week["price_effect"]) == Decimal(40)
    assert Decimal(api_week["fx_effect"]) == Decimal(110)
    assert Decimal(api_week["total_change"]) == Decimal(150)


def test_ledger_weekly_report_has_lifetime_result_for_active_positions(db, client):
    as_of = date.today()
    db.add_all([
        Instrument(
            symbol="LONG", name="Long holding", asset_type="STOCK", currency="USD",
            nominal_currency="USD", economic_currency="USD",
        ),
        PortfolioLedgerEvent(
            event_type="BUY", symbol="LONG", broker="MBANK", account_type="STANDARD",
            quantity=10, unit_price=100, currency="USD", fx_rate_to_base=4,
            occurred_at=datetime.combine(as_of - timedelta(days=3650), datetime.min.time()),
        ),
    ])
    quote(db, "LONG", "150", "USD", datetime.combine(as_of, datetime.min.time()))
    quote(db, "USD/PLN", "5", "PLN", datetime.combine(as_of, datetime.min.time()))
    db.commit()

    report = ledger_weekly_results(db, as_of=as_of)

    assert report.weeks == []
    assert report.active_portfolio_total.complete is True
    assert report.active_portfolio_total.start == as_of - timedelta(days=3650)
    assert report.active_portfolio_total.price_effect == Decimal("2000.00")
    assert report.active_portfolio_total.fx_by_currency == {"USD": Decimal("1500.00")}
    assert report.active_portfolio_total.total_change == Decimal("3500.00")
    response = client.get("/portfolio-ledger/results")
    assert response.status_code == 200
    assert response.json()["active_portfolio_total"] == {
        "start": (as_of - timedelta(days=3650)).isoformat(),
        "price_effect": "2000.00", "fx_by_currency": {"USD": "1500.00"},
        "total_change": "3500.00", "complete": True, "missing_prices_or_fx": [],
        "dividends_net_base": "0.00",
    }


def test_active_dividends_are_net_lifetime_and_scoped_to_open_accounts(db, client):
    as_of = date.today()
    purchase_day = datetime.combine(as_of - timedelta(days=3650), datetime.min.time())
    dividend_day = purchase_day + timedelta(days=365)
    for symbol, broker, account, sold in [
        ("OPEN", "XTB", "STANDARD", 1),
        ("OPEN", "MBANK", "STANDARD", 2),
        ("OPEN", "XTB", "IKE", 2),
        ("CLOSED", "XTB", "STANDARD", 2),
    ]:
        db.add_all([
            PortfolioLedgerEvent(
                event_type="BUY", symbol=symbol, broker=broker, account_type=account,
                quantity=2, unit_price=10, currency="USD", fx_rate_to_base=4,
                occurred_at=purchase_day,
            ),
            PortfolioLedgerEvent(
                event_type="DIVIDEND", symbol=symbol, broker=broker, account_type=account,
                gross_amount=100, tax_amount=19, fee_amount=2,
                commission_currency="EUR", commission_fx_rate_to_base=5,
                fx_fee_amount=3, fx_fee_currency="PLN", fx_fee_rate_to_base=1,
                currency="USD", fx_rate_to_base=4,
                occurred_at=dividend_day,
            ),
            PortfolioLedgerEvent(
                event_type="SELL", symbol=symbol, broker=broker, account_type=account,
                quantity=sold, unit_price=10, currency="USD", fx_rate_to_base=4,
                occurred_at=dividend_day + timedelta(days=1),
            ),
        ])
    db.add(PortfolioLedgerEvent(
        event_type="DIVIDEND", symbol="OPEN", broker="XTB", account_type="STANDARD",
        gross_amount=999, currency="USD", fx_rate_to_base=4,
        occurred_at=datetime.combine(as_of + timedelta(days=1), datetime.min.time()),
    ))
    db.commit()

    # Missing current quotes must not hide dividends with recorded historical FX.
    report = ledger_weekly_results(db, as_of=as_of)
    assert report.active_portfolio_total.complete is False
    assert report.active_portfolio_total.dividends_net_base == Decimal("311.00")
    response = client.get("/portfolio-ledger/results")
    assert response.status_code == 200
    assert response.json()["active_portfolio_total"]["dividends_net_base"] == "311.00"

    quote(db, "OPEN", "10", "USD", datetime.combine(as_of, datetime.min.time()))
    quote(db, "USD/PLN", "4", "PLN", datetime.combine(as_of, datetime.min.time()))
    db.commit()
    total = ledger_weekly_results(db, as_of=as_of).active_portfolio_total
    assert total.complete is True
    assert total.total_change == Decimal("0.00")
    assert total.dividends_net_base == Decimal("311.00")


def test_active_total_keeps_purchase_basis_currency_when_economic_fx_is_missing(db):
    as_of = date.today()
    db.add_all([
        Instrument(
            symbol="XNKY.DE", name="Xtrackers Nikkei", asset_type="ETF",
            currency="EUR", nominal_currency="EUR", economic_currency="JPY",
        ),
        PortfolioLedgerEvent(
            event_type="BUY", symbol="XNKY.DE", broker="XTB", account_type="STANDARD",
            quantity=2, unit_price=100, currency="EUR", fx_rate_to_base=4,
            occurred_at=datetime.combine(as_of - timedelta(days=3650), datetime.min.time()),
        ),
    ])
    quote(db, "XNKY.DE", "110", "EUR", datetime.combine(as_of, datetime.min.time()))
    quote(db, "EUR/PLN", "5", "PLN", datetime.combine(as_of, datetime.min.time()))
    db.commit()

    total = ledger_weekly_results(db, as_of=as_of).active_portfolio_total

    assert total.complete is True
    assert total.missing_prices_or_fx == []
    assert total.start == as_of - timedelta(days=3650)
    assert total.price_effect == Decimal("80.00")
    assert total.fx_by_currency == {"EUR": Decimal("220.00")}
    assert total.total_change == Decimal("300.00")


def test_ledger_weekly_results_tracks_trades_during_the_week_without_counting_flows(db):
    db.add(Instrument(
        symbol="TEST", name="Test", asset_type="ETF", currency="USD",
        nominal_currency="USD", economic_currency="USD",
    ))
    as_of = date.today()
    current_monday = as_of - timedelta(days=as_of.weekday())
    week_start = current_monday - timedelta(weeks=1)
    db.add_all([
        PortfolioLedgerEvent(
            event_type="BUY", symbol="TEST", broker="XTB", account_type="STANDARD",
            quantity=2, unit_price=100, currency="USD", fx_rate_to_base=4,
            occurred_at=datetime.combine(week_start + timedelta(days=1), datetime.min.time()),
        ),
        PortfolioLedgerEvent(
            event_type="SELL", symbol="TEST", broker="XTB", account_type="STANDARD",
            quantity=1, unit_price=105, currency="USD", fx_rate_to_base=Decimal("4.5"),
            occurred_at=datetime.combine(week_start + timedelta(days=3), datetime.min.time()),
        ),
    ])
    for day, price, rate in [
        (week_start - timedelta(days=1), "100", "4"),
        (week_start + timedelta(days=6), "110", "5"),
    ]:
        stamp = datetime.combine(day, datetime.min.time())
        quote(db, "TEST", price, "USD", stamp)
        quote(db, "USD/PLN", rate, "PLN", stamp)
    db.commit()

    result = ledger_weekly_results(db, weeks=20, as_of=as_of)

    week = next(row for row in result.weeks if row.week_start == week_start)
    assert week.status == "priced"
    assert week.price_effect == Decimal("62.5")
    assert week.fx_effect == Decimal("160")
    assert week.fx_by_currency == {"USD": Decimal("160")}
    assert week.total_change == Decimal("222.5")


def test_weekly_results_fx_effect_split_per_currency(db):
    holding(db)
    db.add(Instrument(
        symbol="EURO", name="Euro", asset_type="ETF", currency="EUR",
        nominal_currency="EUR", economic_currency="EUR",
    ))
    db.add(Portfolio(
        symbol="EURO", quantity=1, avg_purchase_price=100, currency="EUR",
    ))
    as_of = date(2026, 10, 29)
    for day, usd_price, usd_rate, eur_price, eur_rate in [
        (date(2026, 10, 18), "100", "4", "100", "4"),
        (date(2026, 10, 25), "110", "5", "100", "5"),
    ]:
        stamp = datetime.combine(day, datetime.min.time())
        quote(db, "TEST", usd_price, "USD", stamp)
        quote(db, "USD/PLN", usd_rate, "PLN", stamp)
        quote(db, "EURO", eur_price, "EUR", stamp)
        quote(db, "EUR/PLN", eur_rate, "PLN", stamp)
    db.commit()

    result = weekly_results(db, weeks=20, as_of=as_of)

    w43 = result.weeks[0]
    assert result.fx_currencies == ["EUR", "USD"]
    # USD: price 80 + FX 220; EUR: price 0 + FX 100 (1 * 100 * (5-4))
    assert w43.fx_by_currency == {"EUR": Decimal(100), "USD": Decimal(220)}
    assert w43.fx_effect == Decimal(320)
    assert w43.price_effect == Decimal(80)
    assert w43.total_change == Decimal(400)


def test_duplicate_provider_timestamp_not_a_second_measurement(db):
    holding(db, currency="PLN")
    quote(db, "TEST", "10", "PLN", T1)
    db.add(PriceHistory(
        symbol="TEST", price=11, currency="PLN", timestamp=T1, fetched_at=T1,
        source="other",
    ))
    db.commit()
    assert fx_impact(db).positions[0].status == "unpriced"


def test_zero_fx_rejected_and_missing_price_explained(db):
    holding(db)
    quote(db, "USD/PLN", "0", "PLN", T0)
    db.commit()
    result = currency_exposure(db)
    assert result.positions[0].status == "unpriced"
    assert "price" in " ".join(result.positions[0].unpriced_reasons).lower()
    assert "USD/PLN" in result.missing_fx_pairs


def test_asof_carries_previous_position_price_without_future_values(db):
    holding(db, currency="PLN")
    db.add(PortfolioLedgerEvent(
        event_type="BUY", symbol="SECOND", broker="TEST", account_type="STANDARD",
        quantity=1, unit_price=1, currency="PLN", fx_rate_to_base=1,
        occurred_at=T0,
    ))
    db.add(Portfolio(symbol="SECOND", quantity=1, avg_purchase_price=1, currency="PLN"))
    quote(db, "TEST", "10", "PLN", T0)
    quote(db, "SECOND", "20", "PLN", T0)
    quote(db, "SECOND", "22", "PLN", T1)
    db.commit()
    result = fx_impact(db)
    assert result.total.value_start == 40
    assert result.total.value_end == 42
    assert result.positions[1].price_observations[0]["timestamp"] == T0


def test_economic_conversion_does_not_round_trip_base_value(db):
    holding(db, economic="JPY")
    for timestamp in (T0, T1):
        quote(db, "TEST", "100", "USD", timestamp)
        quote(db, "USD/PLN", "4", "PLN", timestamp)
        quote(db, "JPY/PLN", "3", "PLN", timestamp)
    db.commit()
    assert currency_exposure(db).total.value == Decimal(800)
    assert fx_impact(db).total.value_end == Decimal(800)


def test_missing_historical_rate_falls_back_for_entire_window(db):
    holding(db, economic="JPY")
    for timestamp in (T0, T1):
        quote(db, "TEST", "100", "USD", timestamp)
        quote(db, "USD/PLN", "4", "PLN", timestamp)
    quote(db, "JPY/PLN", ".025", "PLN", T1)
    db.commit()
    position = fx_impact(db).positions[0]
    assert position.status == "priced"
    assert position.currency == "USD"
    assert position.fallback_used
    assert any(T0.isoformat() in reason for reason in position.unpriced_reasons)


@pytest.mark.parametrize("latest,expected", [
    ("4.4", Decimal("10")), ("3.6", Decimal("-10")), ("4", Decimal("0")),
])
def test_daily_fx_uses_previous_quote_day_not_impact_fetch_window(db, latest, expected):
    holding(db)
    previous = datetime(2026, 10, 22)
    morning = datetime(2026, 10, 23, 8)
    evening = datetime(2026, 10, 23, 18)
    quote(db, "TEST", "100", "USD", previous)
    for fetched, price in ((morning, "100"), (evening, "110")):
        quote(db, "TEST", price, "USD", fetched)
    # Historical backfill is fetched after today's first observation.
    quote(db, "USD/PLN", "4", "PLN", previous, evening)
    quote(db, "USD/PLN", "9", "PLN", morning, morning)
    quote(db, "USD/PLN", latest, "PLN", evening, evening)
    db.commit()

    result = fx_impact(db)

    assert result.period == {"from": previous, "to": datetime(2026, 10, 23)}
    rate, = result.daily_fx_rates
    assert rate.pair == "USD/PLN"
    assert rate.latest_rate == Decimal(latest)
    assert rate.change_percent == expected
    assert rate.latest_date == evening.date()
    assert rate.previous_date == previous.date()
    assert rate.unavailable_reason is None


def test_daily_fx_active_currencies_are_deduplicated_and_include_watchlist(db):
    holding(db, economic="JPY")
    db.add_all([
        Portfolio(symbol="LEGACY", quantity=1, avg_purchase_price=1, currency="USD"),
        Instrument(symbol="WATCH", name="Watch", asset_type="ETF", currency="EUR"),
        WatchedInstrument(symbol="WATCH"),
        WatchedInstrument(symbol="TEST"),
        Instrument(symbol="INACTIVE", name="Inactive", asset_type="ETF", currency="CHF"),
        Instrument(symbol="CHF/PLN", name="CHF/PLN", asset_type="FOREX", currency="PLN"),
    ])
    quote(db, "CHF/PLN", "4", "PLN", T1)
    db.commit()

    rates = fx_impact(db).daily_fx_rates

    assert [rate.pair for rate in rates] == ["EUR/PLN", "JPY/PLN", "USD/PLN"]
    assert all(rate.latest_rate is None for rate in rates)
    assert all(rate.change_percent is None for rate in rates)
    assert all(rate.unavailable_reason == "missing_latest" for rate in rates)
    assert currency_exposure(db).daily_fx_rates == []


@pytest.mark.parametrize("previous", [None, "0", "-1"])
def test_daily_fx_missing_or_invalid_previous_is_not_zero_change(db, previous):
    holding(db)
    quote(db, "USD/PLN", "4.12345678", "PLN", T1)
    # An older day must not stand in for the missing/invalid previous day.
    quote(db, "USD/PLN", "4", "PLN", T0)
    if previous is not None:
        quote(db, "USD/PLN", previous, "PLN", datetime(2026, 10, 22))
    db.commit()

    rate, = fx_impact(db).daily_fx_rates

    assert rate.latest_rate == Decimal("4.12345678")
    assert rate.change_percent is None
    assert rate.unavailable_reason == "missing_previous"


def test_daily_fx_eur_cross_and_inverse_preserve_precision(db):
    holding(db, currency="GBP")
    for day, inverse in ((datetime(2026, 10, 22), ".8"), (T1, ".5")):
        quote(db, "EUR/GBP", inverse, "GBP", day)
        quote(db, "EUR/PLN", "4.12345678", "PLN", day)
    db.commit()

    rate, = fx_impact(db).daily_fx_rates

    assert rate.pair == "GBP/PLN"
    assert rate.latest_rate == Decimal("8.24691356")
    assert rate.change_percent == Decimal("60")


def test_daily_fx_cross_does_not_mix_quote_days_or_use_usd_bridge(db):
    holding(db, currency="GBP")
    quote(db, "GBP/EUR", "1.2", "EUR", T0)
    quote(db, "EUR/PLN", "4", "PLN", T1)
    quote(db, "GBP/USD", "1.3", "USD", T1)
    quote(db, "USD/PLN", "4", "PLN", T1)
    db.commit()

    rate, = fx_impact(db).daily_fx_rates

    assert rate.latest_rate is None
    assert rate.change_percent is None
    assert rate.unavailable_reason == "missing_latest"
    assert rate.latest_date is None
    assert rate.previous_date is None


@pytest.mark.parametrize("latest", ["0", "-1"])
def test_daily_fx_invalid_latest_is_unavailable(db, latest):
    holding(db)
    quote(db, "USD/PLN", "4", "PLN", datetime(2026, 10, 22))
    quote(db, "USD/PLN", latest, "PLN", T1)
    db.commit()

    rate, = fx_impact(db).daily_fx_rates

    assert rate.latest_rate is None
    assert rate.change_percent is None
    assert rate.unavailable_reason == "missing_latest"


def test_daily_fx_uses_trading_date_when_present(db):
    holding(db)
    quote(db, "USD/PLN", "4", "PLN", datetime(2026, 10, 22))
    quote(db, "USD/PLN", "4.4", "PLN", T1)
    db.flush()
    # Explicit trading dates take precedence over the provider timestamp.
    for row in db.query(PriceHistory).all():
        row.trading_date = row.timestamp.date()
        row.timestamp = datetime(2026, 10, 24, row.timestamp.day - 20)
    db.commit()

    rate, = fx_impact(db).daily_fx_rates

    assert rate.latest_date == T1.date()
    assert rate.change_percent == Decimal("10")


def test_daily_fx_includes_explicitly_active_pairs_without_catalog_only_pairs(db):
    holding(db, currency="EUR")
    db.add_all([
        Instrument(symbol="EUR/PLN", name="EUR/PLN", asset_type="FOREX", currency="PLN"),
        WatchedInstrument(symbol="EUR/PLN"),
        Instrument(symbol="GBP/EUR", name="GBP/EUR", asset_type="FOREX", currency="EUR"),
        WatchedInstrument(symbol="GBP/EUR"),
        Instrument(symbol="CHF/PLN", name="CHF/PLN", asset_type="FOREX", currency="PLN"),
    ])
    for day, rate in ((datetime(2026, 10, 22), "4"), (T1, "4.4")):
        quote(db, "EUR/PLN", rate, "PLN", day)
        quote(db, "GBP/EUR", "1.2", "EUR", day)
    db.commit()

    rates = fx_impact(db).daily_fx_rates

    assert [rate.pair for rate in rates] == ["EUR/PLN", "GBP/EUR"]
    assert rates[0].change_percent == Decimal("10")
    assert rates[1].latest_rate == Decimal("1.2")
    assert rates[1].change_percent == Decimal("0")


def test_fx_endpoint_exposes_optional_daily_rate_data(db, client):
    holding(db)
    quote(db, "USD/PLN", "4.12345678", "PLN", T1)
    db.commit()

    payload = client.get("/portfolio-ledger/fx-impact").json()
    rate, = payload["daily_fx_rates"]

    assert rate["latest_rate"] == "4.12345678"
    assert rate["change_percent"] is None
    assert payload["period_fx_rates"] == [{
        "pair": "USD/PLN", "start_rate": None, "end_rate": None,
        "change_percent": None,
    }]


def test_period_fx_missing_start_is_not_zero_change(db):
    holding(db)
    quote(db, "TEST", "100", "USD", T0)
    quote(db, "TEST", "100", "USD", T1)
    quote(db, "USD/PLN", "4.001", "PLN", T1)
    db.commit()

    rate, = fx_impact(db).period_fx_rates

    assert rate.start_rate is None
    assert rate.end_rate == Decimal("4.001")
    assert rate.change_percent is None
    assert currency_exposure(db).period_fx_rates == []
