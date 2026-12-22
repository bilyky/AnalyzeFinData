# Extract Structural Intelligence from Email/Newsletter

Reads a financial email or newsletter and extracts hidden structural signal:
dated catalysts, supply chain constraints, overlooked tickers, and R&D ideas —
not just the obvious ticker recommendations.

## When to use

When you receive a financial newsletter or analyst email and want to know:
- What hard-deadline events are buried in the narrative?
- What physical/regulatory constraints does it describe?
- Which tickers does it imply but not pitch?
- What analytical ideas does it surface?

## Usage

```
/extract-intel
<paste email text here>
```

Or reference a saved file:
```
/extract-intel Data/emails/newsletter_2026-07-15.txt
```

## Steps

### 1. Get the email text
Take the text provided inline or read the file:
```bash
cat Data/emails/<filename>.txt
```
A web-mail link (e.g. a Gmail URL) needs the user's browser session, so it can't be opened here. Ask
for the pasted text, a saved `.eml`/`.txt`, or the subject and sender.

**Fetching by subject: know which mailbox holds it first.** There are two Gmail accounts in the
config, and only one of them can be opened from here:

| Account | Config key | Holds | Readable here? |
|---|---|---|---|
| Report sender | `email_sender.address` + `email_sender.password` (`CFG.smtp_password`) | AETHER's own emails (reports, alerts, R&D) and whatever is sent to that address | Yes, IMAP (recipe below) |
| Intel mailbox | `email_intel.mailboxes[].email`, password from the env var in `password_env` | The owner's newsletters and analyst emails | Only if that env var holds the mailbox's own app password. It falls back to the sender's password, which fails. |

- An AETHER email: read it from the sender account.
- A third-party newsletter: it is in the intel mailbox. Check `password_env` first. If that variable
  is empty, don't try the sender account in its place and don't call the email missing. Tell the user
  the newsletter is in the intel mailbox, then ask them to paste it or set the variable.
- A search with no match in the sender account doesn't mean the email doesn't exist. Say which
  account you searched.
- The Gmail MCP tools don't load in Claude Code (a protocol-version bug), so IMAP is the only route.

**IMAP recipe (read-only).** Direct port 993 times out on this host. Tunnel it with HTTP CONNECT
through the proxy in `HTTPS_PROXY`, and open the folder read-only so nothing is marked read. Never
print an address or a password.
```python
import email, imaplib, os, socket, ssl, truststore
from urllib.parse import urlparse
from aether.config import CFG

proxy = urlparse(os.environ["HTTPS_PROXY"])
ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)

class TunnelIMAP(imaplib.IMAP4_SSL):
    def _create_socket(self, timeout):
        s = socket.create_connection((proxy.hostname, proxy.port), timeout=timeout or 30)
        s.sendall(b"CONNECT imap.gmail.com:993 HTTP/1.1\r\nHost: imap.gmail.com:993\r\n\r\n")
        r = b""
        while b"\r\n\r\n" not in r:
            r += s.recv(4096)
        if b" 200" not in r.split(b"\r\n")[0]:
            raise OSError(r[:80])
        return ctx.wrap_socket(s, server_hostname="imap.gmail.com")

m = TunnelIMAP("imap.gmail.com", 993, ssl_context=ctx, timeout=30)
m.login(CFG.email_sender_address, CFG.smtp_password)   # sender account; see the table above
m.select('"[Gmail]/All Mail"', readonly=True)
typ, data = m.search(None, "SUBJECT", '"<words from the subject>"')
for i in data[0].split()[-2:]:
    typ, raw = m.fetch(i, "(BODY.PEEK[])")              # PEEK: does not mark it read
    msg = email.message_from_bytes(raw[0][1])
m.logout()
```
Run it with `PYTHONIOENCODING=utf-8` (newsletters contain characters cp1252 can't print). Spam and
Trash are not in All Mail; search `"[Gmail]/Spam"` too before calling an email missing.

### 2. Run the extractor
```python
import extract_email_intel

subject = "<subject line or 'Email' if unknown>"
body = """<full email body>"""

intel = extract_email_intel.extract(subject, body)
print(extract_email_intel.report(intel))
```

### 3. Cross-reference against the screener universe
```python
import data_api

rows = data_api.read_research()["rows"]
universe = {r["symbol"] for r in rows}
missing = [m for m in intel.get("missing_symbols", []) if m["symbol"] not in universe]
print("Not in our 500-symbol universe:", [m["symbol"] for m in missing])
```

### 4. Assess R&D topics
For each item in `intel["rd_topics"]`, consider whether it should be added to
the R&D roadmap (`plans/roadmap.md`, the single source for R&D items).

### 5. Check position exposure
For each item in `intel["dated_catalysts"]`, check if any current holding
intersects with the event date.

## Output format

### STRUCTURAL INTEL
- Thesis (pitch_ratio: X/10, confidence: Y/10)
- Dated catalysts with dates and expected impact
- Supply chain / physical constraints named

### SYMBOLS TO INVESTIGATE
Table: symbol | why it matters | in universe? | action

### R&D / ROADMAP IDEAS
Analytical ideas worth adding to `plans/roadmap.md`.

Flag the pitch_ratio prominently — a 7+/10 pitch means extract the facts
but treat the BUY recommendations skeptically.
