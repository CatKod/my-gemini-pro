using System.Text.Json;
using System.Text.Json.Nodes;

namespace MyGeminiWebMcp.Accounts;

/// <summary>
/// Round-robin account pool with automatic failover and cookie refresh.
/// </summary>
/// <remarks>
/// Health is tracked per account so a dead session is skipped rather than retried forever.
/// The pool is the only component that writes credentials back to disk, and it does so
/// atomically so an interrupted write cannot corrupt the file.
/// </remarks>
internal sealed class AccountPool
{
    /// <summary>How long an account stays skipped after a failure.</summary>
    public static readonly TimeSpan FailureCooldown = TimeSpan.FromMinutes(10);

    /// <summary>How long an account stays skipped after an authentication failure.</summary>
    /// <remarks>
    /// <para>
    /// An authentication failure used to lock the account for a full hour on the assumption
    /// that only a fresh browser harvest could revive it. That assumption was wrong: the
    /// session can be recovered without the user, and a redirect from Google (the shape a
    /// stale cookie set produces) clears itself within minutes.
    /// </para>
    /// <para>
    /// The cooldown is therefore short enough that a session recovers on its own, and long
    /// enough that a genuinely dead session is not hammered. The real recovery path is the
    /// refresh cycle, not the wait.
    /// </para>
    /// </remarks>
    public static readonly TimeSpan AuthFailureCooldown = TimeSpan.FromMinutes(5);

    /// <summary>
    /// How long an account is skipped after a redirect that only asked for a cookie refresh.
    /// </summary>
    /// <remarks>
    /// A redirect is a request-level rejection, not a dead session: the very next request
    /// with a clean cookie pair succeeds. The account is skipped briefly so the pool does
    /// not route to it again immediately, and then it is tried anew.
    /// </remarks>
    public static readonly TimeSpan RedirectCooldown = TimeSpan.FromSeconds(30);

    private readonly string _filePath;
    private readonly List<AccountConfig> _accounts;
    private readonly Dictionary<string, DateTimeOffset> _lastFailure = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, DateTimeOffset> _lastAuthFailure = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, DateTimeOffset> _lastRedirect = new(StringComparer.OrdinalIgnoreCase);
    private readonly Lock _gate = new();
    private int _cursor;
    private string _loadedFingerprint = "";

    private AccountPool(string filePath, List<AccountConfig> accounts)
    {
        _filePath = filePath;
        _accounts = accounts;
        _loadedFingerprint = Fingerprint(filePath);
    }

    /// <summary>The number of accounts in the pool.</summary>
    public int Count => _accounts.Count;

    /// <summary>The path of the pool file.</summary>
    public string FilePath => _filePath;

    /// <summary>Loads the pool from a JSON file. Returns an empty pool when the file is missing.</summary>
    public static AccountPool Load(string path)
    {
        if (!File.Exists(path))
            return new AccountPool(path, []);

        List<AccountConfig> accounts;
        try
        {
            // AOT-safe: read through JsonNode instead of reflection-based deserialization.
            var node = JsonNode.Parse(File.ReadAllText(path)) as JsonObject;
            accounts = [];
            if (node?["accounts"] is JsonArray list)
            {
                foreach (var item in list.OfType<JsonObject>())
                {
                    var account = AccountConfig.FromJson(item);
                    if (account is not null)
                        accounts.Add(account);
                }
            }
        }
        catch (Exception ex) when (ex is JsonException or IOException)
        {
            // A pool file that cannot be read must not take the server down. The file is
            // rewritten by the next successful harvest.
            Console.Error.WriteLine(
                $"[geminiweb] pool file {path} could not be read ({ex.Message}); starting empty.");
            accounts = [];
        }

        return new AccountPool(path, accounts);
    }

