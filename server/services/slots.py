"""Bestelltermine: welche Tage und Uhrzeiten im Formular wählbar sind.

Bestellt werden kann rund um die Uhr und an jedem Tag; ob Don eine Bestellung annimmt,
entscheidet er danach. Wählbar sind die Uhrzeiten ORDER_SLOT_START bis ORDER_SLOT_END
(einschließlich) im Raster ORDER_SLOT_STEP_MIN, frühestens LEAD_TIME_HOURS nach jetzt.

assets/order-slots.js rechnet dieselben Regeln im Browser nach, damit das Formular nur
gültige Termine anbietet. Maßgeblich ist trotzdem allein die Prüfung hier.
Alle Zeiten sind Ortszeit Kiel ohne Zeitzonenangabe, wie im Rest der Bestelllogik.
"""
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

HHMM = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])")
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class SlotError(ValueError):
    """Ungültiger Termin; die Nachricht ist für Endkunden formuliert."""


def to_minutes(value: str) -> int | None:
    match = HHMM.fullmatch(str(value or "").strip())
    return int(match[1]) * 60 + int(match[2]) if match else None


def hhmm(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


@dataclass(frozen=True)
class SlotRules:
    start: int  # Minuten nach Mitternacht
    end: int
    step: int
    lead_hours: int
    time_required: bool
    days_shown: int
    max_days: int

    @classmethod
    def from_config(cls, config) -> "SlotRules":
        """Liest die Regeln aus der Flask-Config; ValueError bei unsinnigen Werten."""
        start = to_minutes(config.get("ORDER_SLOT_START", "00:00"))
        end = to_minutes(config.get("ORDER_SLOT_END", "23:45"))
        step = int(config.get("ORDER_SLOT_STEP_MIN", 15))
        if start is None or end is None or start > end:
            raise ValueError("ORDER_SLOT_START/ORDER_SLOT_END: bitte HH:MM angeben, Beginn vor Ende.")
        if not 1 <= step <= 24 * 60:
            raise ValueError("ORDER_SLOT_STEP_MIN muss zwischen 1 und 1440 liegen.")
        rules = cls(start=start, end=end, step=step,
                    lead_hours=int(config.get("LEAD_TIME_HOURS", 48)),
                    time_required=bool(config.get("ORDER_TIME_REQUIRED", False)),
                    days_shown=int(config.get("ORDER_DAYS_SHOWN", 21)),
                    max_days=int(config.get("ORDER_MAX_DAYS_AHEAD", 365)))
        if rules.lead_hours < 0 or rules.days_shown < 1 or rules.max_days < rules.days_shown:
            raise ValueError("LEAD_TIME_HOURS/ORDER_DAYS_SHOWN/ORDER_MAX_DAYS_AHEAD passen nicht zusammen.")
        return rules

    def times(self) -> list[str]:
        return [hhmm(m) for m in range(self.start, self.end + 1, self.step)]

    def last(self) -> int:
        return self.start + (self.end - self.start) // self.step * self.step

    def times_for(self, day: date, now: datetime) -> list[str]:
        """Freie Uhrzeiten eines Tages; am ersten Tag nur die nach Ablauf der Vorlaufzeit."""
        earliest = now + timedelta(hours=self.lead_hours)
        return [t for t in self.times() if _at(day, t) >= earliest]

    def bookable_days(self, now: datetime, count: int | None = None) -> list[date]:
        """Die nächsten buchbaren Tage; ein Tag ohne freie Uhrzeit wird übersprungen."""
        count = self.days_shown if count is None else count
        days, day = [], now.date()
        while len(days) < count and (day - now.date()).days <= self.max_days:
            if self.times_for(day, now):
                days.append(day)
            day += timedelta(days=1)
        return days

    def check(self, pickup_date: str, pickup_time: str, now: datetime) -> datetime:
        """Prüft Wunschtermin und gibt den Zeitpunkt zurück, der für die Vorlaufzeit zählt.
        Ohne Uhrzeit zählt die erste Uhrzeit des Tages: Der Kunde könnte ab dann kommen.
        Ist sie am ersten Tag schon zu früh, muss er eine der freien Uhrzeiten wählen."""
        if not pickup_date:
            raise SlotError("Bitte wähle ein Wunschdatum.")
        try:
            if not ISO_DATE.fullmatch(pickup_date):
                raise ValueError
            day = date.fromisoformat(pickup_date)
        except ValueError:
            raise SlotError("Ungültiges Datum/Uhrzeit.")
        if pickup_time:
            minutes = to_minutes(pickup_time)
            if minutes is None or hhmm(minutes) not in self.times():
                raise SlotError(
                    f"Bitte wähle eine Uhrzeit zwischen {hhmm(self.start)} und {hhmm(self.last())} Uhr "
                    f"im {self.step}-Minuten-Takt.")
        elif self.time_required:
            raise SlotError("Bitte wähle eine Uhrzeit.")
        when = _at(day, pickup_time or hhmm(self.start))
        if when < now + timedelta(hours=self.lead_hours):
            free = [] if pickup_time else self.times_for(day, now)
            if free:
                raise SlotError(f"Bitte wähle eine Uhrzeit: An diesem Tag geht es frühestens um {free[0]} Uhr.")
            raise SlotError(f"Bitte mindestens {self.lead_hours} Stunden im Voraus bestellen.")
        if (day - now.date()).days > self.max_days:
            raise SlotError(f"Bestellungen sind höchstens {self.max_days} Tage im Voraus möglich. "
                            "Bitte ruf uns an.")
        return when

    def public(self, now: datetime, decision_start: str, decision_end: str) -> dict:
        """Regeln für das Bestellformular (GET /api/order-slots)."""
        return {
            "now": now.strftime("%Y-%m-%dT%H:%M"),
            "lead_hours": self.lead_hours,
            "slot_start": hhmm(self.start),
            "slot_end": hhmm(self.end),
            "slot_step_min": self.step,
            "time_required": self.time_required,
            "days_shown": self.days_shown,
            "max_days": self.max_days,
            "decision_start": decision_start,
            "decision_end": decision_end,
        }


def _at(day: date, time_hhmm: str) -> datetime:
    minutes = to_minutes(time_hhmm)
    return datetime(day.year, day.month, day.day) + timedelta(minutes=minutes)
