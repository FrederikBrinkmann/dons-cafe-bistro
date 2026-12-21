"""Bestelltermine: Tage, Uhrzeiten im 24-Stunden-Raster, Vorlaufzeit; Browser und Server gleich."""
import json
import shutil
import subprocess
from datetime import date, datetime, timedelta

import pytest

from server.app import create_app
from server.routes import api
from server.services.slots import SlotError, SlotRules
from server.tests.test_einvoice import TestConfig, order_payload

JS_FILE = TestConfig.SITE_DIR / "assets" / "order-slots.js"
DAYTIME = {"ORDER_SLOT_START": "08:00", "ORDER_SLOT_END": "18:00", "ORDER_SLOT_STEP_MIN": 30}
WHOLE_DAY = {"ORDER_SLOT_START": "00:00", "ORDER_SLOT_END": "23:45", "ORDER_SLOT_STEP_MIN": 15}


def rules(**config) -> SlotRules:
    return SlotRules.from_config({"LEAD_TIME_HOURS": 48, **config})


@pytest.fixture
def app():
    api._recent.clear()
    return create_app(TestConfig)


def test_default_is_8_to_18_in_24h_format():
    times = rules().times()
    assert times == rules(**DAYTIME).times()
    assert (len(times), times[0], times[1], times[-1]) == (21, "08:00", "08:30", "18:00")
    assert "13:30" in times and not any("AM" in t or "PM" in t for t in times)


def test_whole_day_can_be_configured():
    times = rules(**WHOLE_DAY).times()
    assert (len(times), times[0], times[1], times[-1]) == (96, "00:00", "00:15", "23:45")


def test_window_includes_end_and_follows_step():
    times = rules(**DAYTIME).times()
    assert (len(times), times[0], times[-1]) == (21, "08:00", "18:00")
    assert "07:30" not in times and "18:30" not in times and "08:15" not in times
    assert rules(ORDER_SLOT_START="08:00", ORDER_SLOT_END="18:00", ORDER_SLOT_STEP_MIN=45).times()[-1] == "17:45"


@pytest.mark.parametrize("config", [{"ORDER_SLOT_START": "18:00", "ORDER_SLOT_END": "08:00"},
                                    {"ORDER_SLOT_START": "8 Uhr"}, {"ORDER_SLOT_END": "24:00"},
                                    {"ORDER_SLOT_STEP_MIN": 0}, {"ORDER_DAYS_SHOWN": 0},
                                    {"ORDER_DAYS_SHOWN": 60, "ORDER_MAX_DAYS_AHEAD": 30}])
def test_bad_config_is_refused(config):
    with pytest.raises(ValueError):
        rules(**config)

    class Broken(TestConfig):
        pass
    for key, value in config.items():
        setattr(Broken, key, value)
    with pytest.raises(ValueError):
        create_app(Broken)


def test_first_day_offers_only_times_after_lead_time():
    r = rules(**DAYTIME)
    now = datetime(2026, 12, 21, 14, 5)  # Montag
    assert r.times_for(date(2026, 12, 23), now)[:2] == ["14:30", "15:00"]
    assert r.times_for(date(2026, 12, 24), now)[0] == "08:00"
    assert r.bookable_days(now, 3) == [date(2026, 12, 23), date(2026, 12, 24), date(2026, 12, 25)]
    # Ohne Uhrzeit zählt die erste Uhrzeit des Tages: Am angebrochenen ersten Tag (08:00 läge
    # vor Ablauf der 48 Stunden) muss der Kunde eine Uhrzeit wählen und erfährt die früheste.
    with pytest.raises(SlotError, match="frühestens um 14:30 Uhr"):
        r.check("2026-12-23", "", now)
    assert r.check("2026-12-24", "", now) == datetime(2026, 12, 24, 8, 0)
    with pytest.raises(SlotError, match="48 Stunden"):
        r.check("2026-12-23", "14:00", now)
    with pytest.raises(SlotError, match="30-Minuten-Takt"):
        r.check("2026-12-23", "14:15", now)
    r.check("2026-12-23", "14:30", now)


def test_day_without_free_time_is_not_offered():
    r = rules(**DAYTIME)
    late = datetime(2026, 12, 21, 18, 1)
    assert r.bookable_days(late, 1) == [date(2026, 12, 24)]
    with pytest.raises(SlotError):
        r.check("2026-12-23", "", late)


def test_every_day_is_bookable_including_mondays_and_holidays():
    days = rules(**DAYTIME, ORDER_DAYS_SHOWN=60).bookable_days(datetime(2026, 12, 21, 9, 0))
    assert len(days) == 60
    assert all((b - a).days == 1 for a, b in zip(days, days[1:]))
    assert date(2026, 12, 28) in days and date(2027, 1, 1) in days  # Montag, Neujahr


@pytest.mark.parametrize("pickup_date,pickup_time", [
    ("2026-12-30", "10:07"), ("2026-12-30", "07:45"), ("2026-12-30", "18:15"), ("2026-12-30", "9:00"),
    ("2026-12-30", "10:00 PM"), ("2026-12-30", "25:00"), ("30.12.2026", "10:00"), ("2026-12-3", "10:00"),
    ("2027-02-30", "10:00"), ("", "10:00"), ("2027-12-23", "10:00")])
def test_invalid_dates_and_times_are_refused(pickup_date, pickup_time):
    with pytest.raises(SlotError):
        rules(**DAYTIME).check(pickup_date, pickup_time, datetime(2026, 12, 21, 9, 0))


