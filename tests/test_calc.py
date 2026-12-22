from custom_components.btechnics_energie.calc import Tariffs, billing_peak, month_peaks, quarters_from_5min


def test_tarief_met_historiek():
    t = Tariffs([{"from": "2026-10-01", "price": 0.30}, {"from": "2000-01-01", "price": 0.36}])
    assert t.price("2026-09-30") == 0.36 and t.price("2026-10-01") == 0.30 and t.price("1999-01-01") == 0.36
    assert Tariffs([]).price("2026-01-01") is None


def test_kwartieren_enkel_volledig():
    q0 = 1790409600          # veelvoud van 900
    rows = {"voor": [(q0, 0.1), (q0 + 300, 0.2), (q0 + 600, 0.3), (q0 + 900, 0.5)],
            "achter": [(q0, 1.0), (q0 + 300, 1.0), (q0 + 600, 1.0)]}
    q = quarters_from_5min(rows, None)
    assert q == {q0: {"voor": 0.6, "achter": 3.0}}     # tweede kwartier onvolledig


def test_maandpiek_en_facturatiepiek():
    peaks = month_peaks([(1, "2026-08", 0.5), (2, "2026-09", 1.2), (3, "2026-09", 0.9)])
    assert peaks == {"2026-08": {"kw": 2.0, "ts": 1}, "2026-09": {"kw": 4.8, "ts": 2}}
    # augustus 2,0 kW telt als het minimum 2,5 kW
    assert billing_peak(["2026-08", "2026-09"], peaks) == 3.65
    assert billing_peak([], {}) is None


H, Q = 3600, 900


def _uur(ts, *kw):
    return {ts + i * Q: v for i, v in enumerate(kw)}


def test_onderbreking_verdeeld_over_de_ontbrekende_uren():
    from custom_components.btechnics_energie.calc import repair
    # 3 uur gegevens, 4 uur onbereikbaar, dan 1 uur met het hele inhaalverbruik (10 kWh); geen kwartieren bewaard
    raw = {0: 1.0, H: 1.0, 2 * H: 1.0, 7 * H: 10.0, 8 * H: 1.0}
    r = repair(raw, {}, set(), set())
    assert [r["hours"][i * H] for i in range(3, 8)] == [2.0] * 5
    assert r["hours_est"] == {i * H for i in range(3, 8)}
    assert abs(sum(r["hours"].values()) - sum(raw.values())) < 1e-9
    assert repair({0: 1.0, H: 2.0}, {}, set(), set())["hours_est"] == set()
    long = {0: 1.0, 200 * H: 50.0}
    assert repair(long, {}, set(), set())["hours"] == long          # langer dan 7 dagen: niet raden
    # uren die echt nul zijn (geen bewijs van een bevroren stand) blijven nul
    nul = {0: 1.0, H: 0.0, 2 * H: 0.0, 3 * H: 4.0}
    assert repair(nul, {}, set(), set())["hours"] == nul


def test_bevroren_stand_herkend():
    from custom_components.btechnics_energie.calc import frozen_quarters
    q = {0: {"a": 0.1, "b": 1.0}, Q: {"a": 0.0, "b": 0.9}, 2 * Q: {"a": 0.0, "b": 0.0}, 3 * Q: {"a": 0.0, "b": 0.0},
         4 * Q: {"a": 0.4, "b": 5.0}, 5 * Q: {"a": 0.1, "b": 1.0}}
    frozen, catch = frozen_quarters(q, ["a", "b"])
    assert frozen == {"a": {Q, 2 * Q, 3 * Q}, "b": {2 * Q, 3 * Q}} and catch == {4 * Q}
    # een meter die op nul staat terwijl de andere verbruikt, is gewoon uit
    uit = {i * Q: {"a": 0.0, "b": 1.0} for i in range(8)}
    assert frozen_quarters(uit, ["a", "b"]) == ({"a": set(), "b": set()}, set())
    # een enkele meter: geen bewijs
    assert frozen_quarters({i * Q: {"a": 0.0} for i in range(8)}, ["a"]) == ({"a": set()}, set())


def test_bevroren_nacht_met_inhaalkwartier():
    """Zoals 10/11/2026 op Trefpunt: 23 kwartieren op nul, dan 46 kWh in een kwartier (valse piek van 243 kW)."""
    from custom_components.btechnics_energie.calc import frozen_quarters, repair
    q = {**_uur(0, 3.8, 3.9, 3.9, 3.9), **{H + i * Q: 0.0 for i in range(23)}, H + 23 * Q: 46.0, **_uur(7 * H, .1, .1, .1, .1)}
    quarters = {ts: {"a": v, "b": v / 2} for ts, v in q.items()}
    raw = {h * H: sum(q[h * H + i * Q] for i in range(4)) for h in range(8)}
    frozen, catch = frozen_quarters(quarters, ["a", "b"])
    r = repair(raw, q, frozen["a"], catch)
    assert catch == {H + 23 * Q}
    assert all(abs(r["quarters"][H + i * Q] - 46 / 24) < 1e-9 for i in range(24))
    assert [round(r["hours"][h * H], 3) for h in range(8)] == [15.5] + [round(46 / 6, 3)] * 6 + [0.4]
    assert abs(sum(r["hours"].values()) - sum(raw.values())) < 1e-9


def test_bevroren_dan_ontbrekend_dan_inhalen_in_een_druk_uur():
    """Zoals 30/11/2026: na de bevroren stand ontbreekt nog een kwartier; de gemeten kwartieren van het drukke uur blijven."""
    from custom_components.btechnics_energie.calc import repair
    q = {**_uur(0, 1, 1, 1, 1), **{H + i * Q: 0.0 for i in range(11)}, **_uur(4 * H, 52.0, 2.0, 2.7, 3.1), **_uur(5 * H, 3, 3, 3, 3)}
    raw = {0: 4.0, H: 0.0, 2 * H: 0.0, 3 * H: 0.0, 4 * H: 59.8, 5 * H: 12.0}
    r = repair(raw, q, {H + i * Q for i in range(11)}, {4 * H})
    assert r["quarters"][4 * H + 3 * Q] == 3.1 and abs(r["quarters"][2 * H] - 4.0) < 1e-9      # 52 kWh over 13 kwartieren
    assert abs(r["hours"][4 * H] - 11.8) < 1e-9 and abs(sum(r["hours"].values()) - sum(raw.values())) < 1e-9
    assert r["hours_est"] == {H, 2 * H, 3 * H, 4 * H} and 5 * H not in r["hours_est"]


def test_andere_meter_weg_laat_gemeten_uren_staan():
    """Valt een meter uit, dan zijn er geen kwartieren (enkel volledige), maar de uren van de andere meter zijn goed."""
    from custom_components.btechnics_energie.calc import repair
    raw = {0: 1.0, H: 6.4, 2 * H: 3.9, 3 * H: 1.8, 4 * H: 2.0}
    r = repair(raw, {**_uur(0, .25, .25, .25, .25), **_uur(4 * H, .5, .5, .5, .5)}, set(), {4 * H})
    assert r["hours"] == raw and r["hours_est"] == set()


def test_nog_bevroren_blijft_ongewijzigd():
    from custom_components.btechnics_energie.calc import repair
    raw = {0: 4.0, H: 0.0}
    r = repair(raw, {**_uur(0, 1, 1, 1, 1), **_uur(H, 0., 0., 0., 0.)}, {H + i * Q for i in range(4)}, set())
    assert r["hours"] == raw and H not in r["quarters"]
