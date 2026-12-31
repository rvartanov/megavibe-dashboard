"""Until when a way in, a role somebody has and a single right last (ADR 0028 part F)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from pydantic import BaseModel, Field, model_validator

MAX_NOTE = 200


class End(BaseModel):
    """An end somebody chose: after a number of hours or days, on a moment, or never."""

    hours: int | None = Field(default=None, ge=1, le=24)
    days: int | None = Field(default=None, ge=1, le=3650)
    ends_at: datetime | None = None
    # Beside that end: it also stops after this many days without use (decision 27).
    unused_days: int | None = Field(default=None, ge=1, le=365)

    @model_validator(mode="after")
    def _one(self) -> End:
        if sum(v is not None for v in (self.hours, self.days, self.ends_at)) > 1:
            raise ValueError("choose one end: hours, days or a moment")
        return self

    def until(self) -> str | None:
        moment = self.moment()
        return moment.isoformat() if moment is not None else None

    def __str__(self) -> str:
        """For the log, and for who approves it."""
        end = "never"
        if not self.open():
            said = {"hours": self.hours, "days": self.days, "at": self.ends_at and self.until()}
            end = " ".join(f"{k}={v}" for k, v in said.items() if v is not None)
        return end if self.unused_days is None else f"{end} unused={self.unused_days}"

    def open(self) -> bool:
        """No end was chosen."""
        return self.hours is None and self.days is None and self.ends_at is None

    def moment(self) -> datetime | None:
        """When it ends; None for never."""
        if self.hours is None and self.days is None:
            return self.ends_at
        return datetime.now(UTC) + timedelta(hours=self.hours or 0, days=self.days or 0)


class KeyEnd(End):
    """The end of a new way in. There saying nothing is the usual time, so "no end" is said."""

    no_end: bool = False

    @model_validator(mode="after")
    def _said(self) -> KeyEnd:
        if self.no_end and not self.open():
            raise ValueError("choose one end: hours, days or a moment")
        return self

    def __str__(self) -> str:
        said = super().__str__()
        return said if self.no_end or not self.open() else said.replace("never", "usual", 1)

    def over(self, usual: int) -> End:
        """What was chosen, or ``usual`` days."""
        days = usual if self.open() and not self.no_end else self.days
        return End(hours=self.hours, days=days, ends_at=self.ends_at, unused_days=self.unused_days)


def stored(moment: datetime | None) -> str | None:
    """As it stands in the database. A moment that passed, or without a time zone, is no end."""
    if moment is None:
        return None
    if moment.tzinfo is None or moment <= datetime.now(UTC):
        raise ValueError("an end is a future time with a time zone")
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def passed(ends_at: str | None) -> bool:
    return ends_at is not None and datetime.fromisoformat(ends_at) <= datetime.now(UTC)


def outlasts(one: str | None, other: str | None) -> bool:
    """Whether what ends at ``one`` still goes on when what ends at ``other`` stopped."""
    if one is None or other is None:
        return one is None and other is not None
    return datetime.fromisoformat(one) > datetime.fromisoformat(other)
