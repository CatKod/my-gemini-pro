"""Export the live cookie set of a dedicated Chrome profile to JSON, for the C# probe.

The C# pool currently holds 0 extra cookies (the Python sync wipes them), so the
full-jar shape cannot be reproduced from the pool alone. This dumps the REAL
30-cookie set so the C# probe can test whether a full-jar request poisons the
session.

Usage: python tests/export_live_cookies.py kimperiod0126 [output.json]

The output file holds LIVE session cookies. It is a credential: it is written to the
system temp directory by default and must never be committed. The repo's .gitignore
covers the usual locations, but a file in a temp directory is never in the repo at all.
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchestrator import cookie_sync as cs


def main():
    account = sys.argv[1] if len(sys.argv) > 1 else "kimperiod0126"

    udd = cs.account_dir(account)
    port = cs._find_free_port(cs._account_port_base(account))
    with cs.ChromeSession(udd, port=port) as s:
        live = s.cookies()

    if len(sys.argv) > 2:
        target = Path(sys.argv[2])
    else:
        target = Path(tempfile.gettempdir()) / f"live_{account}.json"

    target.write_text(json.dumps(live, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"{len(live)} cookies -> {target}")
    print("WARNING: this file contains live session cookies. Do not commit it.")
    for k in sorted(live):
        print(f"  {k} = {live[k][:24]}")


if __name__ == "__main__":
    main()
