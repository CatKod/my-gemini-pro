"""Is the transient 302 caused by CONCURRENT use of the same 1PSIDTS epoch?

Hypothesis
----------
`__Secure-1PSIDTS` is a rotation token. If two requests present the SAME
`1PSIDTS` at the same moment, Google may rotate it for one of them and answer
the other with a 302 to accounts.google.com (sign-in / CookieMismatch).

That would explain every observation:
  - standalone sequential probes (Python AND C#)  -> always 200
  - the running MCP server                        -> 302 for all 4 accounts at once
      (the keep-alive loop and the user call hit the same accounts concurrently)
  - ~5 minutes later, no cookie change            -> 200 again
      (the keep-alive had rotated the epoch in the meantime)

Test
----
1. One request with the current pair -> 200?
2. N concurrent requests with the SAME pair -> how many 302?
3. Immediately after, one more request -> 200 or 302?
"""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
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


def one(cookies, *, allow_redirects=True):
    try:
        r = requests.get(URL, cookies=cookies, headers=HDRS, timeout=30,
                         allow_redirects=allow_redirects)
        loc = r.headers.get("Location", "")
        return {
            "status": r.status_code,
            "final": r.url,
            "token": "SNlM0e" in r.text,
            "location": loc,
        }
    except Exception as e:
        return {"status": f"ERR {type(e).__name__}", "final": str(e)[:60],
                "token": False, "location": ""}


def main():
    account = "kimperiod0126"
    udd = cs.account_dir(account)
    port = cs._find_free_port(cs._account_port_base(account))
    with cs.ChromeSession(udd, port=port) as s:
        live = s.cookies()
    pair = {k: live[k] for k in ("__Secure-1PSID", "__Secure-1PSIDTS") if k in live}
    print(f"pair: {pair['__Secure-1PSID'][:26]} / {pair['__Secure-1PSIDTS'][:26]}")
    print()

    print("1) single request")
    print("  ", one(pair))
    print()

    for n in (2, 4, 8):
        print(f"2) {n} CONCURRENT requests with the SAME pair")
        with ThreadPoolExecutor(max_workers=n) as ex:
            results = list(ex.map(lambda _: one(pair), range(n)))
        for i, r in enumerate(results):
            print(f"   [{i}] status={r['status']} token={r['token']} "
                  f"final={r['final'][:46]} loc={r['location'][:46]}")
        n302 = sum(1 for r in results if r["status"] == 302
                   or "CookieMismatch" in r["final"]
                   or "accounts.google.com" in r["final"])
        print(f"   -> {n302}/{n} redirected away from gemini.google.com/app")
        print()

    print("3) single request right after the burst")
    print("  ", one(pair))
    print()
    print("4) single request with redirects DISABLED (see the raw status + Location)")
    print("  ", one(pair, allow_redirects=False))


if __name__ == "__main__":
    main()
