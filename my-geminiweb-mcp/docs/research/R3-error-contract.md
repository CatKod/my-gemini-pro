# R3: MCP Server Error Contract & Diagnostic Architecture

## Findings

1. **MCP Specification strictly bifurcates Protocol Errors and Tool Execution Errors**  
   *Source URL*: [https://spec.modelcontextprotocol.io/specification/2024-11-05/server/tools/](https://spec.modelcontextprotocol.io/specification/2024-11-05/server/tools/) and [https://github.com/modelcontextprotocol/specification/blob/main/schema/2024-11-05/schema.ts](https://github.com/modelcontextprotocol/specification/blob/main/schema/2024-11-05/schema.ts)  
   In MCP, tool execution errors (business logic failures, authentication failures, missing resources, API timeouts) are **not** JSON-RPC protocol errors. They are returned as normal JSON-RPC responses containing a `CallToolResult` with `isError: true`. Protocol-level JSON-RPC error codes (e.g. `-32601` Method Not Found, `-32602` Invalid Params) are reserved for infrastructure and malformed envelope failures.

2. **Root cause of `"An error occurred invoking 'gemini_chat'."` in the official C# SDK**  
   *Source URL*: [https://github.com/modelcontextprotocol/csharp-sdk/blob/main/src/ModelContextProtocol.Core/Server/McpServerImpl.cs](https://github.com/modelcontextprotocol/csharp-sdk/blob/main/src/ModelContextProtocol.Core/Server/McpServerImpl.cs) (see issues [#577](https://github.com/modelcontextprotocol/csharp-sdk/issues/577) and [#635](https://github.com/modelcontextprotocol/csharp-sdk/issues/635))  
   Inside `src/ModelContextProtocol.Core/Server/McpServerImpl.cs`, the SDK wraps tool invocations with:
   ```csharp
   private static CallToolResult CreateToolCallErrorResult(
       RequestContext<CallToolRequestParams> request, Exception exception) => new()
   {
       IsError = true,
       Content = [new TextContentBlock { 
           Text = exception is McpException 
               ? $"An error occurred invoking '{request.Params?.Name}': {exception.Message}" 
               : $"An error occurred invoking '{request.Params?.Name}'." 
       }],
   };
   ```
   When a tool throws standard or custom .NET exceptions (such as `GeminiAuthException`, `HttpRequestException`, `TimeoutException`, or `FileNotFoundException`) that do not inherit from `ModelContextProtocol.McpException`, the SDK deliberately swallows `exception.Message` and the stack trace to prevent leaking server internals. It produces the exact opaque string reported by the user: `"An error occurred invoking 'gemini_chat'."`.

3. **Throwing `McpException` is insufficient for Autonomous Agents**  
   *Source URL*: [https://github.com/modelcontextprotocol/csharp-sdk/blob/main/src/ModelContextProtocol.Core/Server/McpServerImpl.cs](https://github.com/modelcontextprotocol/csharp-sdk/blob/main/src/ModelContextProtocol.Core/Server/McpServerImpl.cs)  
   Even if tool exceptions inherit from `McpException`, the SDK only formats a single plain-text string (`$"An error occurred invoking '{toolName}': {message}"`). An autonomous calling agent (such as Cursor or Antigravity) cannot reliably extract structured metadata (account ID, retryability, backoff window, required harvest action) from free-form text without guessing or brittle regex parsing.

4. **In-the-wild Reference Server Implementations**  
   *Source URL*: [https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem](https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem) and [https://github.com/modelcontextprotocol/servers/tree/main/src/git](https://github.com/modelcontextprotocol/servers/tree/main/src/git)  
   Official reference servers (such as `server-filesystem` and `server-git`) catch domain exceptions and return `CallToolResult` with `isError: true` accompanied by explicit textual explanations and actionable bounds (e.g. `"Access denied - path outside allowed directories: [path]"`). High-performing AI agents leverage this text directly within their context window to self-correct parameters or select alternative pathways without failing the conversation session.

5. **Diagnostic Blindness in Multi-Account Pools (FACTS.md Measured State)**  
   *Source*: `FACTS.md` Section F.3 ("The 302 Mystery") and Section 1.3 of the Issue Report.  
   When `gemini_chat` failed with the generic error, the agent had to perform manual deductive reasoning via `gemini_check` to discover whether the cause was cookie expiration, an HTTP 302 redirect to `accounts.google.com/CookieMismatch`, an unselected model, or an invalid attachment path (e.g. attempting to attach a raw Google Sheets URL instead of an exported file). Furthermore, FACTS.md measured that HTTP 302 errors can be transient and self-heal in ~5 minutes; without a `retryable` and `retryAfterSeconds` signal, the agent prematurely considers the account permanently dead.

---

## MCP Spec Requirements

### Normative Text and Section References
*Specification Document*: MCP Specification — Server Features: Tools  
*Section URL*: [https://spec.modelcontextprotocol.io/specification/2024-11-05/server/tools/](https://spec.modelcontextprotocol.io/specification/2024-11-05/server/tools/)  
*Schema Definition*: [https://github.com/modelcontextprotocol/specification/blob/main/schema/2024-11-05/schema.ts](https://github.com/modelcontextprotocol/specification/blob/main/schema/2024-11-05/schema.ts)

The normative schema comment on `CallToolResult.isError` states:
> *"Whether the tool call ended in an error. If not set, this is assumed to be false (the call was successful). Any errors that originate from the tool SHOULD be reported inside the result object, with `isError` set to true, not as an MCP protocol-level error response. Otherwise, the LLM would not be able to see that an error occurred and self-correct."*

The TypeScript schema for `CallToolResult` defines:
```typescript
export interface CallToolResult extends Result {
  content: ContentBlock[];
  structuredContent?: unknown;
  isError?: boolean;
}
```

### Protocol Failure vs. Business/Execution Failure

| Dimension | Protocol Failure (JSON-RPC Error) | Business / Tool Execution Failure (`isError: true`) |
|---|---|---|
| **Examples** | Tool name not found (`-32601`), invalid JSON-RPC payload, unparseable arguments schema (`-32602`), broken stdio transport. | Expired cookie/token, HTTP 302 redirect to login, invalid model name, attachment missing, request timeout, pool exhausted. |
| **Response Format** | `{ "jsonrpc": "2.0", "id": 1, "error": { "code": -32601, "message": "Method not found" } }` | `{ "jsonrpc": "2.0", "id": 1, "result": { "content": [{ "type": "text", "text": "..." }], "isError": true } }` |
| **Recipient** | MCP Client Host / Transport Layer (e.g. Cursor client engine). | The LLM Model / Autonomous Agent context window. |
| **Agent Impact** | Fatal / Exception break. The client application typically halts the agent run or flags an unrecoverable crash. | Conversational turn. The LLM reads the error payload directly and executes self-correction or recovery logic. |
| **Spec Recommendation** | Use ONLY for structural transport or protocol envelope errors. | **MUST** be used for all domain, business, and tool-internal errors. |

---

## Recommended Error Contract

### Structured Error Payload Schema
To ensure calling AI agents can diagnose errors and take corrective actions without extra round trips (e.g. without having to query `gemini_check`), all error responses returned in `CallToolResult.Content` must serialize a structured JSON object matching this schema:

```json
{
  "$schema": "http://json-schema.org/draft-07/schema#",
  "title": "McpToolErrorPayload",
  "type": "object",
  "required": [
    "ok",
    "code",
    "message",
    "cause",
    "remedy",
    "account",
    "needsReharvest",
    "retryable"
  ],
  "properties": {
    "ok": { "type": "boolean", "const": false },
    "code": {
      "type": "string",
      "enum": [
        "AUTH_EXPIRED",
        "AUTH_REDIRECT_302",
        "MODEL_NOT_SELECTABLE",
        "NETWORK_TIMEOUT",
        "ATTACHMENT_INVALID",
        "ATTACHMENT_NOT_FOUND",
        "POOL_EXHAUSTED",
        "INTERNAL_ERROR"
      ]
    },
    "message": { "type": "string" },
    "cause": { "type": "string" },
    "remedy": { "type": "string" },
    "account": { "type": ["string", "null"] },
    "needsReharvest": { "type": "boolean" },
    "retryable": { "type": "boolean" },
    "retryAfterSeconds": { "type": ["integer", "null"] },
    "details": { "type": "object" }
  }
}
```

### Load-Bearing Fields Rationale

1. **`ok: false`**  
   *Rationale*: Provides an immediate boolean discriminator for client agents checking response status before parsing deeper fields.
2. **`code`** (Machine-readable Enum)  
   *Rationale*: Eliminates fuzzy natural-language parsing. Agents can route decisions deterministically using strict branch logic (e.g. `switch(err.code)`).
3. **`message`** (Human-readable Summary)  
   *Rationale*: High-level summary suitable for displaying directly in the client UI or terminal logs.
4. **`cause`** (Technical Diagnosis)  
   *Rationale*: Details the exact technical failure (e.g. `"SNlM0e token extraction returned empty string"`, `"Target URL redirected to accounts.google.com/CookieMismatch"`, `"File path does not exist on disk"`). Directly replaces the diagnostic role of `gemini_check`.
5. **`remedy`** (Actionable Prescriptive Instruction)  
   *Rationale*: Tells the AI agent exactly what action to take next. Research on LLM agent tool use demonstrates that explicit imperative recovery hints drastically decrease repeated failure loops.
6. **`account`** (Account Identifier)  
   *Rationale*: In a multi-account pool, the agent needs to know which specific account failed so it can either pin an alternate healthy account or mark the failed account for re-harvesting.
7. **`needsReharvest`** (Boolean Flag)  
   *Rationale*: Critical signal. When `true`, immediate retries on this account will never succeed. The agent is instructed to stop calling the tool on this account and trigger/notify the reharvest flow.
8. **`retryable` & `retryAfterSeconds`**  
   *Rationale*: Distinguishes permanent faults from transient glitches. For example, FACTS.md Section F.3 proved HTTP 302 redirects can be transient and self-heal within ~5 minutes. Setting `retryable: true` with `retryAfterSeconds: 300` allows the agent to schedule a retry rather than terminating the session.
9. **`details`** (Contextual Metadata Object)  
   *Rationale*: Carries operational state such as valid selectable model IDs, allowable attachment MIME types, or pool health summaries.

---

### Per-Category Error Taxonomy

| Category | Mechanism | Payload Fields (`code`, `needsReharvest`, `retryable`, `retryAfterSeconds`) | Agent's Expected Next Action |
|---|---|---|---|
| **1. Expired / invalid session** | `CallToolResult` (`isError: true`) | `code: "AUTH_EXPIRED"`<br>`needsReharvest: true`<br>`retryable: false`<br>`account: "<name>"` | Stop using this account. Fallback to another healthy account from `gemini_accounts`, or invoke orchestrator harvest (`mcp-sync --apply`). |
| **2. HTTP 302 redirect (CookieMismatch / login)** | `CallToolResult` (`isError: true`) | `code: "AUTH_REDIRECT_302"`<br>`needsReharvest: false`<br>`retryable: true`<br>`retryAfterSeconds: 300`<br>`account: "<name>"` | Transient session conflict or full-jar poisoning (per FACTS.md F.3). Do not immediately hammer the endpoint; switch to an alternate account or back off for 300s before retrying. |
| **3. Unknown or non-selectable model** | `CallToolResult` (`isError: true`) | `code: "MODEL_NOT_SELECTABLE"`<br>`needsReharvest: false`<br>`retryable: false`<br>`details: { selectableModels: ["gemini-2.5-flash", ...] }` | Read `details.selectableModels` from the payload, update the `model` argument to an allowed model, and reissue `gemini_chat` in the next turn. |
| **4. Network timeout** | `CallToolResult` (`isError: true`) | `code: "NETWORK_TIMEOUT"`<br>`needsReharvest: false`<br>`retryable: true`<br>`retryAfterSeconds: 15` | Upstream Google endpoint timed out. Execute exponential backoff and retry the exact same request. |
| **5. Attachment too large or wrong type** | `CallToolResult` (`isError: true`) | `code: "ATTACHMENT_INVALID"`<br>`needsReharvest: false`<br>`retryable: false`<br>`details: { maxBytes: 52428800, allowedExtensions: [".xlsx", ".docx", ".pdf", ...] }` | Inspect attachment constraints. If user passed a Google Sheets URL or raw file over limits (FACTS.md Section G), convert/export to `.xlsx`/`.docx` first, then retry. |
| **6. No healthy account in pool** | `CallToolResult` (`isError: true`) | `code: "POOL_EXHAUSTED"`<br>`needsReharvest: true`<br>`retryable: true`<br>`retryAfterSeconds: 600`<br>`details: { cooldowns: { "kimperiod0126": 240, ... } }` | All accounts in cooldown. Report pool state to user or trigger orchestrator sync CLI (`python -m orchestrator.orch_cli mcp-sync --apply`). |
| **7. Attachment file missing** | `CallToolResult` (`isError: true`) | `code: "ATTACHMENT_NOT_FOUND"`<br>`needsReharvest: false`<br>`retryable: false`<br>`details: { path: "D:\\Class\\..." }` | Verify local file path, check if file export completed, or request path correction from user. |

*Justification*: In all 7 scenarios, the JSON-RPC request itself is well-formed. Using a JSON-RPC protocol error would crash the agent conversation session. Returning `isError: true` with this structured schema guarantees the LLM receives actionable feedback and can recover autonomously.

---

## Implementation Notes for the C# SDK

### 1. Architectural Changes to Tool Methods
Currently, `MyGeminiWebMcp` tool methods throw raw exceptions or return bare types, which triggers the SDK's `CreateToolCallErrorResult` fallback:
```csharp
// SDK default in McpServerImpl.cs:
// exception is McpException ? $"...: {exception.Message}" : $"An error occurred invoking '{name}'."
```
To eliminate generic errors, tool methods (specifically `gemini_chat`, `gemini_models`, `gemini_check`, `gemini_refresh`) must:
1. Change return type to `Task<CallToolResult>`.
2. Wrap execution bodies in a top-level `try / catch` structure.
3. In catch blocks, map caught exceptions into `McpToolErrorPayload`.
4. Return `new CallToolResult { IsError = true, Content = [ new TextContentBlock { Text = json } ] }`.

### 2. Concrete Exception-to-Code Mapping
Inside the tool wrapper, map known exceptions to error codes:
* `GeminiAuthException` → Code `AUTH_EXPIRED`, `needsReharvest = true`, `retryable = false`.
* `HttpRequestException ex when (int?)ex.StatusCode == 302` → Code `AUTH_REDIRECT_302`, `retryable = true`, `retryAfterSeconds = 300` (incorporating FACTS.md self-heal finding).
* `TimeoutException` or `TaskCanceledException` (not cancelled by caller token) → Code `NETWORK_TIMEOUT`, `retryable = true`, `retryAfterSeconds = 15`.
* `FileNotFoundException` → Code `ATTACHMENT_NOT_FOUND`, `retryable = false`.
* Argument/Model validation failure → Code `MODEL_NOT_SELECTABLE` or `ATTACHMENT_INVALID`, `retryable = false`.
* `AccountPool.GetHealthyAccount()` returning null → Code `POOL_EXHAUSTED`, `needsReharvest = true`.

### 3. Native AOT & Trimming Safety
`MyGeminiWebMcp` is compiled as a .NET Native AOT binary. As documented in FACTS.md Section A (line 54), reflection-based `JsonSerializer.Deserialize` / `JsonSerializer.Serialize` fails or triggers trimming warnings under Native AOT.
* Use `System.Text.Json` source generator (`[JsonSerializable(typeof(McpToolErrorPayload))]`) or construct JSON payloads using `JsonObject` / `JsonNode` (matching the pattern already used in `AccountPool.cs` and `CookieBridge.cs`).
* Return the serialized JSON payload inside `TextContentBlock.Text`. Optionally wrap in ````json\n...\n```` so both LLMs and human console readers parse it with zero ambiguity.
