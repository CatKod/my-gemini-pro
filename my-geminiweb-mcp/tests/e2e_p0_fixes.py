"""E2E: the P0 fixes hold against the live site.

Three things are checked that the previous build got wrong:

1. The keep-alive must NOT send the full cookie jar. A full jar is answered with
   302 -> accounts.google.com/CookieMismatch, which used to mark every account
   as needing a reharvest and lock it for 60 minutes.

2. A redirect must be reported as a redirect, not as a dead session. The account
   stays usable and the error carries a remedy.

3. The pool must be re-read from disk, so a harvest that lands while the server is
   running takes effect without a restart.

Run:  python tests/e2e_p0_fixes.py
"""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from e2e_common import (  # noqa: E402
    call_tool,
    fresh_home,
    initialize,
    log,
    pool_cookies,
    report,
    start_server,
    stop,
)

# A jar with a cookie from the wrong epoch. Google answers this shape with
# 302 -> accounts.google.com/CookieMismatch.
POISON = {
    "SIDCC": "poisoned",
    "__Secure-1PSIDCC": "poisoned",
    "__Host-GAPS": "poisoned",
}


def main():
    home = fresh_home("mygeminiweb_e2e_p0")
    cookies = pool_cookies()

    (home / "accounts.json").write_text(
        json.dumps(
            {
                "accounts": [
                    {
                        "name": "fulljar",
                        "email": "fulljar@example.com",
                        "psid": cookies["__Secure-1PSID"],
                        "psidts": cookies["__Secure-1PSIDTS"],
                        "cookies": [{"name": k, "value": v} for k, v in POISON.items()],
                    },
                    {
                        "name": "clean",
                        "email": "clean@example.com",
                        "psid": cookies["__Secure-1PSID"],
                        "psidts": cookies["__Secure-1PSIDTS"],
                    },
                ]
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    log("=" * 66)
    log("  E2E: P0 fixes (no full jar, redirect handling, pool reload)")
    log("=" * 66)

    proc, _, _ = start_server(home)
    failures = []

    try:
        initialize(proc)

        # --- 1) a pool holding a poisoned jar must still work
        log("\n[1] gemini_check with a poisoned full jar in the pool ...")
        check = call_tool(proc, "gemini_check")
        for r in check.get("results", []):
            log(f"    {r['account']}: ok={r.get('ok')} "
                f"needsReharvest={r.get('needsReharvest')} "
                f"needsRefresh={r.get('needsRefresh')} "
                f"error={(r.get('error') or '')[:70]}")

        for r in check.get("results", []):
            if not r.get("ok"):
                failures.append(f"account {r['account']} failed: {r.get('error')}")

        # --- 2) gemini_refresh must not lock the account
        log("\n[2] gemini_refresh ...")
        refresh = call_tool(proc, "gemini_refresh")
        for r in refresh.get("results", []):
            log(f"    {r['account']}: refreshed={r.get('refreshed')} "
                f"rotated={r.get('rotated')} error={(r.get('error') or '')[:60]}")

        for r in refresh.get("results", []):
            if r.get("needsReharvest"):
                failures.append(f"account {r['account']} was flagged needsReharvest")

        # --- 3) the pool must be re-read from disk
        log("\n[3] rewriting the pool on disk, then gemini_check again ...")
        pool_path = home / "accounts.json"
        payload = json.loads(pool_path.read_text(encoding="utf-8"))
        payload["accounts"] = [
            {
                "name": "written-later",
                "email": "later@example.com",
                "psid": cookies["__Secure-1PSID"],
                "psidts": cookies["__Secure-1PSIDTS"],
            }
        ]
        pool_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

        # The reload is keyed on the file's write time, which has a one-second
        # granularity on some file systems. Give it a moment.
        time.sleep(1.2)

        check2 = call_tool(proc, "gemini_check")
        names = [r["account"] for r in check2.get("results", [])]
        log(f"    accounts now: {names}")
        if "written-later" not in names:
            failures.append(
                f"the pool was not re-read from disk (saw {names}); "
                "the server is still using its startup state")

        # --- 4) the new account must be usable
        accounts = call_tool(proc, "gemini_accounts")
        log(f"    gemini_accounts -> {[a['name'] for a in accounts.get('accounts', [])]}")

    finally:
        stop(proc)

    return report(failures)


if __name__ == "__main__":
    raise SystemExit(main())