    /// <summary>
    /// Picks the next account to use, skipping ones that failed recently.
    /// </summary>
    /// <param name="preferred">
    /// A specific account name to use. When it is unhealthy the pool still falls back to
    /// another account, because failing over beats failing.
    /// </param>
    public AccountConfig? Next(string? preferred = null)
    {
        lock (_gate)
        {
            if (_accounts.Count == 0)
                return null;

            if (!string.IsNullOrWhiteSpace(preferred))
            {
                var match = _accounts.FirstOrDefault(
                    a => string.Equals(a.Name, preferred, StringComparison.OrdinalIgnoreCase));
                if (match is not null && IsHealthy(match))
                    return match;

                // Preferred account exists but is unhealthy -> fall through to rotation.
            }

            for (int i = 0; i < _accounts.Count; i++)
            {
                int index = (_cursor + i) % _accounts.Count;
                var account = _accounts[index];
                if (!IsHealthy(account))
                    continue;
                _cursor = (index + 1) % _accounts.Count;
                return account;
            }

            // Everything is unhealthy: retry the least-recently-failed account.
            return _accounts
                .OrderBy(a => _lastFailure.TryGetValue(a.Name, out var t) ? t : DateTimeOffset.MinValue)
                .First();
        }
    }

    /// <summary>Returns a specific account by name, regardless of its health.</summary>
    public AccountConfig? Get(string name)
    {
        lock (_gate)
        {
            return _accounts.FirstOrDefault(
                a => string.Equals(a.Name, name, StringComparison.OrdinalIgnoreCase));
        }
    }

    /// <summary>Marks an account as failed, so the pool stops routing to it for a cool-down.</summary>
    /// <remarks>
    /// The failure state lives in memory only. It is deliberately not written to the pool
    /// file: the file holds credentials, and a write that changes nothing there would only
    /// risk stamping the in-memory state over a harvest another writer just made.
    /// </remarks>
    public void MarkFailed(AccountConfig account)
    {
        lock (_gate)
        {
            _lastFailure[account.Name] = DateTimeOffset.UtcNow;
        }
    }

    /// <summary>
    /// Marks an account as authentication-dead: its cookies no longer work and only a fresh
    /// browser harvest can revive it.
    /// </summary>
    /// <remarks>
    /// The failure state lives in memory only, for the same reason as
    /// <see cref="MarkFailed"/>.
    /// </remarks>
    public void MarkAuthFailed(AccountConfig account)
    {
        lock (_gate)
        {
            _lastFailure[account.Name] = DateTimeOffset.UtcNow;
            _lastAuthFailure[account.Name] = DateTimeOffset.UtcNow;
        }
    }

    /// <summary>
    /// Marks an account as needing a cookie refresh, without condemning it.
    /// </summary>
    /// <remarks>
    /// A redirect is not a dead session: the next request with a clean cookie pair succeeds.
    /// The account is skipped for a short moment so the pool does not route to it again
    /// immediately, and the refresh cycle gets a chance to bring it back.
    /// </remarks>
    public void MarkRedirected(AccountConfig account)
    {
        lock (_gate)
        {
            _lastRedirect[account.Name] = DateTimeOffset.UtcNow;
        }
    }

    /// <summary>Clears the failure marker for an account.</summary>
    public void MarkHealthy(AccountConfig account)
    {
        lock (_gate)
        {
            _lastFailure.Remove(account.Name);
            _lastAuthFailure.Remove(account.Name);
            _lastRedirect.Remove(account.Name);
        }
    }

    /// <summary>
    /// Stores refreshed cookie values for an account and writes the pool file back to disk.
    /// </summary>
    /// <remarks>
    /// Writing is atomic: the new content goes to a temporary file that is then moved over
    /// the original, so a crash mid-write cannot leave a truncated pool file behind.
    /// </remarks>
    public void UpdateCookies(AccountConfig account, string psidts, IEnumerable<KeyValuePair<string, string>> extras)
    {
        lock (_gate)
        {
            if (!string.IsNullOrEmpty(psidts))
                account.Psidts = psidts;

            foreach (var (name, value) in extras)
            {
                if (!string.IsNullOrEmpty(value))
                    account.ExtraCookies[name] = value;
            }

            account.LastRefreshed = DateTimeOffset.UtcNow;
            Save();
        }
    }

