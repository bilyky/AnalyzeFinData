"""Composition root (ADR 0002): builds the app's collaborators once and hands them out.

It chooses each service's adapters from configuration and injects them by constructor, so
no service looks anything up at call time. Tests pass fakes in, for example
``bootstrap(clock=FixedClock(...), portfolio_repository=InMemoryPortfolioRepository())``.

**Portfolio store (ADR 0003):** JSON files by default. ``AETHER_PORTFOLIO_STORE=db`` is the
only switch to the database, and that store arrives in S14, so today it fails loudly instead
of falling back. A ``DATABASE_URL`` alone never changes the store (the lesson from #144).
"""
import os
from dataclasses import dataclass, field
from pathlib import Path

from aether.core import DEFAULT_PORTFOLIO, Clock, EventBus, StorageError, SystemClock
from aether.services.portfolio.adapters.json_repository import JsonPortfolioRepository, PortfolioFile
from aether import ledgers, paths
from aether.services.ledger.adapters.json_files import JsonFailureRules, JsonTradeLedger
from aether.services.ledger.api import LedgerService
from aether.services.market_data.adapters.etrade_clock import EtradeMarketClock
from aether.services.market_data.adapters.ohlcv_json import JsonOhlcvStore
from aether.services.market_data.adapters.prices import EtradeQuotes, GooglePrices, OhlcvCloses
from aether.services.market_data.api import OhlcvService, PriceService, SessionService
from aether.services.portfolio.adapters.json_queries import JsonPortfolioQueries
from aether.services.research.adapters.ai_labeller import AiStepLabeller
from aether.services.research.adapters.earnings_calendar import EarningsHistoryCalendar
from aether.services.research.adapters.elliott_catalog_files import FileCatalogStore
from aether.services.research.adapters.labels_jsonl import JsonlLabelStore
from aether.services.research.adapters.momentum_jsonl import JsonlMomentumLog
from aether.services.research.adapters.momentum_paper_jsonl import JsonlPaperLog
from aether.services.research.adapters.momentum_replay import StudyReplay
from aether.services.research.adapters.ohlcv_bars import CachedBars
from aether.services.research.adapters.ohlcv_files import OhlcvFileBars
from aether.services.research.adapters.openpyxl_source import OpenpyxlResearchSource
from aether.services.research.adapters.sec_edgar import SecEdgarFilings
from aether.services.research.api import LabelReleases, MomentumPaper, MomentumShadow
from aether.services.research.elliott_app import ElliottCatalog
from aether.services.research.elliott_fit_app import ElliottFit
from aether.services.research.elliott_forward_app import ElliottForward
from aether.services.portfolio.adapters.legacy_state import LegacyStateGateway
from aether.services.portfolio.adapters.memory import InMemoryPortfolioQueries, InMemoryPortfolioRepository
from aether.services.portfolio.api import (PortfolioQueries, PortfolioRepository, PortfolioService,
                                           PositionClosed)

PORTFOLIO_STORE_ENV = "AETHER_PORTFOLIO_STORE"
STARTING_CAPITAL = 10000.0

__all__ = ["App", "LegacyStateGateway", "PortfolioFile", "bootstrap", "default_portfolio_files", "ledger_events", "ledger_service", "market_data_service", "market_ohlcv",
           "market_prices",
           "research_earnings", "research_elliott", "research_elliott_fit", "research_source",
           "portfolio_store_kind"]

# The checkout's Data/ folder, where the game keeps its state today. This is the one place
# that names the game's state file (the game itself asks bootstrap). Whether the state should
# follow $AETHER_DATA_DIR instead is open item B9 (it would also move the E*TRADE token), so
# this deliberately does not read it. The test harness points it at a temp dir.
DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "Data"


def default_portfolio_files() -> dict:
    return {DEFAULT_PORTFOLIO: PortfolioFile(DEFAULT_DATA_DIR / "ai_portfolio_game.json",
                                             DEFAULT_DATA_DIR / "Backup" / "Game")}


