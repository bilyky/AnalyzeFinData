# research service

**Purpose:** the screener's output, the `Research` sheet of `state_of_the_day.xlsx`, read once per
run and by column name (R&D #78 S6, `plans/aether-services.md`, plan P9).

**Public API (`api.py`, `API_VERSION` 0.1.0):**
- `COLUMNS`: the one column map, name -> (0-based index, header label). Two columns the screener
  fills have no label: `symbol` (3) and `sell_prev_close` (8, usually empty). A test keeps the
  labelled ones equal to `aether.workbook_write.RESEARCH_HEADERS`.
- `header_mismatches(header)`: `(index, expected, found)` for each labelled column the header row
  doesn't match.
- `ResearchRow`: one screened symbol with named fields (`symbol`, `pgr`, `price`, `s10`, `l60`,
  `setup`, ...). Values are as stored; `raw` keeps the whole row.
- `ResearchSheet`: the read-once snapshot. `research_rows()` and `row_for(symbol)` give
  `ResearchRow`s. `iter_rows(min_row=, max_row=, values_only=True)` behaves like openpyxl's
  read-only worksheet, so the scenario stages, which still index `row[N]`, read it unchanged
  (transitional: from S8 they take `ResearchRow`s). `close()` is a no-op.
- `ResearchSource.load() -> ResearchSheet`: the port.

**Adapter:** `adapters/openpyxl_source.py`: `OpenpyxlResearchSource(path)`.
- It opens the workbook read-only with cached values, reads the whole sheet, and closes it.
- Inside a daily run (`aether.core.run.run_scope`), the snapshot is kept for the rest of the run
  while the file's size and modification time are unchanged. Outside a run every load reads the
  file, as before.
- A header row that doesn't match the map is logged as an ERROR, naming each column. The run
  doesn't stop: that would be a new trading gate, so it waits for the owner's decision.

**Wiring:** `aether.bootstrap.research_source(path=)`. The game's `research_sheet()` passes its own
`XLSX_FILE`. `steps.open_research_workbook` and `get_market_regime` read through it, so a daily
run opens the workbook once.

**Not moved yet: other code that reads this sheet by position.** The end state is one map, so each
of these moves onto `COLUMNS` / `ResearchRow`:
- the scenario stages (`aether/scenario/steps.py`) and the game's own readers, in S8;
- `workbook_read.research_rows` (it feeds the morning picks), `data_api`, `real_copilot`,
  `external_intel` and `aether/data_completeness`, with the services that own them (S8, S10);
- the `Short_Long` / Research price fallback in `send_daily_summary`, and the other report
  readers (reporting, S10);
- `aether/options.py`'s header lookup. It already gets the run's snapshot; its own by-name
  lookup stays until S8.
