"""Rekenwerk zonder Home Assistant: tarieven, kwartieren, pieken. Makkelijk te testen."""
from __future__ import annotations

from bisect import bisect_right
from datetime import date

from .const import BILLING_MONTHS, MIN_MONTH_PEAK_KW


class Tariffs:
    """Vast tarief met historiek: elk tarief geldt vanaf een datum (00u00 lokale tijd)
    tot het volgende. Voor de eerste datum geldt het eerste tarief."""

    def __init__(self, items: list):
        self.items = sorted(({"from": str(i["from"]), "price": float(i["price"])} for i in items), key=lambda i: i["from"])
        self._keys = [i["from"] for i in self.items]

    def price(self, day: str | date) -> float | None:
        if not self.items:
            return None
        d = day.isoformat() if isinstance(day, date) else str(day)
        i = bisect_right(self._keys, d) - 1
        return self.items[max(i, 0)]["price"]


def quarters_from_5min(rows_by_meter: dict, tz=None, states: dict | None = None) -> dict:
    """5-minuutstatistieken (change in kWh per sensor, per meter samengeteld) omzetten naar
    kwartieren: {start_ts_kwartier: {meter: kWh}}. Enkel volledige kwartieren (3 blokken).
    states (optioneel): {meter: {start_ts_5min: meterstand}}; dan wordt ook states_out gevuld
    met de meterstand op het einde van elk kwartier: {kwartier: {meter: stand}}."""
    buckets = {}
    for meter, rows in rows_by_meter.items():
        for start, kwh in rows:
            q = int(start) - int(start) % 900
            b = buckets.setdefault(q, {}).setdefault(meter, [0.0, set()])
            b[0] += kwh
            b[1].add(int(start))
    out = {}
    for q, meters in buckets.items():
        full = {m: round(v[0], 5) for m, v in meters.items() if len(v[1]) == 3}
        if full and len(full) == len(meters):
            out[q] = full
    if states is not None:
        quarter_states = {}
        for q in out:
            st = {m: states.get(m, {}).get(q + 600) for m in out[q]}
            if all(v is not None for v in st.values()):
                quarter_states[q] = st
        return out, quarter_states
    return out


def gap_quarters(rows_by_meter: dict, quarters, window_start: int) -> dict:
    """Per kwartier: 1 als het direct na een gat in de 5-minuutgegevens komt (Home Assistant of de meter
    was weg: het eerste blok daarna bevat dan al het verbruik van de hele onderbreking, wat een valse piek
    geeft), 0 als het blok ervoor er is, None als dat niet te bepalen is (begin van het venster)."""
    have = {m: {int(ts) for ts, _ in rows} for m, rows in rows_by_meter.items()}
    out = {}
    for q in quarters:
        prev = int(q) - 300
        if prev < window_start:
            out[q] = None
        else:
            out[q] = 1 if any(prev not in slots for slots in have.values()) else 0
    return out


def quarter_bounds(start: int, end: int) -> tuple:
    """Begin naar beneden en einde naar boven afronden op het kwartier."""
    return start - start % 900, end + (-end) % 900


def month_peaks(quarters: list) -> dict:
    """quarters: [(ts, local_month 'YYYY-MM', totaal_kWh)] -> {maand: {"kw", "ts"}}.
    Kwartiervermogen = kWh in het kwartier x 4."""
    out = {}
    for ts, month, kwh in quarters:
        kw = kwh * 4
        cur = out.get(month)
        if cur is None or kw > cur["kw"]:
            out[month] = {"kw": round(kw, 3), "ts": ts}
    return out


def billing_peak(months: list, peaks: dict) -> float | None:
    """Gemiddelde van de maandpieken van de laatste 12 maanden (elke maandpiek minstens 2,5 kW).
    months: lijst 'YYYY-MM' tot en met de huidige maand."""
    last = [m for m in months if m in peaks][-BILLING_MONTHS:]
    if not last:
        return None
    return round(sum(max(peaks[m]["kw"], MIN_MONTH_PEAK_KW) for m in last) / len(last), 3)