    /// <summary>
    /// Adds a new account or replaces the cookies of an existing one.
    /// </summary>
    /// <remarks>
    /// This is the entry point for the browser-extension bridge: a harvest identifies the
    /// account by name (or by its <c>__Secure-1PSID</c> value) and lands here.
    /// </remarks>
    /// <param name="name">The pool key for the account.</param>
    /// <param name="email">The Google account email, when known.</param>
    /// <param name="cookies">The complete cookie set harvested from the browser.</param>
    /// <param name="matchedBy">How the account was identified, for diagnostics.</param>
    /// <returns>The stored account.</returns>
    public AccountConfig Upsert(
        string name,
        string? email,
        IReadOnlyDictionary<string, string> cookies,
        string matchedBy = "extension")
    {
        lock (_gate)
        {
            var account = _accounts.FirstOrDefault(
                a => string.Equals(a.Name, name, StringComparison.OrdinalIgnoreCase));

            if (account is null)
            {
                account = new AccountConfig { Name = name };
                _accounts.Add(account);
            }
            else if (!string.IsNullOrWhiteSpace(email))
            {
                // A duplicate entry for the same Google account is a leftover from a
                // harvest that could not be matched (an older session id, or a missing
                // email). Merging keeps one entry per account, which is what the pool
                // rotation assumes.
                var duplicate = _accounts.FirstOrDefault(a =>
                    !ReferenceEquals(a, account)
                    && !string.IsNullOrWhiteSpace(email)
                    && string.Equals(a.Email, email, StringComparison.OrdinalIgnoreCase));

                if (duplicate is not null)
                {
                    foreach (var (key, value) in duplicate.ExtraCookies)
                        account.ExtraCookies.TryAdd(key, value);

                    _accounts.Remove(duplicate);
                }
            }

            if (!string.IsNullOrWhiteSpace(email))
                account.Email = email;

            if (cookies.TryGetValue("__Secure-1PSID", out var psid) && !string.IsNullOrEmpty(psid))
                account.Psid = psid;
            if (cookies.TryGetValue("__Secure-1PSIDTS", out var psidts) && !string.IsNullOrEmpty(psidts))
                account.Psidts = psidts;

            foreach (var (key, value) in cookies)
            {
                if (string.IsNullOrEmpty(value))
                    continue;
                if (key is "__Secure-1PSID" or "__Secure-1PSIDTS")
                    continue;
                account.ExtraCookies[key] = value;
            }

            account.LastRefreshed = DateTimeOffset.UtcNow;

            // A fresh harvest revives an account that had died on authentication.
            MarkHealthyCore(account);

            Save();
            _ = matchedBy;
            return account;
        }
    }

    /// <summary>
    /// Finds the pool account that owns a given <c>__Secure-1PSID</c> value.
    /// </summary>
    /// <returns>The matching account name, or <c>null</c>.</returns>
    public string? FindByPsid(string psid)
    {
        if (string.IsNullOrEmpty(psid))
            return null;

        lock (_gate)
        {
            var match = _accounts.FirstOrDefault(
                a => string.Equals(a.Psid, psid, StringComparison.Ordinal));
            return match?.Name;
        }
    }

    /// <summary>
    /// Finds the pool account that belongs to a Google account email.
    /// </summary>
    /// <remarks>
    /// The email is the only identity that survives a session rotation: Google issues a new
    /// <c>__Secure-1PSID</c> when a session is refreshed, so a harvest that arrives with a
    /// fresh session id cannot be matched against the pool by session id alone.
    /// </remarks>
    /// <returns>The matching account name, or <c>null</c>.</returns>
    public string? FindByEmail(string email)
    {
        if (string.IsNullOrWhiteSpace(email))
            return null;

        lock (_gate)
        {
            var match = _accounts.FirstOrDefault(
                a => string.Equals(a.Email, email, StringComparison.OrdinalIgnoreCase));
            return match?.Name;
        }
    }

    /// <summary>Returns the health snapshot of every account, for diagnostics.</summary>
    public IReadOnlyList<AccountStatus> Status()
    {
        lock (_gate)
        {
            return _accounts.Select(a => new AccountStatus(
                a.Name,
                a.Email,
                IsHealthy(a),
                _lastFailure.TryGetValue(a.Name, out var t) ? t : null,
                _lastAuthFailure.ContainsKey(a.Name),
                _lastRedirect.ContainsKey(a.Name),
                a.LastRefreshed)).ToList();
        }
    }

