"""``EarningsCalendar`` over ``aether/earnings_history.py`` (Data/earnings_history.json; that module
stays the file's only writer). Moving earnings_history into this service is a follow-up."""
from aether import earnings_history

REFRESH_TTL_HOURS = 20          # the nightly run re-reads filings older than this


class EarningsHistoryCalendar:
    def refresh(self) -> None:
        earnings_history.build(recent_ttl_hours=REFRESH_TTL_HOURS)

    def load(self) -> dict:
        return earnings_history.load()

    def status(self, history: dict) -> dict:
        return earnings_history.status(history)
