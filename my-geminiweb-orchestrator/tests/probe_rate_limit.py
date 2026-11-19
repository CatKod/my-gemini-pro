"""Is the transient 302 an IP-level rate limit / anti-bot block?

Timeline that must be explained:
  07:53-07:54Z  the orchestrator ran 4 syncs + 4 probes + a Chrome session
                 (a burst of ~30-40 requests to gemini.google.com from this IP)
  07:54:56Z      the already-running MCP server wrote its pool to disk
  07:55:38Z      a FRESH MCP server (same cookies, same machine, same IP)
                 got 302 for ALL FOUR accounts
  ~07:58Z        the same server, no cookie change, no restart -> 200 for all four

If Google throttles the IP after a burst, every account fails at once and the
block expires on its own a few minutes later. That matches the observation
exactly, and it would mean the fix is a retry/backoff, NOT a re-login.

Test: fire a burst, then immediately probe, and watch for a 302.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests

from orchestrator import cookie_sync as cs

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
)
HDRS = {
    "User-Agent": UA,
    "Origin": "https://gemini.google.com",
    "Referer": "https://gemini.google.com/",
}
URL = "https://gemini.google.com/app"


def probe(cookies, *, allow_redirects=True):
    r = requests.get(URL, cookies=cookies, headers=HDRS, timeout=30,
                     allow_redirects=allow_redirects)
    return {
        "status": r.status_code,
        "final": r.url,
        "token": "SNlM0e" in r.text,
        "loc": r.headers.get("Location", "")[:70],
    }


def main():
    account = "kimperiod0126"
    udd = cs.account_dir(account)
    port = cs._find_free_port(cs._account_port_base(account))
    with cs.ChromeSession(udd, port=port) as s:
        live = s.cookies()
    pair = {k: live[k] for k in ("__Secure-1PSID", "__Secure-1PSIDTS") if k in live}

    print("baseline:", probe(pair, allow_redirects=False))
    print()

    burst = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    print(f"firing a burst of {burst} requests...")
    ok = 0
    for i in range(burst):
        r = probe(pair, allow_redirects=False)
        ok += 1 if r["status"] == 200 else 0
        if i < 5 or r["status"] != 200:
            print(f"  [{i:>3}] status={r['status']} loc={r['loc']}")
    print(f"burst done: {ok}/{burst} returned 200")
    print()

    print("immediately after the burst:")
    for i in range(5):
        r = probe(pair, allow_redirects=False)
        print(f"  [{i}] status={r['status']} token={r['token']} loc={r['loc']}")
        time.sleep(1)

    print()
    print("with redirects followed:")
    for i in range(3):
        r = probe(pair)
        print(f"  [{i}] status={r['status']} final={r['final'][:56]} token={r['token']}")
        time.sleep(1)


if __name__ == "__main__":
    main()
