using System.Text.Json;
using System.Text.Json.Nodes;
using ModelContextProtocol.Protocol;

namespace MyGeminiWebMcp.Tools;

/// <summary>
/// The structured error a tool reports when it cannot complete the request.
/// </summary>
/// <remarks>
/// <para>
/// The MCP server SDK replaces the message of an exception that is not an
/// <c>McpException</c> with a generic sentence, so a thrown error reaches the caller as
/// "An error occurred invoking 'gemini_chat'." — with no way to tell a dead session from a
/// bad model name or a network hiccup. The caller then has to probe the other tools to find
/// out what went wrong, which is the single biggest time sink in using this server.
/// </para>
/// <para>
/// A tool failure is therefore reported as data: the tool returns a result with
/// <c>isError</c> set and a payload that names the cause and the next action. The MCP
/// specification asks for exactly this — a tool error belongs in the result object, not in
/// a protocol-level error, so the model can read it and correct itself.
/// </para>
/// </remarks>
/// <param name="Code">A stable, machine-readable code for the failure.</param>
/// <param name="Message">A one-line description of what went wrong.</param>
/// <param name="Cause">The underlying reason, when there is one.</param>
/// <param name="Remedy">What the caller should do next.</param>
/// <param name="Account">The account the failure happened on.</param>
/// <param name="NeedsReharvest">Whether a fresh browser harvest is required.</param>
/// <param name="Retryable">Whether retrying the same call can succeed.</param>
/// <param name="RetryAfterSeconds">How long to wait before retrying.</param>
internal sealed record ToolError(
    string Code,
    string Message,
    string? Cause = null,
    string? Remedy = null,
    string? Account = null,
    bool NeedsReharvest = false,
    bool Retryable = false,
    int? RetryAfterSeconds = null)
{
    /// <summary>The session cookies are not accepted by Google any more.</summary>
    public const string SessionExpired = "SESSION_EXPIRED";

    /// <summary>
    /// Google answered with a redirect. The session can be refreshed; it is not dead.
    /// </summary>
    public const string SessionRedirected = "SESSION_REDIRECTED";

    /// <summary>The requested model is unknown or not offered to this account.</summary>
    public const string ModelNotSelectable = "MODEL_NOT_SELECTABLE";

    /// <summary>No account in the pool is usable right now.</summary>
    public const string NoHealthyAccount = "NO_HEALTHY_ACCOUNT";

    /// <summary>The request timed out or the network failed.</summary>
    public const string NetworkError = "NETWORK_ERROR";

    /// <summary>The request was rejected by the Gemini API.</summary>
    public const string ApiError = "API_ERROR";

    /// <summary>An attachment is missing or cannot be used.</summary>
    public const string AttachmentInvalid = "ATTACHMENT_INVALID";

    /// <summary>Builds the tool result that carries this error.</summary>
    public CallToolResult ToResult()
    {
        var payload = new JsonObject
        {
            ["code"] = Code,
            ["message"] = Message,
            ["cause"] = Cause,
            ["remedy"] = Remedy,
            ["account"] = Account,
            ["needsReharvest"] = NeedsReharvest,
            ["retryable"] = Retryable,
            ["retryAfterSeconds"] = RetryAfterSeconds,
        };

        return ToolResult.From(payload, isError: true);
    }
}

/// <summary>Helpers for building MCP tool results.</summary>
internal static class ToolResult
{
    /// <summary>
    /// Builds a result from a JSON payload.
    /// </summary>
    /// <remarks>
    /// The payload is sent twice on purpose: as text, so a client that only reads text
    /// content sees the data, and as structured content, so a client that understands
    /// structured output gets typed fields instead of a string to parse.
    /// </remarks>
    /// <param name="payload">The payload to send.</param>
    /// <param name="isError">Whether the result reports a failure.</param>
    public static CallToolResult From(JsonObject payload, bool isError = false)
    {
        string text = payload.ToJsonString();

        // StructuredContent is a JsonElement, so the payload has to be parsed. The element
        // is cloned out of the document: the document is disposed immediately, and a
        // borrowed element would dangle.
        using var document = JsonDocument.Parse(text);
        JsonElement structured = document.RootElement.Clone();

        return new CallToolResult
        {
            IsError = isError,
            Content = [new TextContentBlock { Text = text }],
            StructuredContent = structured,
        };
    }
}