def portfolio_store_kind() -> str:
    kind = (os.environ.get(PORTFOLIO_STORE_ENV) or "json").strip().lower()
    if kind == "json":
        return kind
    if kind == "db":
        raise StorageError(f"{PORTFOLIO_STORE_ENV}=db: the database store is not built yet "
                           "(R&D #78 S14); unset it to use the JSON files")
    raise StorageError(f"{PORTFOLIO_STORE_ENV}={kind!r}: expected 'json' or 'db'")


@dataclass(frozen=True)
class App:
    clock: Clock
    portfolio: PortfolioService
    portfolio_state: LegacyStateGateway  # the raw state dict for the game, until S9
    portfolio_queries: PortfolioQueries  # read-only views for the dashboard, reports and tools
    market_data: SessionService  # is the market open (session rules + the live E*TRADE clock)
    events: EventBus = field(default_factory=EventBus)


def market_data_service(*, clock: Clock | None = None, market_clock=None, log=None) -> SessionService:
    """Only the market-data service: no portfolio wiring, so a market question never depends on
    the portfolio store setting (#309 review)."""
    return SessionService(clock or SystemClock(), market_clock or EtradeMarketClock(log=log), log=log)


def market_prices(*, cache_dir, broker=None, google=None, cache=None, log=None) -> PriceService:
    """The live-price chain: E*TRADE, then Google for the gaps; the OHLCV cache on weekends and
    after hours. ``cache_dir`` is the per-symbol OHLCV folder; until the OHLCV store moves here
    (S5, next PR) the caller passes its own (the game: ``SYMBOL_FULL_DIR``)."""
    return PriceService(broker or EtradeQuotes(log=log), google or GooglePrices(log=log),
                        cache or OhlcvCloses(cache_dir, log=log), log=log)


def market_ohlcv(*, symbol_dir, repair, attempted: set, sma, log=None) -> OhlcvService:
    """The OHLCV cache service. ``symbol_dir`` is the per-symbol folder and ``repair`` the refresh
    call (``rapidapi.repair_missing``); the game passes both (and its once-per-process heal guard)
    until the folder has one home for all modules (a follow-up)."""
    return OhlcvService(JsonOhlcvStore(symbol_dir), repair, attempted, sma=sma, log=log)


def research_source(*, path, log=None):
    """The screener's Research sheet, read once per run (R&D #78 S6). ``path`` is the workbook;
    the game passes its own ``XLSX_FILE`` until the workbook path has one home."""
    return OpenpyxlResearchSource(path, log=log)


def research_earnings(*, log=None) -> LabelReleases:
    """The earnings press-release labeller (R&D #98 Part B): SEC EDGAR filings, the cheap AI tier
    through ``ai_step``, and the labels file named in ``aether.ledgers`` (read at call time, so the
    test harness's redirect applies)."""
    return LabelReleases(SecEdgarFilings(), JsonlLabelStore(ledgers.EARNINGS_8K_LABELS_FILE), AiStepLabeller(),
                         EarningsHistoryCalendar(), log=log)


def research_elliott(*, log=None) -> ElliottCatalog:
    """The Elliott wave catalog (R&D #119 S1): split-adjusted closes from the OHLCV cache, snapshots in
    Data/, the easy-match log named in ``aether.ledgers`` (read at call time, so the test redirect applies)."""
    return ElliottCatalog(OhlcvFileBars(JsonOhlcvStore(paths.ohlcv_dir())), FileCatalogStore(paths.data_dir()), log=log)


def research_elliott_fit(*, log=None) -> ElliottFit:
    """The per-stock Elliott fit (R&D #119): split-adjusted OHLC from the cache, Data/elliott_fit_<day>.json
    snapshots, the fit log named in ``aether.ledgers`` (read at call time)."""
    return ElliottFit(OhlcvFileBars(JsonOhlcvStore(paths.ohlcv_dir())),
                      FileCatalogStore(paths.data_dir(), name="elliott_fit", log_attr="ELLIOTT_FIT_LOG_FILE"), log=log)


