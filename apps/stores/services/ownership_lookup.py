"""What ONE ownership (TXT) lookup found, and what a person is told about it. No Django, no network: importable and testable anywhere.

``unavailable`` means the resolver gave no answer: it says nothing about the record and is never reported as «missing». ``pending`` exists
only in the simulated preview (a single real query cannot tell «not published» from «not propagated yet»; the DNS monitor separates them with
the authoritative servers). The wording is said ONLY when that is what the check really found: never a propagation hint when nothing was
looked up, never «not found» when the resolver simply did not answer.
"""

from contextvars import ContextVar
from dataclasses import dataclass

from apps.stores.services import dns_simulation

TXT_FOUND, TXT_MISSING, TXT_WRONG_VALUE, TXT_PENDING, TXT_UNAVAILABLE = "found", "missing", "wrong_value", "pending", "unavailable"


@dataclass(frozen=True)
class TxtLookup:
    status: str
    simulated: bool = False

    @property
    def found(self) -> bool:
        return self.status == TXT_FOUND

    def __bool__(self) -> bool:          # callers that only ask «was it verified?» keep working
        return self.found


TXT_RESULT_TEXT = {
    TXT_MISSING: "رکوردِ تأییدِ مالکیت هنوز پیدا نشد (در DNS چیزی با این نام نیست). اگر همین حالا اضافه‌اش کرده‌اید، انتشارِ DNS ممکن است کمی طول بکشد؛ چند دقیقه بعد دوباره بررسی کنید.",
    TXT_WRONG_VALUE: "رکوردی با این نام در DNS هست، اما مقدارش با مقدارِ صادرشده یکی نیست. مقدار را دقیقاً از همین صفحه کپی کنید و جایگزین کنید.",
    TXT_PENDING: "رکورد منتشر شده اما هنوز دیده نمی‌شود؛ انتشارِ DNS در جریان است. چند دقیقه بعد دوباره بررسی کنید.",
    TXT_UNAVAILABLE: "بررسیِ DNS انجام نشد چون سرویسِ DNS پاسخ نداد. این به معنیِ نبودنِ رکورد نیست؛ کمی بعد دوباره تلاش کنید.",
}

_last: ContextVar = ContextVar("rastisi_last_ownership_lookup", default=None)


def remember_lookup(lookup: TxtLookup) -> None:
    _last.set(lookup)


def pop_last() -> "TxtLookup | None":
    """The result of the most recent ``verify_ownership`` in this context, once. For callers that only receive a boolean."""
    lookup = _last.get()
    _last.set(None)
    return lookup


def describe_failure(lookup: "TxtLookup | None") -> str:
    """The sentence for a check that did not verify the domain. ``None`` (nothing recorded) is treated as «not found»."""
    status = lookup.status if lookup is not None and lookup.status in TXT_RESULT_TEXT else TXT_MISSING
    prefix = dns_simulation.SIMULATION_PREFIX if lookup is not None and lookup.simulated else ""
    return prefix + TXT_RESULT_TEXT[status]