    /// <summary>
    /// Re-reads the pool file when it changed on disk.
    /// </summary>
    /// <remarks>
    /// <para>
    /// The pool file is written by other processes: the browser extension bridge writes to it
    /// through <see cref="Upsert"/>, and the orchestrator writes it directly when it harvests
    /// cookies. Without this the server would keep serving the cookies it loaded at startup
    /// and a harvest would have no effect until the process was restarted.
    /// </para>
    /// <para>
    /// The check is a timestamp comparison, not a file-system watcher: a watcher misses the
    /// atomic replace that writers use (the event is a rename, not a change) and fires while
    /// the writer still holds the file open. Comparing <c>File.GetLastWriteTimeUtc</c> costs
    /// a metadata read and cannot miss an update.
    /// </para>
    /// <para>
    /// The failure state is deliberately kept: a reload must not forget that an account just
    /// failed, or a broken account would be retried on every single call.
    /// </para>
    /// </remarks>
    /// <returns><c>true</c> when the pool was re-read from disk.</returns>
    public bool ReloadIfChanged()
    {
        lock (_gate)
        {
            string fingerprint = Fingerprint(_filePath);
            if (fingerprint == _loadedFingerprint)
                return false;

            var fresh = Load(_filePath);

            // Keep the in-memory copy of an account whose cookies are newer than the file's.
            // The keep-alive rotates a cookie and persists it; the file then holds a value
            // from before the rotation. Replacing that with the older file value would
            // undo the rotation.
            foreach (var mine in _accounts)
            {
                var theirs = fresh._accounts.FirstOrDefault(
                    a => string.Equals(a.Name, mine.Name, StringComparison.OrdinalIgnoreCase));
                if (theirs is null)
                    continue;

                if (mine.LastRefreshed is not null &&
                    (theirs.LastRefreshed is null || mine.LastRefreshed > theirs.LastRefreshed))
                {
                    theirs.Psid = mine.Psid;
                    theirs.Psidts = mine.Psidts;
                    theirs.LastRefreshed = mine.LastRefreshed;
                    theirs.ExtraCookies.Clear();
                    foreach (var (key, value) in mine.ExtraCookies)
                        theirs.ExtraCookies[key] = value;
                }
            }

            _accounts.Clear();
            _accounts.AddRange(fresh._accounts);
            _loadedFingerprint = fingerprint;
            return true;
        }
    }

    /// <summary>
    /// A short digest of the pool file's contents.
    /// </summary>
    /// <remarks>
    /// <para>
    /// The digest identifies the file's <i>content</i>, not its write time. A timestamp
    /// comparison is not enough: two writes within the same tick carry the same stamp, and
    /// a writer that replaces the file with an identical timestamp but different content
    /// would go unnoticed. A content digest catches every change, including one that
    /// happens within the same millisecond.
    /// </para>
    /// <para>
    /// The file is small (a few kilobytes of cookies), so hashing it on every check is
    /// cheap — far cheaper than a missed harvest that has to be redone by hand.
    /// </para>
    /// </remarks>
    private static string Fingerprint(string path)
    {
        try
        {
            if (!File.Exists(path))
                return "<missing>";

            byte[] bytes = File.ReadAllBytes(path);
            var hash = System.Security.Cryptography.SHA256.HashData(bytes);
            return Convert.ToHexString(hash);
        }
        catch (IOException)
        {
            return "<unreadable>";
        }
    }

    /// <summary>
    /// Writes the pool back to disk, without ever overwriting a newer harvest.
    /// </summary>
    /// <remarks>
    /// <para>
    /// The pool file has more than one writer: this server, the browser-extension bridge and
    /// the orchestrator's sync command all write it. A plain write-back would take the
    /// in-memory state and stamp it over whatever the other writer had just put there — the
    /// "the sync ran but the values still do not match" symptom.
    /// </para>
    /// <para>
    /// The file is therefore read back first and merged: an account whose file copy carries a
    /// newer <c>lastRefreshed</c> keeps the file's cookies, because that harvest happened
    /// after the state held in memory. The merge is what makes a write from either side safe.
    /// </para>
    /// </remarks>
    private void Save()
    {
        // The file may have been changed by another writer since this process last looked.
        // Reading it first is what makes the write safe: without it, a write-back would
        // stamp the in-memory state over a harvest that landed in the meantime.
        MergeNewerHarvest();

        var accounts = new JsonArray();
        foreach (var account in _accounts)
            accounts.Add((JsonNode?)account.ToJson());

        var root = new JsonObject { ["accounts"] = accounts };
        string json = root.ToJsonString(new System.Text.Json.JsonSerializerOptions { WriteIndented = true });

        string directory = Path.GetDirectoryName(_filePath) ?? string.Empty;
        if (directory.Length > 0)
            Directory.CreateDirectory(directory);

        // Atomic replace: a reader either sees the complete previous file or the complete
        // new one, never a half-written mixture.
        string temp = _filePath + ".tmp";
        File.WriteAllText(temp, json);
        File.Move(temp, _filePath, overwrite: true);
        _loadedFingerprint = Fingerprint(_filePath);
    }

