# Earnings press-release labels (R&D #98 Part B data), nightly task

New: the research service's `LabelReleases` use case (`aether/services/research/earnings_app.py`, wired by `aether.bootstrap.research_earnings`), entry point `scripts/monitoring/earnings_8k_labels.py`, task `AETHER_Earnings8K` (daily 18:30). The script path and its arguments are the same as in the first version of this PR.

## What it does

- Re-reads SEC 8-K item 2.02 filings: `Data/earnings_history.json` is rebuilt, with the recent pages refreshed if older than 20 h.
- For each report not yet labelled, it fetches the press release exhibit and asks the configured **cheap** AI tier (Groq on PROD) for three labels with one fixed prompt (`PROMPT_VERSION = "v1"`): results, guidance and tone. The prompt holds only the release text, with no ticker or date. Each row records the provider, the model and how the document was picked.
- It appends one row per report to `Data/earnings_8k_labels.jsonl`; this job is the only writer.
- Order and limits:
  - new reports first (filed in the last 10 days), then the 2021+ backfill;
  - at most 50 per night to start (the cheap tier is shared with the trade run's exit second opinion);
  - an SEC block or AI outage writes nothing, stops the run and exits 1 (the task audit shows it);
  - a missing document or an unreadable answer is retried up to 3 times; a temporary SEC failure doesn't count as a try.
- Only public SEC documents go to the model.
- Trading is unchanged; nothing live reads the labels yet.

## Steps

1. Pull main.
2. The SEC contact: the client uses `AETHER_SEC_CONTACT` or `email_sender.address` from config. Without either, SEC returns 403.
3. Register the task (admin PowerShell): `powershell -ExecutionPolicy Bypass -File scripts/utils/register_agent_tasks.ps1 -Only AETHER_Earnings8K`
4. Optional, first run by hand: `python scripts/monitoring/earnings_8k_labels.py --refresh-history --max 20`

## Evidence to expect

- `earnings_8k_task.log` shows a JSON summary such as `{"due": ..., "written": ..., "by_status": {"ok": ...}}`.
- `Data/earnings_8k_labels.jsonl` grows by up to 50 rows a night, most with `"status": "ok"`.
- The next morning, check `aether.jsonl` for AI skips in the trade run. If there are none for a week, raise `--max` in the task.
- About 11,000 reports are queued (2021 on). At 50 a night that's months; a higher `--max`, or labelling part of the backlog on dev, shortens it.
