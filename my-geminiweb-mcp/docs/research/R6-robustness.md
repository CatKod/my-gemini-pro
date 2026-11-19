# Robustness Design & Analysis for Local Gemini Web MCP Server

## Findings

1. **In .NET, `EnsureSuccessStatusCode()` throws immediately on HTTP 302**: An HTTP 302 response code lies outside the successful 200–299 range. When `HttpResponseMessage.EnsureSuccessStatusCode()` is called on an unhandled 3xx response, it throws an `HttpRequestException` with the exact message: `Response status code does not indicate success: 302 (Found).` (Source: https://learn.microsoft.com/en-us/dotnet/api/system.net.http.httpresponsemessage.ensuresuccessstatuscode).
2. **`HttpClient` auto-redirection suppresses 302 unless blocked or disabled**: When `AllowAutoRedirect = true` on `SocketsHttpHandler` or `HttpClientHandler`, .NET automatically follows 3xx redirects up to `MaxAutomaticRedirections` (default 50). If the destination endpoint returns 200 OK (even an HTML login page), the caller observes status 200. An unhandled 302 response code reaches application code only if: (a) `AllowAutoRedirect` is explicitly `false`, (b) the redirect attempts an insecure protocol downgrade from HTTPS to HTTP, (c) the `Location` header is absent or malformed, or (d) method conversion on POST requests causes redirection failure (Source: https://learn.microsoft.com/en-us/dotnet/api/system.net.http.socketshttphandler.allowautoredirect).
3. **Sending the full 30-cookie jar triggers Google's session-binding mismatch**: In modern desktop browsers, Google binds session credentials using Device Bound Session Credentials (DBSC) to hardware TPM keys. Presenting a complete browser cookie jar (30+ cookies including `__Host-*`, `SID`, `SSID`, `HSID`, `__Secure-3PSID`) from a headless runtime without matching hardware cryptographic signatures causes Google's edge gateway to issue an immediate HTTP 302 redirect to `https://accounts.google.com/CookieMismatch` (Derived from FACTS.md sections E and F.3, and Google Security Blog on DBSC: https://blog.google/technology/safety-security/reducing-cookie-theft-device-bound-session-credentials/).
4. **Only the minimal 2-cookie pair (`__Secure-1PSID` + `__Secure-1PSIDTS`) bypasses DBSC mismatch on API bootstrap**: Google's Gemini web application endpoint (`https://gemini.google.com/app`) allows headless bootstrap and returns the session token `SNlM0e` when presented with strictly the 2-cookie authentication pair. Presenting extra cookies (e.g. 31 or 35 cookies) triggers an immediate `CookieMismatch` redirect or `UNAUTHENTICATED` rejection (Derived from FACTS.md sections E and F.3).
5. **Session keep-alive currently sends the full cookie jar, inducing session poisoning**: In `SessionKeepAlive.cs`, the background maintenance loop executes `InitializeAsync(fullJar: true)`, transmitting the full cookie jar instead of the 2-cookie authentication pair. This matches the exact payload structure that produced `CookieMismatch` in measured probes C and D (Derived from FACTS.md sections C and F.3).
6. **The C# MCP server does not reload account configurations from disk at runtime**: `AccountPool.Load` executes only once during process boot. When external orchestrators (such as `orchestrator.orch_cli mcp-sync --apply`) update `%LOCALAPPDATA%\MyGeminiWebMcp\accounts.json`, the running MCP server retains stale in-memory cookies until the process is terminated and respawned (Derived from FACTS.md section A).
7. **Current health-check cooldowns are disproportionately long and stored in ephemeral RAM**: `AccountPool.cs` applies a hardcoded 60-minute cooldown (`AuthFailureCooldown = TimeSpan.FromMinutes(60)`) on any authentication error, and a 10-minute cooldown on general failures. Because transient 302 errors self-heal within ~5 minutes, a 60-minute penalty starves the entire account pool for an hour. Furthermore, cooldown state is tracked exclusively in volatile RAM dictionaries (`_lastAuthFailure`), causing complete state loss on process respawn (Derived from FACTS.md sections A and F.3).
8. **Full Jitter exponential backoff suppresses client synchronization and thundering herds**: Marc Brooker's distributed systems research demonstrated that adding uniform random jitter (`sleep = random(0, min(cap, base * 2^attempt))`) minimizes aggregate server load and retry contention compared to deterministic backoff or equal jitter, preventing synchronized request bursts when an external dependency recovers (Source: https://aws.amazon.com/blogs/architecture/exponential-backoff-and-jitter/).
9. **Circuit Breakers prevent cascading resource exhaustion and retry storms**: A standard three-state circuit breaker (Closed, Open, Half-Open) fails fast when upstream error thresholds are crossed, isolating degraded accounts without blocking execution threads or triggering external anti-abuse rate limits (Sources: https://martinfowler.com/bliki/CircuitBreaker.html and https://learn.microsoft.com/en-us/azure/architecture/patterns/circuit-breaker).
10. **OpenTelemetry semantic conventions mandate low-cardinality error attributes**: For HTTP client operations, `http.response.status_code` must record the exact integer response code, and `error.type` must record the low-cardinality status code string (e.g. `"302"`) or exception class name, excluding high-cardinality dynamic messages (Source: https://opentelemetry.io/docs/specs/semconv/http/http-spans/).
11. **Logging credentials, session identifiers, or full request payloads introduces critical exposure risks**: The OWASP Logging Cheat Sheet explicitly forbids recording raw authentication secrets, session cookies (`1PSID`, `1PSIDTS`), API keys, user input payloads, or authorization headers in application logs, mandating pseudonymization, masking, or cryptographic hashing (Source: https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html).

---

## 302 Hypotheses

The table below evaluates every plausible mechanism explaining why the running MCP server received HTTP 302 across all 4 accounts immediately following sync/restart, while standalone probes returned 200, and the MCP server self-healed after ~5 minutes with no changes.

| Hypothesis | Mechanism | Confirming Experiment | Likelihood | Cheap-to-Test? |
|---|---|---|---|---|
| **H1: Keep-Alive Full-Jar Poisoning (Candidate a)** | On startup, `SessionKeepAlive` fires `InitializeAsync(fullJar: true)` across all accounts. Sending 30+ cookies without DBSC hardware TPM attestation triggers Google's edge redirect to `accounts.google.com/CookieMismatch`. Google's security gateway places the GAIA session family in a transient quarantine / cooling-off penalty box (3–5 minutes) where subsequent requests receive 302 redirects. Once 5 minutes elapse without mismatched payloads, the penalty expires and 2-cookie requests succeed. | Using a standalone script, intentionally send the full 30-cookie jar to trigger `CookieMismatch`. Immediately follow with a 2-cookie request. Observe whether the 2-cookie request receives 302 for ~300s before recovering. In MCP code, change `fullJar: true` to `false` and verify if 302 is eliminated. | **High (85%)** | **Yes** (Python probe) |
| **H2: Adaptive Risk Scoring / Multi-Account Burst Throttling (Candidate d)** | On MCP startup, `SessionKeepAlive` loops through 4 accounts (4 GETs + 4 POSTs) followed immediately by `gemini_check` (4 GETs) in <2 seconds. All 12 requests hit Google's edge from one IP using .NET's `SocketsHttpHandler` TLS fingerprint (distinct JA3/JA4 from Chrome). Google anti-abuse heuristics flag the burst as automated scraping and issue an HTTP 302 challenge redirect. Google's token bucket decays over 300 seconds (5 min), after which the single check succeeds. | Issue 12 synthetic requests across 4 accounts in <1 second from a standalone C# script; observe if 302 occurs. Introduce a 3-second delay between account initializations in MCP; observe if 302 disappears on startup. | **High (80%)** | **Yes** (CLI batch script) |
| **H3: Concurrency Race & Thread-Unsafe `CookieJar` Mutation (Candidate c)** | On startup, `SessionKeepAlive` background tasks and `gemini_check` user requests interleave on the same accounts. If `CookieJar` internal storage (`_cookies` dictionary) is mutated by `_jar.Absorb(response)` while `ApplyCommonHeaders` is executing `_jar.ToHeader()`, unsynchronized dictionary access yields an empty or corrupted `Cookie` header string. Gemini returns HTTP 302 to `accounts.google.com/ServiceLogin` when `Cookie` header is empty. At t=5 min, keep-alive is sleeping (20-min cycle), allowing `gemini_check` to run un-contended. | Review `CookieJar.cs` for synchronization primitives. In a test harness, run parallel threads reading `ToHeader()` while concurrently writing to `Absorb()`. Log the exact outgoing `Cookie` header length on every request. | **Moderate-High (70%)** | **Yes** (Unit test / source review) |
| **H4: `RotateCookies` Server-Side Invalidation & Propagation Lag (Candidate b)** | `SessionKeepAlive` calls `RotateCookiesAsync`, POSTing to `accounts.google.com/RotateCookies`. Google's auth service rotates `__Secure-1PSIDTS`. During distributed synchronization across Google edge clusters (Spanner / GAIA cache), requests presenting the transitioning token receive a temporary 302 redirect. Alternatively, the rotation endpoint invalidated the old token and returned a new one that remained in memory and took 3–5 minutes to settle globally. | Temporarily disable `RotateCookiesAsync` in `SessionKeepAlive`. Execute `mcp-sync --apply` and restart MCP server. If 302 is completely absent, rotation propagation lag is confirmed. | **Moderate (45%)** | **Yes** (Toggle flag in code) |
| **H5: Sockets Connection Pooling & Sticky GFE Routing (Candidate e)** | `SocketsHttpHandler` pools TCP/TLS connections. If the initial socket was routed to an edge worker during an auth mismatch, Google Frontend (GFE) may bind that HTTP/2 connection to a sticky degraded session state. Alternatively, Happy Eyeballs connected over an IPv6 temporary address flagged by Google reputation. Once the connection pool idle timeout (default 2 minutes) or socket reset occurred, `HttpClient` established a fresh socket, resolving the 302. | Set `SocketsHttpHandler.PooledConnectionLifetime = TimeSpan.Zero` (forcing a new socket on each request) and test with IPv6 disabled. If 302 duration drops to zero, connection reuse is responsible. | **Low-Moderate (30%)** | **Yes** (HttpClient config) |
| **H6: Client Clock Skew & Timestamp Freshness Check (Candidate f)** | `__Secure-1PSIDTS` embeds a cryptographic timestamp. If local system time drifted relative to Google's server time, Google edge rejected the token as future-dated or desynchronized, issuing a 302 redirect. After 5 minutes, local time aligned with the valid acceptance window. | Query local clock offset via NTP against `time.google.com` (`w32tm /stripchart /computer:time.google.com`). Artificially skew local time by +3 minutes and observe if 302 is immediately reproduced. | **Low (10%)** (Killed by fact that Python probe succeeded at the exact same minute) | **Yes** (NTP query) |

---

## Recommended Resilience Design

### 1. Three-Tier Silent Redirect & Logout Detection

Standard `HttpClient` configurations fail silently because `AllowAutoRedirect = true` chases redirects to `accounts.google.com` and returns HTTP 200 with an HTML login page, while `EnsureSuccessStatusCode()` blindly throws generic 302 exceptions when auto-redirect is false.

The client must implement a multi-layer detection pipeline:

```
[Outbound Request to gemini.google.com/app]
                   │
                   ▼
       [HTTP Response Received]
                   │
         Is Status 3xx (Redirect)?
        ┌──────────┴──────────┐
       YES                    NO
        │                     │
 Inspect Location Header:    Inspect Status Code:
 - accounts.google.com       - 200 OK:
   /CookieMismatch           - Verify "SNlM0e" token present
   ──> SessionPoisonedException   (regex / substring)
 - accounts.google.com       - If SNlM0e missing:
   /ServiceLogin               Check HTML body for:
   ──> SessionExpiredException   "<title>Google Accounts</title>"
 - gemini.google.com/*         ──> SilentAuthRedirectException
   ──> Safe to follow          - 429: RateLimitedException
                               - 5xx: TransientServerException
```

#### Layer 1: Redirect Interception (Explicit Domain Boundary Enforcement)
- Configure `AllowAutoRedirect = false` on the primary HTTP handler.
- When status code is `301`, `302`, `303`, or `307`:
  - Inspect the `Location` response header:
    - **Target Host `accounts.google.com` AND Path `/CookieMismatch`**: Throw `SessionPoisonedException`. Indicates full-jar or session desynchronization. Triggers a 5-minute quarantine.
    - **Target Host `accounts.google.com` AND Path `/ServiceLogin` or `/InteractiveLogin`**: Throw `SessionExpiredException`. Indicates dead session cookies requiring re-harvest.
    - **Target Host `gemini.google.com`**: Safe internal redirect (e.g. `/` to `/app`). Manually follow up to a maximum of 3 hops, re-attaching the minimal 2-cookie header.

#### Layer 2: Final URI Verification (Fallback when Auto-Redirect is active)
- If auto-redirect is enabled by middleware:
  - Inspect `response.RequestMessage.RequestUri`:
  - If `RequestUri.Host != "gemini.google.com"`, an cross-domain redirect occurred.
  - Classify based on `RequestUri.AbsolutePath` matching Layer 1 criteria.

#### Layer 3: Payload & Token Affirmation
- Even when HTTP status is `200 OK` and Host is `gemini.google.com`:
  - Affirmative check: Verify that `Extract(body, "SNlM0e")` returns a non-empty string.
  - Negative marker check: If `SNlM0e` is missing, inspect the first 4KB of the response body:
    - Presence of `data-p="CookieMismatch"` or `action="https://accounts.google.com"` indicates a silent redirect served as 200. Throw `SilentAuthRedirectException`.
    - If no auth markers exist but `SNlM0e` is missing, throw `GeminiMarkupChangedException` (distinguishing DOM layout changes from authentication loss).

---

### 2. Retry Policy (Per-Request Level)

For interactive AI agent calls, retry behavior must balance fast transient recovery against user latency bounds.

- **Algorithm**: Full Jitter Exponential Backoff (AWS Architecture Blog standard):
  $$\text{SleepDuration} = \text{UniformRandom}(0, \min(\text{MaxDelay}, \text{BaseDelay} \times 2^{\text{attempt} - 1}))$$
- **Parameters**:
  - `BaseDelay`: **1.5 seconds** (1500 ms)
  - `MaxDelay`: **15.0 seconds** (15000 ms)
  - `MaxRetries`: **3 attempts** (Total maximum backoff delay $\approx 1.5 + 3.0 + 6.0 = 10.5$ seconds)
- **Applicable Errors**:
  - Transport errors: `HttpRequestException` (connection reset, DNS glitch, TLS handshake drop).
  - Transient HTTP status codes: `500 Internal Server Error`, `502 Bad Gateway`, `503 Service Unavailable`, `504 Gateway Timeout`.
  - Rate limiting: `429 Too Many Requests` (respecting `Retry-After` header if present, capped at 30 seconds).
- **Non-Retryable Errors**:
  - `SessionExpiredException` (immediate failure; do not hammer the login page).
  - `SessionPoisonedException` (hand off directly to Circuit Breaker quarantine; retrying immediately prolongs Google's quarantine).
  - `400 Bad Request` or `401 Unauthorized`.

---

### 3. Circuit Breaker Policy (Per-Account Level)

To prevent knocking out accounts for 60 minutes when a 5-minute self-healing event occurs, implement a multi-tier Circuit Breaker:

```mermaid
stateDiagram-v2
    [*] --> Closed
    
    Closed --> DegradedQuarantine : 302 CookieMismatch / Burst Error
    Closed --> AuthExpired : 302 ServiceLogin / Hard Auth Death
    Closed --> TransientOpen : 3x Consecutive 5xx / Network Drops
    
    DegradedQuarantine --> Probing : Timer Expires (300s / 5m)
    TransientOpen --> Probing : Timer Expires (30s)
    AuthExpired --> Probing : mcp-sync event / 3600s poll
    
    Probing --> Closed : Probe Returns 200 + SNlM0e
    Probing --> DegradedQuarantine : Probe Gets 302 (Fails)
    Probing --> AuthExpired : Probe Gets Hard Login / Fail count >= 3
```

- **Breaker States**:
  - **Closed**: Account is healthy and accepts user requests.
  - **Open (Degraded Quarantine)**: Account received an ambiguous 302 or `CookieMismatch`. Fast-fails incoming user requests with `AccountTemporarilyUnavailableException`.
  - **Open (Auth Expired)**: Account confirmed dead (`ServiceLogin`). Fast-fails with `AccountReharvestRequiredException`.
  - **Half-Open (Probing)**: Exactly 1 trial probe request permitted through.

- **Parameters**:
  - `FailureThreshold`: **3 consecutive failures** within a 60-second sampling window.
  - `DegradedQuarantineDuration`: **300 seconds (5 minutes)**. Matches Google's observed self-healing recovery window in FACTS.md F.3.
  - `TransientFailureDuration`: **30 seconds** (for network drops and 5xx errors).
  - `AuthExpiredDuration`: **3600 seconds (60 minutes)** fallback OR until an external file-change event on `%LOCALAPPDATA%\MyGeminiWebMcp\accounts.json`.
  - `HalfOpenTestRequests`: **1 probe request** (calling `InitializeAsync(fullJar: false)` with strictly 2 cookies).

- **Global Pool Guard (Anti-Cascade)**:
  - If $\ge 75\%$ of accounts in the pool trip their breakers within 60 seconds, trip the **Global Pool Breaker**.
  - Action: Immediately suspend background `SessionKeepAlive` execution across all accounts for 300 seconds to prevent hammering Google's edge.

---

### 4. Per-Account Health State Machine

The current MCP server marks an account dead for 60 minutes on any auth failure. The corrected state machine defines explicit, differentiated states and recovery transitions:

| Current State | Trigger / Event | Guard Condition | Next State | Action / Side Effect |
|---|---|---|---|---|
| `UNINITIALIZED` | Startup / Reload | Pool file loaded | `PROBING` | Dispatch initial 2-cookie probe. |
| `PROBING` | HTTP 200 + `SNlM0e` | Token non-empty | `HEALTHY` | Reset failure counters; mark healthy. |
| `PROBING` | HTTP 302 to `CookieMismatch` | Attempt count = 1 | `DEGRADED_QUARANTINE` | Set quarantine timer = 300s (5 min). |
| `PROBING` | HTTP 302 to `ServiceLogin` | Location is login portal | `AUTH_EXPIRED` | Set `needsReharvest = true`; notify orchestrator. |
| `PROBING` | Network / 5xx error | Failure count < 3 | `DEGRADED_QUARANTINE` | Set transient timer = 30s. |
| `HEALTHY` | Request Success (200) | `SNlM0e` valid | `HEALTHY` | Update `LastUsedUtc`. |
| `HEALTHY` | HTTP 302 (Any redirect) | Location $\ne$ `gemini.google.com` | `DEGRADED_QUARANTINE` | Trip breaker; set timer = 300s; log sanitized redirect. |
| `HEALTHY` | HTTP 429 / Quota exhausted | Credits == 0 | `RATE_LIMITED` | Set timer = until `reset` header or 15 minutes. |
| `DEGRADED_QUARANTINE` | Timer Expired (300s) | No ongoing requests | `PROBING` | Dispatch 1 isolated 2-cookie test probe. |
| `RATE_LIMITED` | Timer Expired / Reset time | Clock $\ge$ ResetUtc | `HEALTHY` | Restore account to active rotation. |
| `AUTH_EXPIRED` | File system event | `accounts.json` modified | `UNINITIALIZED` | Reload pool from disk; trigger probe. |
| `AUTH_EXPIRED` | Fallback timer (3600s) | No file update received | `PROBING` | Low-frequency re-verification probe. |

---

## Observability Spec

The MCP server is distributed as a NuGet package consumed by headless AI agents across sessions. Logs must provide deterministic diagnostics for automated agent ingestion while strictly preventing credential leakage into transcripts, context windows, or git repositories.

### 1. Data Redaction Rules

| Category | Policy | Rule & Implementation |
|---|---|---|
| **Session Cookies (`1PSID`, `1PSIDTS`)** | **NEVER LOG RAW** | Mask to fingerprint: Log presence (`true/false`), string length, and last 6 characters only (e.g. `psid_fp: "...9Dcv9"`). Header string replacement: replace `Cookie: .*` with `Cookie: [REDACTED; count=2]`. |
| **Passwords & DPAPI Secrets** | **NEVER LOG** | Strip entirely. Passwords must never enter logging scopes or exception arguments. |
| **User Payloads & Chat Prompts** | **NEVER LOG CONTENT** | Log prompt character length and attachment metadata (MIME type, byte count). Never log prompt text or returned text. |
| **URL Query Strings** | **STRIP TO ORIGIN + PATH** | Google redirect URLs embed sensitive continuation tokens (e.g. `continue=https%3A%2F%2F...`). Strip all query parameters before logging: `https://accounts.google.com/ServiceLogin?continue=...` $\rightarrow$ `https://accounts.google.com/ServiceLogin`. |
| **Authorization Headers** | **NEVER LOG** | Mask to `Authorization: [REDACTED]`. |
| **Set-Cookie Headers** | **NAME ONLY** | Log cookie names returned by the server (e.g. `set_cookies: ["__Secure-1PSIDTS", "NID"]`), never their values. |

---

### 2. Structured Log Format (JSON Lines / NDJSON)

All events must emit single-line JSON conforming to OpenTelemetry HTTP Client semantic conventions.

#### Schema Definition

```json
{
  "timestamp": "2026-11-19T15:30:00.1234567Z",
  "level": "INFO|WARN|ERROR",
  "component": "MyGeminiWebMcp.Client",
  "event": "session_init | redirect_intercepted | circuit_trip | state_transition | probe_result",
  "account": "string (account identifier)",
  "http": {
    "method": "GET | POST",
    "url_host": "gemini.google.com",
    "url_path": "/app",
    "status_code": 302,
    "duration_ms": 342,
    "redirect_host": "accounts.google.com",
    "redirect_path": "/CookieMismatch",
    "cookie_header_count": 2
  },
  "auth": {
    "has_psid": true,
    "has_psidts": true,
    "psid_fp": "...9Dcv9",
    "psidts_fp": "...SlI",
    "token_extracted": false,
    "set_cookie_names": ["__Secure-1PSIDTS", "NID"]
  },
  "state_machine": {
    "account": "kimperiod0126",
    "previous_state": "HEALTHY",
    "new_state": "DEGRADED_QUARANTINE",
    "reason": "RedirectToCookieMismatch",
    "cooldown_seconds": 300
  },
  "error": {
    "type": "SessionPoisonedException",
    "message": "Server redirected to accounts.google.com/CookieMismatch. Quarantine applied for 300s."
  }
}
```

#### Diagnostic Log Examples

**1. Intercepted 302 Mismatch (Transient Quarantine Trigger):**
```json
{"timestamp":"2026-11-19T15:10:02.104Z","level":"WARN","component":"GeminiWebClient","event":"redirect_intercepted","account":"kimperiod0126","http":{"method":"GET","url_host":"gemini.google.com","url_path":"/app","status_code":302,"duration_ms":210,"redirect_host":"accounts.google.com","redirect_path":"/CookieMismatch","cookie_header_count":30},"auth":{"has_psid":true,"has_psidts":true,"psid_fp":"...9Dcv9","psidts_fp":"...SlI","token_extracted":false},"state_machine":{"account":"kimperiod0126","previous_state":"HEALTHY","new_state":"DEGRADED_QUARANTINE","reason":"CookieMismatchDetected","cooldown_seconds":300},"error":{"type":"SessionPoisonedException","message":"Full-jar request triggered CookieMismatch redirect."}}
```

**2. Probe Recovery Event (Self-Healing at t = 5 min):**
```json
{"timestamp":"2026-11-19T15:15:02.450Z","level":"INFO","component":"AccountPool","event":"state_transition","account":"kimperiod0126","http":{"method":"GET","url_host":"gemini.google.com","url_path":"/app","status_code":200,"duration_ms":420,"cookie_header_count":2},"auth":{"has_psid":true,"has_psidts":true,"psid_fp":"...9Dcv9","psidts_fp":"...SlI","token_extracted":true},"state_machine":{"account":"kimperiod0126","previous_state":"PROBING","new_state":"HEALTHY","reason":"ProbeSuccessTokenFound","cooldown_seconds":0}}
```

**3. Hard Authentication Death (Expired Session Requiring Re-Harvest):**
```json
{"timestamp":"2026-11-19T15:20:11.890Z","level":"ERROR","component":"GeminiWebClient","event":"redirect_intercepted","account":"meobo930","http":{"method":"GET","url_host":"gemini.google.com","url_path":"/app","status_code":302,"duration_ms":195,"redirect_host":"accounts.google.com","redirect_path":"/ServiceLogin","cookie_header_count":2},"auth":{"has_psid":true,"has_psidts":true,"psid_fp":"...7Abc1","psidts_fp":"...XyZ","token_extracted":false},"state_machine":{"account":"meobo930","previous_state":"PROBING","new_state":"AUTH_EXPIRED","reason":"RedirectToServiceLogin","cooldown_seconds":3600},"error":{"type":"SessionExpiredException","message":"Permanent authentication loss. Re-harvest required."}}
```

---

## Next Experiments

The following ordered local experiments isolate and confirm each candidate mechanism without modifying production source code.

### Experiment 1: The Full-Jar Poisoning & 5-Minute Quarantine Test (Validates H1)
- **Objective**: Prove whether sending the full 30-cookie jar puts Google's server-side session into an immediate 3–5 minute quarantine that causes subsequent 2-cookie requests to fail with HTTP 302.
- **Execution**: Run the following Python script from the workspace terminal:

```python
# test_h1_poisoning.py
import time, json, urllib.request

pool_path = r"%LOCALAPPDATA%\MyGeminiWebMcp\accounts.json"
with open(pool_path.replace("%LOCALAPPDATA%", "C:\\Users\\kimvi\\AppData\\Local"), "r") as f:
    data = json.load(f)
acc = data["accounts"][0]

url = "https://gemini.google.com/app"
headers_2auth = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/145.0.0.0 Safari/537.36",
    "Cookie": f"__Secure-1PSID={acc['psid']}; __Secure-1PSIDTS={acc['psidts']}"
}

# Step 1: Baseline 2-cookie check
req = urllib.request.Request(url, headers=headers_2auth)
opener = urllib.request.build_opener(urllib.request.HTTPRedirectHandler())
resp = opener.open(req)
print(f"Step 1 Baseline: final_url={resp.geturl()} status={resp.status}")

# Step 2: Send Full Jar (Simulating keep-alive InitializeAsync(fullJar: true))
# Read full jar from orchestrator profile or construct dummy extra cookies
headers_full = dict(headers_2auth)
headers_full["Cookie"] += "; SID=dummy_sid; SSID=dummy_ssid; __Secure-3PSID=dummy_3psid"
req_full = urllib.request.Request(url, headers=headers_full)
try:
    resp_full = opener.open(req_full)
    print(f"Step 2 FullJar: final_url={resp_full.geturl()}")
except Exception as e:
    print(f"Step 2 FullJar Error: {e}")

# Step 3: Immediately poll with clean 2-cookie header every 30s for 6 minutes
print("Step 3: Polling clean 2-cookie header every 30 seconds...")
for i in range(12):
    time.sleep(30)
    try:
        r = opener.open(urllib.request.Request(url, headers=headers_2auth))
        has_token = "SNlM0e" in r.read().decode("utf-8", errors="ignore")
        print(f"[{i*30+30}s] final_url={r.geturl()} SNlM0e={has_token}")
        if has_token:
            print("RECOVERED TO HEALTHY!")
            break
    except Exception as ex:
        print(f"[{i*30+30}s] Error: {ex}")
```

- **Proof**: If Step 2 redirects to `accounts.google.com/CookieMismatch` and Step 3 shows `final_url` redirecting to `accounts.google.com` for 3–5 minutes before returning to `gemini.google.com/app` with `SNlM0e=True`, **H1 is 100% confirmed**.

---

### Experiment 2: Inspection of Actual HTTP 302 `Location` in C# (Validates H1/H2 & Client Handler)
- **Objective**: Discover the exact `Location` header returned to .NET when the MCP server threw `Response status code does not indicate success: 302 (Found)`.
- **Execution**: Run via PowerShell using .NET interactive or temporary console test:

```powershell
# probe_redirect_location.ps1
$pool = Get-Content "$env:LOCALAPPDATA\MyGeminiWebMcp\accounts.json" | ConvertFrom-Json
$acc = $pool.accounts[0]

$handler = [System.Net.Http.SocketsHttpHandler]::new()
$handler.AllowAutoRedirect = $false
$client = [System.Net.Http.HttpClient]::new($handler)

$msg = [System.Net.Http.HttpRequestMessage]::new([System.Net.Http.HttpMethod]::Get, "https://gemini.google.com/app")
$msg.Headers.TryAddWithoutValidation("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/145.0.0.0 Safari/537.36")
$msg.Headers.TryAddWithoutValidation("Cookie", "__Secure-1PSID=$($acc.psid); __Secure-1PSIDTS=$($acc.psidts)")

$resp = $client.SendAsync($msg).GetAwaiter().GetResult()
Write-Host "StatusCode:" $resp.StatusCode
Write-Host "Location:" $resp.Headers.Location
```

- **Proof**: If `StatusCode` is 302 and `Location` is `https://accounts.google.com/CookieMismatch`, H1 is substantiated. If `Location` points to `accounts.google.com/InteractiveLogin` or challenge URL, H2 (risk score) is substantiated.

---

### Experiment 3: Concurrency Race Test on `CookieJar` (Validates H3)
- **Objective**: Verify whether parallel access to `CookieJar.Absorb()` and `CookieJar.ToHeader()` causes dictionary corruption or empty cookie generation.
- **Execution**: In a C# test harness or standalone script:

```csharp
// ConcurrencyStressTest.cs
var jar = new CookieJar();
jar.Add("__Secure-1PSID", "test_psid");
jar.Add("__Secure-1PSIDTS", "test_psidts");

bool sawEmptyHeader = false;
var cts = new CancellationTokenSource(TimeSpan.FromSeconds(5));

var readTask = Task.Run(() => {
    while (!cts.Token.IsCancellationRequested) {
        var hdr = jar.ToHeader(onlyAuth: true);
        if (string.IsNullOrEmpty(hdr)) sawEmptyHeader = true;
    }
});

var writeTask = Task.Run(() => {
    while (!cts.Token.IsCancellationRequested) {
        // Simulate Absorb adding cookies from response
        jar.Add("NID", "511=" + Guid.NewGuid());
        jar.Add("SNlM0e", Guid.NewGuid().ToString());
    }
});

Task.WaitAll(readTask, writeTask);
Console.WriteLine($"Saw empty header during concurrent read/write: {sawEmptyHeader}");
```

- **Proof**: If `sawEmptyHeader == true` or an `InvalidOperationException: Collection was modified` is caught, **H3 is confirmed** as a source of intermittent 302 redirects.

---

### Experiment 4: Multi-Account Burst Rate Test (Validates H2)
- **Objective**: Determine whether firing 12 concurrent requests across 4 accounts from .NET SocketsHttpHandler triggers Google edge rate limiting.
- **Execution**: Run a PowerShell script sending 12 parallel requests using .NET `HttpClient` within a 1-second window:

```powershell
# burst_test.ps1
$pool = Get-Content "$env:LOCALAPPDATA\MyGeminiWebMcp\accounts.json" | ConvertFrom-Json
$accounts = $pool.accounts

$jobs = @()
foreach ($acc in $accounts) {
    for ($i = 0; $i -lt 3; $i++) {
        $jobs += Start-ThreadJob -ScriptBlock {
            param($psid, $psidts)
            $handler = [System.Net.Http.SocketsHttpHandler]::new()
            $handler.AllowAutoRedirect = $false
            $c = [System.Net.Http.HttpClient]::new($handler)
            $req = [System.Net.Http.HttpRequestMessage]::new("GET", "https://gemini.google.com/app")
            $req.Headers.TryAddWithoutValidation("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/145.0.0.0 Safari/537.36")
            $req.Headers.TryAddWithoutValidation("Cookie", "__Secure-1PSID=$psid; __Secure-1PSIDTS=$psidts")
            $r = $c.SendAsync($req).GetAwaiter().GetResult()
            [PSCustomObject]@{ Status = [int]$r.StatusCode; Location = $r.Headers.Location.ToString() }
        } -ArgumentList $acc.psid, $acc.psidts
    }
}
$results = $jobs | Wait-Job | Receive-Job
$results | Group-Object Status, Location | Select-Object Count, Name
```

- **Proof**: If the initial requests return 200 while later requests in the burst return 302, **H2 is confirmed**.

---

### Experiment 5: Autonomous Re-Harvest Probe in Dedicated Profile (Validates FACTS.md F.4 Open Question)
- **Objective**: Determine if the dedicated Chrome profile can renew an expired or missing `__Secure-1PSID` without user interaction.
- **Execution**: Run Python CDP against `%LOCALAPPDATA%\OrchestratorChrome\kimperiod0126`:

```powershell
python -c "from orchestrator.cookie_sync import ChromeSession, sync; print(sync('kimperiod0126'))"
```

- **Proof**: Verify whether `__Secure-1PSID` is updated in `pools/kimperiod0126.json` without displaying a password or consent prompt.