    /// <summary>
    /// Pulls in a harvest that another writer put on disk after this pool was loaded.
    /// </summary>
    private void MergeNewerHarvest()
    {
        if (!File.Exists(_filePath))
            return;

        JsonObject? root;
        try
        {
            root = JsonNode.Parse(File.ReadAllText(_filePath)) as JsonObject;
        }
        catch (Exception ex) when (ex is JsonException or IOException)
        {
            return;
        }

        if (root?["accounts"] is not JsonArray list)
            return;

        // The accounts this process holds that the file does not know about yet: they must
        // survive the write. A write-back that only kept the file's accounts would delete
        // an account the moment a harvest landed.
        var onDiskNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        foreach (var item in list.OfType<JsonObject>())
        {
            var onDisk = AccountConfig.FromJson(item);
            if (onDisk is null)
                continue;

            onDiskNames.Add(onDisk.Name);

            var mine = _accounts.FirstOrDefault(
                a => string.Equals(a.Name, onDisk.Name, StringComparison.OrdinalIgnoreCase));
            if (mine is null)
            {
                // An account this process has never seen: adopt it rather than drop it.
                _accounts.Add(onDisk);
                continue;
            }

            // The file is newer than what this process holds -> take the file's cookies.
            if (onDisk.LastRefreshed is not null &&
                (mine.LastRefreshed is null || onDisk.LastRefreshed > mine.LastRefreshed))
            {
                mine.Psid = onDisk.Psid;
                mine.Psidts = onDisk.Psidts;
                mine.Email = onDisk.Email ?? mine.Email;
                mine.LastRefreshed = onDisk.LastRefreshed;
                mine.ExtraCookies.Clear();
                foreach (var (key, value) in onDisk.ExtraCookies)
                    mine.ExtraCookies[key] = value;
            }
        }

        // An account that the file does not have but this process does: the file is
        // older, so its state wins. Nothing to do — it is already in _accounts.
        _ = onDiskNames;
    }

    private void MarkHealthyCore(AccountConfig account)
    {
        _lastFailure.Remove(account.Name);
        _lastAuthFailure.Remove(account.Name);
        _lastRedirect.Remove(account.Name);
    }

    private bool IsHealthy(AccountConfig account)
    {
        if (string.IsNullOrEmpty(account.Psid))
            return false;

        if (_lastRedirect.TryGetValue(account.Name, out var redirected))
        {
            if (DateTimeOffset.UtcNow - redirected < RedirectCooldown)
                return false;
        }

        if (_lastAuthFailure.TryGetValue(account.Name, out var authFailed))
        {
            if (DateTimeOffset.UtcNow - authFailed < AuthFailureCooldown)
                return false;
        }

        if (_lastFailure.TryGetValue(account.Name, out var failed))
        {
            if (DateTimeOffset.UtcNow - failed < FailureCooldown)
                return false;
        }

        return true;
    }
}

/// <summary>Health snapshot of a single account.</summary>
/// <param name="Name">The pool key.</param>
/// <param name="Email">The Google account email, when known.</param>
/// <param name="Healthy">Whether the pool will route requests to this account.</param>
/// <param name="LastFailure">When the account last failed, if ever.</param>
/// <param name="NeedsReharvest">Whether the last failure was an authentication failure.</param>
/// <param name="NeedsRefresh">
/// Whether the account was redirected, which means its cookies want a refresh rather than a
/// fresh harvest.
/// </param>
/// <param name="LastRefreshed">When the account's cookies were last refreshed, if ever.</param>
internal sealed record AccountStatus(
    string Name,
    string? Email,
    bool Healthy,
    DateTimeOffset? LastFailure,
    bool NeedsReharvest,
    bool NeedsRefresh,
    DateTimeOffset? LastRefreshed);
