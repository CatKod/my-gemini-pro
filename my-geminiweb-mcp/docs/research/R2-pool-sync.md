# Architectural Research: Cookie Pool Synchronization Between C# MCP Server and Python Orchestrator

## Findings

1. **Lost Update / Stale Overwrite Race (Derived from FACTS.md §A, §C):** The C# MCP server (`MyGeminiWebMcp`) loads `%LOCALAPPDATA%\MyGeminiWebMcp\accounts.json` into RAM once at startup (`AccountPool.Load`). It has no runtime reload method. Meanwhile, its `SessionKeepAlive` background loop runs every 5–240 minutes (nominal 20 min) and writes to disk via `pool.Save()` on cookie rotation, health state change, or failure. When the Python orchestrator updates `accounts.json` on disk, C#'s in-memory pool remains stale. When C# next calls `pool.Save()`, it serializes its stale in-memory state and blindly overwrites `accounts.json`, erasing Python's updates and producing the symptom "the sync ran but the values still don't match."
2. **In-Memory Lockout Traps (Derived from FACTS.md §A, §C):** When authentication fails, C# records failure timestamps in in-memory dictionaries: `_lastFailure` (10-minute cooldown) and `_lastAuthFailure` (60-minute cooldown). `IsHealthy()` skips the account for 60 minutes. Because cooldowns live in RAM and are never cleared by file updates, external updates on disk are ignored by C# until the process is terminated.
3. **Session Poisoning via Full-Jar Keep-Alive (Derived from FACTS.md §B, §C, §F.3):** FACTS.md probe testing confirmed that sending full cookie jars (30+ cookies) to Gemini endpoints results in HTTP 302 redirects to `accounts.google.com/CookieMismatch` due to Google session binding, whereas sending strictly the 2-cookie pair (`__Secure-1PSID` and `__Secure-1PSIDTS`) yields HTTP 200. `SessionKeepAlive.cs` explicitly calls `InitializeAsync(fullJar: true)`, causing transient 302 redirects, triggering `GeminiAuthException`, invoking `MarkAuthFailed()`, and locking out valid accounts.
4. **Windows File Sharing Violations and Partial Reads (Source: [Microsoft Learn: FileStream / FileShare](https://learn.microsoft.com/en-us/dotnet/api/system.io.fileshare) and [File.ReadAllText](https://learn.microsoft.com/en-us/dotnet/api/system.io.file.readalltext)):** .NET's `File.ReadAllText` and `File.WriteAllText` open streams with `FileShare.Read`. When Python writes directly to `accounts.json` using standard file truncation (`open(..., 'w')` or `Path.write_text()`), concurrent access by C# raises `System.IO.IOException: The process cannot access the file because it is being used by another process`. If read during truncation, C# receives 0 bytes or truncated JSON, causing `JsonNode.Parse` to return `null` and defaulting to an empty pool (`new AccountPool(path, [])`), risking total pool data loss on subsequent save.
5. **Atomic File Replacement Mechanics on Windows (Source: [Microsoft Learn: MoveFileExW](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-movefileexw), [.NET File.Move](https://learn.microsoft.com/en-us/dotnet/api/system.io.file.move), and [Python os.replace](https://docs.python.org/3/library/os.html#os.replace)):** Both Python `os.replace(src, dst)` and .NET `File.Move(source, dest, overwrite: true)` map to the Win32 API `MoveFileExW` with flag `MOVEFILE_REPLACE_EXISTING` (`0x1`). When `src` and `dst` reside on the same filesystem volume, this performs an atomic directory metadata swap on NTFS. Concurrent readers observe either the complete previous file or the complete new file, never a partial write. However, if the destination file is open without `FILE_SHARE_DELETE`, `MoveFileExW` fails with a sharing violation (`ERROR_SHARING_VIOLATION`), necessitating retry logic with backoff.
6. **Defects of `FileSystemWatcher` for Config Reloads (Source: [Microsoft Learn: FileSystemWatcher](https://learn.microsoft.com/en-us/dotnet/api/system.io.filesystemwatcher)):** Using `FileSystemWatcher` to detect external config changes on Windows suffers from three architectural flaws:
   - *Missed Events on Atomic Replace:* When a writer uses the standard temp-file + `MoveFileExW` atomic replace pattern, Windows fires `Renamed` (from `.tmp` to target) and `Deleted` (old target handle), NOT `Changed`. Watchers filtering only for `NotifyFilters.LastWrite` or `WatcherChangeTypes.Changed` completely miss atomic saves.
   - *Premature Event Firing:* `Renamed` or `Changed` fires while the writing process may still hold file handle locks, causing immediate read attempts to throw `IOException`.
   - *Buffer Overflows:* Rapid updates or directory contention cause `InternalBufferOverflowException` (buffer is 4 KB to 64 KB non-paged memory), silently dropping change events.
7. **Negligible Cost of Just-In-Time (JIT) Parse (Source: [Microsoft Learn: File.GetLastWriteTimeUtc](https://learn.microsoft.com/en-us/dotnet/api/system.io.file.getlastwritetimeutc)):** Checking `File.GetLastWriteTimeUtc(path)` is a fast Win32 `GetFileAttributesEx` metadata query taking <1 microsecond. For a 5-account JSON configuration (~2–4 KB), parsing via `JsonNode.Parse` takes ~50 microseconds in .NET 10 AOT. Checking file timestamps on demand before each tool invocation introduces undetectable latency (<0.1 ms) while providing guaranteed freshness.
8. **Loopback HTTP Bridge Already Running in C# (Derived from FACTS.md §D):** `MyGeminiWebMcp` already runs a background `HttpListener` bridge (`CookieBridge.cs`) bound to `http://127.0.0.1:9478` (or next free port up to 9497). It writes a discovery file (`token.json` / bridge config) with its active port and bearer token for the browser extension. This bridge provides an existing in-process IPC channel capable of accepting cookie updates directly into C# memory without file polling.
9. **Dual-Master Split-Brain Anti-Pattern (Derived from FACTS.md §A, §E):** Maintaining separate files (`my-geminiweb-orchestrator/pools/<name>.json` vs `%LOCALAPPDATA%\MyGeminiWebMcp\accounts.json`) creates a distributed dual-master state where neither process knows the other's status. Since `MyGeminiWebMcp` is distributed via NuGet as an independent tool, it cannot depend on repository-local orchestrator paths.
10. **MCP Stdio Lifecycle Penalty (Source: [MCP Specification: Lifecycle](https://modelcontextprotocol.io/specification/2024-11-05/server/lifecycle)):** MCP clients (Cursor, Claude Desktop) manage stdio server processes directly. Killing `my-geminiweb-mcp.exe` closes stdin/stdout abruptly, throwing connection drop errors in the active chat session and triggering a ~10-second respawn backoff during which any agent tool calls fail. Cookie synchronization must occur entirely in-process without process termination.

---

## Recommended Design

### Pattern Overview: Single Source of Truth (SSOT) with Push-Primary IPC and Lazy JIT File Fallback

The architecture eliminates `pools/<name>.json` and establishes `%LOCALAPPDATA%\MyGeminiWebMcp\accounts.json` as the Single Source of Truth. Synchronization uses **Push-Primary IPC** when the MCP server is active, and **Atomic File Writes with Optimistic Concurrency Control (OCC)** with **Just-In-Time (JIT) File Reloading** when it is offline or when manual edits occur.

```
+----------------------------------------------------------------------------------------------------+
|                                    RECOMMENDED ARCHITECTURE                                        |
|                                                                                                    |
|  [ Python Orchestrator ]                                                                           |
|   (CDP Harvest / Auto-login)                                                                       |
|          |                                                                                         |
|          | 1. Try Push (HTTP POST /api/cookies)                                                    |
|          +--------------------------------------------+                                            |
|          |                                            |                                            |
|     (Bridge Alive?)                                   |                                            |
|       /          \                                    |                                            |
|    [YES]        [NO] (MCP server offline)             v                                            |
|      |            \                          [ C# MCP Server: MyGeminiWebMcp ]                     |
|      |             +--> 2. Atomic File Write            * CookieBridge (port 9478+)                |
|      |                  (temp file + os.replace)        * AccountPool (RAM)                        |
|      |                  to accounts.json                      |                                    |
|      |                           |                            | On push:                           |
|      v                           v                            +- Update RAM immediately            |
|  Receive 200 OK          [ File on Disk ]                     +- Clear _lastAuthFailure cooldown   |
|  (RAM updated;           %LOCALAPPDATA%\...\accounts.json     +- Save atomic to disk               |
|   0s delay;                      ^                            |                                    |
|   no restart)                    |                            | On tool call / keep-alive:         |
|                                  +----------------------------+ JIT ReloadIfChanged() check        |
|                                    Check LastWriteTimeUtc &     (Picks up offline file edits)      |
|                                    version before tool run                                         |
+----------------------------------------------------------------------------------------------------+
```

### 1. File Ownership and Storage Authority
- **Authoritative File:** `%LOCALAPPDATA%\MyGeminiWebMcp\accounts.json`.
- **Deprecation:** Remove `my-geminiweb-orchestrator/pools/*.json` and the manual `mcp-sync --apply` CLI. Python's CDP sync module writes directly to the authoritative state.
- **Runtime Ownership:**
  - *When C# MCP server is running:* C# is the authoritative file manager. External writers (Python orchestrator, browser extension) push updates via the loopback HTTP bridge. C# applies updates to RAM under a mutex and flushes to disk.
  - *When C# MCP server is stopped:* Python writes directly to `%LOCALAPPDATA%\MyGeminiWebMcp\accounts.json` using the Atomic Write Protocol.

### 2. Versioned Schema & Optimistic Concurrency Control (OCC)
Add monotonic version counters and ISO 8601 UTC timestamps to `accounts.json`:

```json
{
  "version": 42,
  "updatedAt": "2026-11-19T08:15:30.123456Z",
  "lastWriter": "orchestrator-cdp",
  "accounts": [
    {
      "name": "kimperiod0126",
      "email": "kimperiod0126@gmail.com",
      "psid": "g.a000EwmjuCd2ljGbS9...",
      "psidts": "sidts-CjYBnJZzarFF8J...",
      "cookieVersion": 15,
      "lastRefreshed": "2026-11-19T08:15:30.123456Z",
      "cookies": {}
    }
  ]
}
```

- **Conflict Prevention:** When C# prepares to write disk state (e.g., from `SessionKeepAlive` or `UpdateCookies`), it checks the file's current on-disk `version` / `LastWriteTimeUtc`. If on-disk version > in-memory base version, an external write occurred: C# aborts the write, invokes `Reload()`, merges non-conflicting fields, increments `version`, and writes back.

### 3. Atomic Write Contract on Windows NTFS
Every write operation (Python or C#) must follow this exact four-step protocol:
1. **Staging:** Write full JSON payload to a temporary file in the **same directory** as `accounts.json` (e.g., `accounts.json.tmp.<pid>_<uuid>`). Placing the temp file in the same directory guarantees it resides on the same NTFS volume.
2. **Flush:** Flush buffers to physical disk (`FileStream.Flush(flushToDisk: true)` in C#, `os.fsync(f.fileno())` in Python) and close file handles.
3. **Atomic Swap:** Execute atomic directory entry swap:
   - Python: `os.replace(temp_path, final_path)`
   - C#: `File.Move(temp_path, final_path, overwrite: true)` (maps to `MoveFileExW` with `MOVEFILE_REPLACE_EXISTING`).
4. **Transient Lock Retry:** Wrap the swap in a 3-iteration retry loop with exponential jittered backoff (25ms, 75ms, 150ms) to transparently absorb transient `ERROR_SHARING_VIOLATION` if a backup or antivirus process momentarily touches the target file.

### 4. Dynamic Reader Reload (Eliminating Process Restart)
To eliminate the requirement to restart `my-geminiweb-mcp.exe`:
- **Push Endpoint in C# Bridge:** Add route `POST /api/cookies` to `CookieBridge.cs` (authenticated via existing `token.json` bearer token).
  - Payload: `{"account": "name", "psid": "...", "psidts": "..."}`.
  - Action: Update in-memory `AccountConfig`, clear `_lastAuthFailure[account]` and `_lastFailure[account]`, invoke `SaveAtomic()`, return `{"ok": true}`.
- **Just-In-Time (JIT) `ReloadIfChanged()` Check:**
  - In `AccountPool.cs`, store `_lastLoadedWriteUtc` and `_lastLoadedVersion`.
  - At the entry point of every MCP tool call (`gemini_chat`, `gemini_models`, `gemini_check`) and before every `SessionKeepAlive` iteration, execute `ReloadIfChanged()`.
  - If `File.GetLastWriteTimeUtc(path) > _lastLoadedWriteUtc`:
    1. Re-read and parse `accounts.json` into a new temporary account list.
    2. For each account where `psid` or `psidts` changed, immediately remove the account from `_lastAuthFailure` and `_lastFailure`.
    3. Atomically swap the in-memory accounts list reference under a thread lock.
- **Fix Keep-Alive Poisoning:** In `SessionKeepAlive.cs`, change `InitializeAsync(fullJar: true)` to `InitializeAsync(fullJar: false)`. Facts prove sending only the 2 auth cookies succeeds (HTTP 200), whereas full-jar requests land on `CookieMismatch` and poison the session.

---

### Sequence Diagram: Push-Primary Sync with Resilient JIT Fallback

#### Scenario A: MCP Server is Running (Fast In-Process Push)
```
[ Python Orchestrator ]      [ C# CookieBridge ]     [ C# AccountPool (RAM) ]   [ Disk: accounts.json ]
        |                             |                         |                         |
        | 1. Harvest cookies (CDP)    |                         |                         |
        |---------------------------->|                         |                         |
        | 2. POST /api/cookies        |                         |                         |
        |    (account, psid, psidts)  |                         |                         |
        |                             | 3. Lock & Update        |                         |
        |                             |------------------------>|                         |
        |                             |                         | 4. Reset Cooldowns:     |
        |                             |                         |    _lastAuthFailure.    |
        |                             |                         |    Remove(account)      |
        |                             |                         |                         |
        |                             | 5. SaveAtomic()         |                         |
        |                             |-------------------------------------------------->|
        |                             |                         |                         | 6. Temp file +
        |                             |                         |                         |    MoveFileExW swap
        | 7. HTTP 200 OK              |                         |                         |
        |<----------------------------|                         |                         |
        |                             |                         |                         |
  [ Cursor Tool Call: gemini_chat ]   |                         |                         |
        |------------------------------------------------------>|                         |
        | 8. Tool executes immediately with fresh RAM cookies   |                         |
        |    (Zero latency, zero restart, zero Cursor error)    |                         |
```

#### Scenario B: MCP Server Offline or External Disk Edit (JIT Reload)
```
[ Python Orchestrator ]     [ Disk: accounts.json ]     [ C# Tool Call / Keep-Alive ]   [ C# AccountPool ]
        |                              |                                     |                  |
        | 1. Bridge offline (refused)  |                                     |                  |
        | 2. Write temp file           |                                     |                  |
        | 3. os.replace() atomic swap  |                                     |                  |
        |----------------------------->|                                     |                  |
        |                              | 4. File timestamp updated           |                  |
        |                              |                                     |                  |
        |                              |   5. User invokes `gemini_chat`     |                  |
        |                              |------------------------------------>|                  |
        |                              |                                     | 6. ReloadIf-     |
        |                              |                                     |    Changed()     |
        |                              | 7. GetLastWriteTimeUtc() > loaded?  |                  |
        |                              |<------------------------------------|                  |
        |                              | 8. Yes -> Parse JSON                |                  |
        |                              |------------------------------------>|                  |
        |                              |                                     | 9. Clear auth    |
        |                              |                                     |    cooldowns     |
        |                              |                                     | 10. Update RAM   |
        |                              |                                     |----------------->|
        |                              | 11. Execute request with fresh auth |                  |
        |                              |<------------------------------------|                  |
```

---

## Alternatives Rejected

| Alternative Option | Reason for Rejection |
|---|---|
| **A. Timer-based polling in C# (`PeriodicTimer` every 5–15s)** | Introduces synchronization lag (up to polling interval). If a Cursor tool call occurs 1s after Python syncs, C# still executes with expired cookies and triggers a 60-minute auth lockout. Also wastes CPU wakeups in an idle MCP process. |
| **B. `FileSystemWatcher` on `accounts.json`** | Flaky on Windows NTFS. Atomic file replacement (`MoveFileExW` / `os.replace`) fires `Renamed` (temp to target) and `Deleted`, bypassing `Changed` events. Requires complex debouncing, risks sharing violation exceptions on handle contention, and drops events on buffer overflow. |
| **C. Two separate pool directories with CLI sync (`pools/*.json` $\leftrightarrow$ `accounts.json`)** | Retains dual-master split-brain. Requires manual sync steps, allows divergent state between tools, and duplicates disk I/O without providing any isolation benefit. |
| **D. Killing MCP process to force reload (`kill my-geminiweb-mcp.exe`)** | Severe UX degradation. In Cursor, terminating a stdio MCP server causes immediate JSON-RPC transport disconnects, rendering the active chat turn in error and incurring a ~10s host respawn delay. |
| **E. Cross-process Named Pipes (Windows IPC)** | Overengineered. C# already runs an authenticated HTTP loopback bridge (`CookieBridge.cs`) with port negotiation and token discovery. Adding Named Pipes duplicates transport code and complicates Python client dependencies on Windows. |
| **F. SQLite with WAL mode for cookie storage** | Unnecessary dependency for a 5-account config file (<4 KB). Requires native SQLite binaries in C# AOT and additional Python drivers, whereas atomic JSON file swapping achieves identical ACID durability with zero dependencies. |

---

## Migration Steps

Each step is self-contained, ordered, and independently verifiable:

1. **Step 1: Implement Atomic File Writing Helper in Python Orchestrator**
   - In `my-geminiweb-orchestrator/orchestrator/cookie_sync.py`, create `atomic_write_json(target_path: Path, data: dict)` using `tempfile.NamedTemporaryFile(dir=target_path.parent, delete=False)` followed by `os.replace()`.
   - *Verification:* Execute a test script writing 100 concurrent iterations; assert no partial JSON or missing file states occur.

2. **Step 2: Implement Atomic File Save in C# MCP Server**
   - In `my-geminiweb-mcp/my-geminiweb-mcp/Accounts/AccountPool.cs`, update `Save()` to write to `path + ".tmp." + Guid.NewGuid().ToString("N")`, flush stream, and call `File.Move(tempPath, path, overwrite: true)` inside a 3-try retry loop.
   - *Verification:* Run `dotnet test` or standalone save harness while simultaneously opening the file with `FileShare.ReadWrite`; verify clean swap without corruption.

3. **Step 3: Implement `ReloadIfChanged()` & Auto-Cooldown Reset in C#**
   - In `AccountPool.cs`, track `_lastLoadedWriteUtc`. Add `public bool ReloadIfChanged()`.
   - If `File.GetLastWriteTimeUtc(_path) > _lastLoadedWriteUtc`, re-read file, update account objects, and clear entries for modified accounts from `_lastAuthFailure` and `_lastFailure`.
   - Hook `ReloadIfChanged()` into the start of `AccountPool.GetAccount()`, `AccountPool.GetAll()`, and `SessionKeepAlive.ExecuteAsync()`.
   - *Verification:* Start C# server with an expired cookie, trigger an auth failure (verifying 60-minute lockout), edit `accounts.json` externally with valid cookie, invoke `gemini_accounts`; assert account immediately reports healthy without process restart.

4. **Step 4: Fix `SessionKeepAlive` Session Poisoning**
   - In `SessionKeepAlive.cs`, change `await client.InitializeAsync(fullJar: true, ct)` to `fullJar: false` (or pass only `__Secure-1PSID` and `__Secure-1PSIDTS`).
   - Add a call to `pool.ReloadIfChanged()` at the top of the keep-alive loop before any network calls.
   - *Verification:* Monitor keep-alive execution logs; assert zero HTTP 302 redirects to `CookieMismatch` occur across multiple cycles.

5. **Step 5: Add Push Endpoint to C# `CookieBridge.cs`**
   - In `CookieBridge.cs`, add handler for `POST /api/cookies`: validate bearer token against `Token`, deserialize payload (`account`, `psid`, `psidts`), update `AccountPool`, clear failure cooldowns, call `SaveAtomic()`, and respond with `200 OK`.
   - *Verification:* Send curl POST `http://127.0.0.1:9478/api/cookies` with valid token; verify RAM state updates and disk file reflects new values immediately.

6. **Step 6: Update Python Orchestrator to Push-First Direct Sync**
   - In `cookie_sync.py`, update `sync()`: after CDP harvest, read C# bridge port/token from `%LOCALAPPDATA%\MyGeminiWebMcp\token.json`.
   - If bridge responds, POST cookies to `http://127.0.0.1:{port}/api/cookies`.
   - If bridge is not running, write directly to `%LOCALAPPDATA%\MyGeminiWebMcp\accounts.json` using `atomic_write_json()`.
   - Deprecate `mcp-sync --apply` command.
   - *Verification:* Run Python CDP harvest with MCP server running; assert C# picks up cookies in <5ms without restarting the process or producing Cursor errors.