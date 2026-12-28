# PROD review 2026-12-17: backup excludes browser profiles, pre-flight spares the CDP Chrome

Snapshot: `Data/prod_copy/2026-12-17` (copied 08:15 PT). Window: 12-07 08:00 to 12-17 08:00.
PROD is still on `83f116a`: none of #329, #346 or #353 has run there (the #329 log line
"earnings 8-K labels" appears 0 times).

## What this PR changes

1. **Nightly backup.** The full robocopy pass now skips every browser profile under `Data/`
   (`etrade_chrome_profile`, `chaikin_chrome_profile`, `etrade_firefox_profile`), not only E*TRADE's.
   On failure it logs robocopy's own `ERROR` lines from stdout; robocopy writes nothing to stderr.
   - PROD: rc=11 every night from 12-08 to 12-16; last full success 12-06 22:13. The core state
     files still copied every night (`last_core_success` 12-16 22:10).
   - The likely cause is the Chaikin CDP Chrome holding its profile open. That is not proven yet;
     the next failure, if any, now names the files.
2. **Pre-flight Chrome sweep.** It kills only Playwright-launched Chrome (`--remote-debugging-pipe`
   or `AutomationControlled` in the command line). A Chrome with only `--remote-debugging-port` is
   the window a person opens for the Chaikin CDP renewal, and the old rule killed it.
   - Pre-flight runs at 05:30 (morning pipeline), 21:30 and on manual runs. On 12-17 one ran at
     01:34, two minutes after the CDP renewal attached at 01:32.
   - This does not explain Chrome closing "every few minutes": no AETHER job runs that often and
     touches Chrome. See owner step 4.

No feature-doc change (bug fixes).

## Next pull: steps in order

1. **Back up** `Data/` core state to `Data\Backup\<ts>_pre_pull` (game JSON, workbook, tracker).
2. **Read-only checks:** `git -C C:\Develop\StockTrading\AnalyzeFinData status --short` is clean
   apart from known local files; `git log -1` shows `83f116a`.
3. **Pull** at a quiet time: after 08:00 PT (stop monitor and watchdog done), before 12:35, or
   after 22:15. Merges since `83f116a`:
   - #329 earnings 8-K labels (new task `AETHER_Earnings8K`, steps in
     `docs/prod-notes/2026-11-25-earnings-8k-labels.md`);
   - #346 harvest: one symbol's 404 no longer stops the list;
   - #353 test-only;
   - this PR.
4. **#329 steps:** check `AETHER_SEC_CONTACT` or `email_sender.address` is set (presence only), then
   register: `powershell -ExecutionPolicy Bypass -File scripts/utils/register_agent_tasks.ps1 -Only AETHER_Earnings8K`.
5. **Restart the dashboard** (`server.py`) after the pull. It runs old code until it restarts.

## Check after the next runs

- 22:10 backup: `data_backup_agent.log` shows "Data folder successfully synchronized"; if not,
  the error line now lists the files that failed.
- `backup_status.json`: `last_success` is today.
- 05:30 pre-flight with the CDP Chrome open: the window stays open.
- 18:30: `earnings_8k_task.log` has a JSON summary line.

## Owner decisions (not in this PR)

See `plans/prod_review_2026-12-17.md` on the dev box: Chaikin renewal before 12-23 evening, the
R&D #113 game gate, the Short_Long duplicate TG row, the 12-09 sleep, and the Chrome audit.