def test_time_can_be_made_required():
    now = datetime(2026, 12, 21, 9, 0)
    rules().check("2026-12-30", "", now)
    with pytest.raises(SlotError, match="Uhrzeit"):
        rules(ORDER_TIME_REQUIRED=True).check("2026-12-30", "", now)


def test_order_slots_endpoint(app):
    response = app.test_client().get("/api/order-slots")
    data = response.get_json()
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    assert {key: data[key] for key in ("slot_start", "slot_end", "slot_step_min", "lead_hours",
                                       "time_required")} == {
        "slot_start": "08:00", "slot_end": "18:00", "slot_step_min": 30, "lead_hours": 48,
        "time_required": False}
    assert set(data) == {"now", "lead_hours", "slot_start", "slot_end", "slot_step_min", "time_required",
                         "days_shown", "max_days"}
    datetime.strptime(data["now"], "%Y-%m-%dT%H:%M")


def test_server_enforces_slots_on_orders(app):
    """Standard 08:00 bis 18:00 einschließlich im 30-Minuten-Raster: 07:30, 18:30 und 10:15 lehnt der Server ab."""
    client = app.test_client()
    day = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")
    for good in ("08:00", "18:00"):
        assert client.post("/api/orders", json=order_payload(pickup_date=day, pickup_time=good)).status_code == 201
    for bad in ("07:45", "18:15", "07:30", "18:30", "10:15", "07:00", "00:00", "23:45", "10:10", "10:00:00"):
        response = client.post("/api/orders", json=order_payload(pickup_date=day, pickup_time=bad))
        assert response.status_code == 400 and "Uhrzeit" in response.get_json()["error"]
    app.config["ORDER_TIME_REQUIRED"] = True
    assert client.post("/api/orders", json=order_payload(pickup_date=day, pickup_time="")).status_code == 400


# --- Browser-Logik (assets/order-slots.js) muss dasselbe ergeben wie der Server ---

JS_RUN = """(S, cases) => cases.map(c => {
  const cfg = Object.assign({}, S.DEFAULTS, c.cfg), now = S.parse(c.now);
  return {days: S.bookableDays(cfg, now, 8), first: S.timesFor(cfg, S.bookableDays(cfg, now, 1)[0], now),
          times: S.times(cfg), checks: c.checks.map(x => S.check(cfg, now, x[0], x[1]))};
})"""

CHECKS = [["2026-12-23", ""], ["2026-12-23", "14:15"], ["2026-12-23", "14:00"], ["2026-12-24", "18:00"],
          ["2026-12-24", "18:15"], ["2026-12-24", "10:07"], ["2026-12-24", "9:00"], ["2027-02-30", "10:00"],
          ["2026-12-3", ""], ["", ""], ["2027-12-21", "10:00"], ["2027-12-22", "10:00"], ["2026-12-28", ""]]
CASES = [
    {"cfg": DAYTIME, "now": "2026-12-21T14:05"},
    {"cfg": DAYTIME, "now": "2026-12-21T18:01"},
    {"cfg": {}, "now": "2026-12-21T23:50"},
    {"cfg": WHOLE_DAY, "now": "2026-12-21T23:50"},
    {"cfg": {"ORDER_SLOT_START": "10:30", "ORDER_SLOT_END": "17:00", "ORDER_SLOT_STEP_MIN": 30,
             "ORDER_TIME_REQUIRED": True, "LEAD_TIME_HOURS": 24}, "now": "2026-03-28T23:30"},
    {"cfg": {**WHOLE_DAY, "LEAD_TIME_HOURS": 0}, "now": "2026-10-25T02:30"},  # Zeitumstellung
]
JS_KEYS = {"ORDER_SLOT_START": "slot_start", "ORDER_SLOT_END": "slot_end", "ORDER_SLOT_STEP_MIN": "slot_step_min",
           "ORDER_TIME_REQUIRED": "time_required", "LEAD_TIME_HOURS": "lead_hours"}


def _python_results():
    out = []
    for case in CASES:
        r, now = rules(**case["cfg"]), datetime.strptime(case["now"], "%Y-%m-%dT%H:%M")
        checks = []
        for pickup_date, pickup_time in CHECKS:
            try:
                r.check(pickup_date, pickup_time, now)
                checks.append(None)
            except SlotError:
                checks.append("error")
        out.append({"days": [d.isoformat() for d in r.bookable_days(now, 8)],
                    "first": r.times_for(r.bookable_days(now, 1)[0], now), "times": r.times(), "checks": checks})
    return out


def _js_cases():
    return [{"cfg": {JS_KEYS[k]: v for k, v in c["cfg"].items()}, "now": c["now"], "checks": CHECKS} for c in CASES]


def _run_js():
    if shutil.which("node"):
        script = (f"const S=require({json.dumps(str(JS_FILE))});"
                  f"console.log(JSON.stringify(({JS_RUN})(S, {json.dumps(_js_cases())})));")
        return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        pytest.skip("weder node noch playwright vorhanden")
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.add_script_tag(path=str(JS_FILE))
            result = page.evaluate(f"cases => ({JS_RUN})(window.DonsSlots, cases)", _js_cases())
            browser.close()
            return result
    except Error as exc:
        pytest.skip(f"Chromium für playwright fehlt: {exc}")


def test_browser_logic_matches_server():
    js, py = _run_js(), _python_results()
    for got, want in zip(js, py):
        assert got["days"] == want["days"] and got["first"] == want["first"] and got["times"] == want["times"]
        assert [None if x is None else "error" for x in got["checks"]] == want["checks"]