def research_elliott_forward(*, log=None) -> ElliottForward:
    """The daily forward tracker for the confirmed Elliott fits (R&D #119): reads Data/elliott_fit_<day>.json,
    keeps Data/elliott_forward_<registry day>.json, appends new and resolved setups to the forward log."""
    bars = OhlcvFileBars(JsonOhlcvStore(paths.ohlcv_dir()))
    return ElliottForward(bars, FileCatalogStore(paths.data_dir(), name="elliott_forward",
                                                 log_attr="ELLIOTT_FORWARD_LOG_FILE"), log=log)


def research_elliott_fit_store() -> FileCatalogStore:
    """Read access to the fit snapshots (the forward tracker's registry)."""
    return FileCatalogStore(paths.data_dir(), name="elliott_fit", log_attr="ELLIOTT_FIT_LOG_FILE")


def research_momentum(*, log=None) -> MomentumShadow:
    """The momentum top 10 in shadow (R&D #145): split-adjusted bars from the OHLCV cache and the log file named in
    ``aether.ledgers`` (read at call time, so the test harness's redirect applies)."""
    return MomentumShadow(CachedBars(), JsonlMomentumLog(ledgers.MOMENTUM_SHADOW_FILE), logger=log)


def research_momentum_paper(*, log=None) -> MomentumPaper:
    """The momentum top 10 as a paper portfolio (R&D #145): the study's own replay over the OHLCV cache and the
    daily log named in ``aether.ledgers`` (read at call time, so the test harness's redirect applies)."""
    return MomentumPaper(StudyReplay(), JsonlPaperLog(ledgers.MOMENTUM_PAPER_FILE), logger=log)


def ledger_service(*, log=None) -> LedgerService:
    """The ledger service over the files named in ``aether.ledgers`` (read at call time, so the
    test harness's redirect applies)."""
    return LedgerService(JsonTradeLedger(ledgers.TRADE_DNA_FILE), JsonFailureRules(ledgers.FAILURE_RULES_FILE),
                         log=log)


def ledger_events(*, log=None) -> EventBus:
    """An event bus with the ledger's subscribers: ``PositionClosed`` -> the trade-DNA record.
    Transitional (R&D #78 S7): the game publishes through it until the trading service's unit of
    work publishes the portfolio's own events (S8)."""
    bus = EventBus()
    bus.subscribe(PositionClosed, ledger_service(log=log).record_closed_trade)
    return bus


def bootstrap(*, clock: Clock | None = None, portfolio_repository: PortfolioRepository | None = None,
              market_clock=None,
              portfolio_files: dict | None = None, starting_capital: float = STARTING_CAPITAL,
              log=None) -> App:
    """The wired app. The CLI and the dashboard pass nothing; tests pass fakes or temp paths."""
    events = EventBus()
    portfolio_queries = None
    if portfolio_repository is None:
        portfolio_store_kind()  # json, or a loud error
        files = portfolio_files if portfolio_files is not None else default_portfolio_files()
        portfolio_repository = JsonPortfolioRepository(files, starting_capital=starting_capital, log=log)
        portfolio_queries = JsonPortfolioQueries(files)
    elif isinstance(portfolio_repository, InMemoryPortfolioRepository):
        portfolio_queries = InMemoryPortfolioQueries(portfolio_repository)
    service = PortfolioService(portfolio_repository, events)
    gateway = LegacyStateGateway(service, quarantine=getattr(portfolio_repository, "quarantine", None), log=log)
    clock = clock or SystemClock()
    market = market_data_service(clock=clock, market_clock=market_clock, log=log)
    return App(clock=clock, portfolio=service, portfolio_state=gateway,
               portfolio_queries=portfolio_queries, market_data=market, events=events)
