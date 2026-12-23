"""``FilingSource`` over the SEC EDGAR client in ``aether/ai_buildout.py``.

Transitional: that client still reports how a request ended through module globals
(``last_fetch_status()``, ``sec_blocked()``). This adapter reads them right after each call and
returns the status with the data, so the port has no side channel. Moving the EDGAR client itself
into this adapter (``ai_buildout`` and its other consumers then import it) is a follow-up, named in
the service README.
"""
from aether import ai_buildout
from aether.services.research.domain.earnings import (FETCH_BLOCKED, FETCH_MISSING, FETCH_OK, FETCH_TRANSIENT,
                                                      FetchResult)


def _status_after_miss() -> str:
    """How a request that returned nothing ended: a block, a missing document (404) or a temporary failure."""
    if ai_buildout.sec_blocked():
        return FETCH_BLOCKED
    return FETCH_MISSING if ai_buildout.last_fetch_status() == "404" else FETCH_TRANSIENT


def _result(data) -> FetchResult:
    return FetchResult(data, FETCH_OK) if data is not None else FetchResult(None, _status_after_miss())


class SecEdgarFilings:
    def blocked(self) -> bool:
        return ai_buildout.sec_blocked()

    def index(self, cik: int, accession: str) -> FetchResult:
        return _result(ai_buildout.filing_index(cik, accession))          # a bad accession raises ValueError

    def document(self, cik: int, accession: str, name: str) -> FetchResult:
        return _result(ai_buildout.filing_document(cik, accession, name))  # a bad name raises ValueError