def frozen_quarters(quarters: dict, meters: list, min_run: int = 2) -> tuple[dict, set]:
    """Bevroren meterstanden vinden: de bron (bv. Shelly Cloud) blijft dezelfde stand geven, dus zijn er wel
    gegevens maar staat het verbruik op nul. Daarna komt alles in een keer binnen (inhaalkwartier).

    Een reeks van minstens min_run kwartieren op nul telt enkel als alle meters in die reeks samen minstens
    min_run kwartieren op nul staan. Met een enkele meter is dat bewijs er niet (nul kan daar echt nul zijn),
    dan wordt niets gemarkeerd.
    quarters: {ts: {meter: kWh}}. Geeft ({meter: {bevroren ts}}, {ts van de inhaalkwartieren})."""
    frozen = {m: set() for m in meters}
    catch_up = set()
    if len(meters) < 2:
        return frozen, catch_up
    all_zero = {ts for ts, per in quarters.items() if all(per.get(m) == 0 for m in meters)}
    proof = {ts for ts in all_zero if any(all(ts + (i - j) * 900 in all_zero for i in range(min_run)) for j in range(min_run))}
    for m in meters:
        zero = sorted(ts for ts, per in quarters.items() if per.get(m) == 0)
        run = []
        for ts in [*zero, None]:
            if run and (ts is None or ts != run[-1] + 900):
                if any(x in proof for x in run):
                    frozen[m].update(run)
                    if run[-1] + 900 in quarters:
                        catch_up.add(run[-1] + 900)
                run = []
            if ts is not None:
                run.append(ts)
    return frozen, catch_up


def repair(raw: dict, quarters: dict, frozen: set, suspect: set, max_hours: int = 7 * 24) -> dict:
    """Uren en kwartieren van een meter herstellen na een onderbreking of bevroren meterstand.

    De meterstand loopt op het toestel gewoon door: het eerste uur met nieuwe gegevens bevat dus het hele
    verbruik van de onderbreking. Per onderbreking: het verbruik van alle betrokken uren min de goede
    kwartieren in die uren, gelijk verdeeld over de slechte kwartieren. Het totaal blijft exact hetzelfde.
    Goede kwartieren blijven zoals ze gemeten zijn. Enkel tussen twee uren met gegevens en tot max_hours.

    raw: {uur_ts: kWh}, quarters: {kwartier_ts: kWh}, frozen: bevroren kwartieren, suspect: kwartieren met
    inhaalverbruik. Geeft {"hours": {ts: kWh}, "hours_est": {ts}, "quarters": {ts: kWh}, "quarters_est": {ts},
    "groups": [[uren van een onderbreking]]}."""
    good = {ts: k for ts, k in quarters.items() if ts not in frozen and ts not in suspect}
    hours, q_out = dict(raw), dict(good)
    h_est, q_est, groups = set(), set(), []
    if raw:
        group, stuck = [], False
        for h in range(min(raw), max(raw) + 3600, 3600):
            slots = range(h, h + 3600, 900)
            if not group and h in raw and all(q in good for q in slots):
                continue
            group.append(h)
            last = h + 2700
            stuck = last in frozen or (stuck and last not in quarters and raw.get(h, 0) == 0)
            if h not in raw or stuck:
                continue                      # loopt door in het volgende uur
            if len(group) <= max_hours:
                bad = [q for g in group for q in range(g, g + 3600, 900) if q not in good]
                pool = sum(raw.get(g, 0.0) for g in group) - sum(
                    good[q] for g in group if g in raw for q in range(g, g + 3600, 900) if q in good)
                for q in bad:
                    q_out[q] = max(0.0, pool) / len(bad)
                    q_est.add(q)
                if len(group) > 1:
                    total = sum(raw.get(g, 0.0) for g in group)
                    per = {g: sum(q_out[q] for q in range(g, g + 3600, 900)) for g in group}
                    # afronding van de kwartieren mag het totaal niet veranderen
                    factor = total / sum(per.values()) if sum(per.values()) else 1.0
                    for g in group:
                        hours[g] = per[g] * factor
                        if any(q in q_est for q in range(g, g + 3600, 900)):
                            h_est.add(g)
                    groups.append(group)
            group, stuck = [], False
    return {"hours": hours, "hours_est": h_est, "quarters": q_out, "quarters_est": q_est, "groups": groups}
