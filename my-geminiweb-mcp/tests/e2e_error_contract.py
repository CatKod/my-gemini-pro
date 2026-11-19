"""E2E: a tool failure is reported as structured data, not as a swallowed exception.

The MCP server SDK replaces the message of an exception that is not an McpException
with a generic sentence. A caller therefore saw "An error occurred invoking
'gemini_chat'." and could not tell a dead session from a bad model name.

The contract this test pins down:
  - a failure sets isError on the tool result
  - the payload names the cause, the remedy and whether a retry can work
  - the error code is one of the documented ones
  - the tool still works afterwards

Run:  python tests/e2e_error_contract.py
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from e2e_common import (  # noqa: E402
    fresh_home,
    initialize,
    log,
    mcp_call,
    pool_cookies,
    report,
    start_server,
    stop,
)

CODES = {
    "SESSION_EXPIRED",
    "SESSION_REDIRECTED",
    "MODEL_NOT_SELECTABLE",
    "NO_HEALTHY_ACCOUNT",
    "NETWORK_ERROR",
    "API_ERROR",
    "ATTACHMENT_INVALID",
}


def call_raw(proc, name, args=None):
    """Calls a tool and returns the raw result object, isError included."""
    res = mcp_call(proc, "tools/call", {"name": name, "arguments": args or {}})
    return res.get("result", {})


def main():
    home = fresh_home("mygeminiweb_e2e_err")
    cookies = pool_cookies()

    (home / "accounts.json").write_text(
        json.dumps(
            {
                "accounts": [
                    {
                        "name": "alive",
                        "email": "alive@example.com",
                        "psid": cookies["__Secure-1PSID"],
                        "psidts": cookies["__Secure-1PSIDTS"],
                    }
                ]
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    log("=" * 66)
    log("  E2E: structured tool errors")
    log("=" * 66)

    proc, _, _ = start_server(home)
    failures = []

    try:
        initialize(proc)

        # --- 1) an unknown model must produce a structured error
        log("\n[1] gemini_chat with a model that does not exist ...")
        result = call_raw(proc, "gemini_chat",
                          {"prompt": "ping", "model": "no-such-model-xyz"})

        if not result.get("isError"):
            failures.append(f"isError was not set: {result}")

        text = ""
        for block in result.get("content", []):
            if block.get("type") == "text":
                text = block.get("text", "")
        log(f"    isError={result.get('isError')}")
        log(f"    payload={text[:220]}")

        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = {}
            failures.append("the error payload is not JSON")

        if payload.get("code") not in CODES:
            failures.append(f"unknown error code: {payload.get('code')!r}")

        if not payload.get("message"):
            failures.append("the error payload has no message")

        if not payload.get("remedy"):
            failures.append("the error payload has no remedy")

        if not payload.get("retryable") and not payload.get("needsReharvest"):
            failures.append(
                "the error payload says neither 'retryable' nor 'needsReharvest'")

        # The structured content must carry the same fields.
        structured = result.get("structuredContent")
        if not isinstance(structured, dict):
            failures.append("the result has no structuredContent")
        elif structured.get("code") != payload.get("code"):
            failures.append(
                f"structuredContent and text disagree: "
                f"{structured.get('code')} vs {payload.get('code')}")

        # --- 2) an unknown account must produce a structured error
        log("\n[2] gemini_chat pinned to an account that does not exist ...")
        result2 = call_raw(proc, "gemini_chat",
                           {"prompt": "ping", "account": "no-such-account"})
        if not result2.get("isError"):
            failures.append(f"isError was not set for an unknown account: {result2}")

        text2 = ""
        for block in result2.get("content", []):
            if block.get("type") == "text":
                text2 = block.get("text", "")
        log(f"    isError={result2.get('isError')} payload={text2[:160]}")

        # --- 3) the server must still work
        log("\n[3] a normal call after two failures ...")
        result3 = call_raw(proc, "gemini_chat", {"prompt": "Reply with exactly: OK"})
        if result3.get("isError"):
            failures.append(f"the server broke after two errors: {result3}")
        else:
            text3 = ""
            for block in result3.get("content", []):
                if block.get("type") == "text":
                    text3 = block.get("text", "")
            log(f"    reply={text3[:120]}")

    finally:
        stop(proc)

    return report(failures)


if __name__ == "__main__":
    raise SystemExit(main())
