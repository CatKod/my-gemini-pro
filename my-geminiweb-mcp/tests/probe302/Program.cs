// Transport matrix: same 2 cookies, same URL, varying the .NET transport
// configuration. Answers "does Google's edge fingerprint .NET differently from
// Python/Chrome to the point of answering 302?".
//
// Run: dotnet run --project tests/probe302 -- <account> [--live <live.json>]

using System.Net;
using System.Text.Json.Nodes;

var account = args.Length > 0 ? args[0] : "kimperiod0126";
var liveFile = args.Contains("--live")
    ? args[Array.IndexOf(args, "--live") + 1]
    : "";

var poolFile = Path.Combine(
    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
    "MyGeminiWebMcp", "accounts.json");

var doc = JsonNode.Parse(File.ReadAllText(poolFile)) as JsonObject;
var acc = (doc?["accounts"] as JsonArray)?
    .OfType<JsonObject>()
    .FirstOrDefault(a => (string?)a["name"] == account);

if (acc is null)
{
    Console.Error.WriteLine($"account {account} not in {poolFile}");
    return 1;
}

string psid = (string?)acc["psid"] ?? "";
string psidts = (string?)acc["psidts"] ?? "";

if (liveFile.Length > 0 && File.Exists(liveFile))
{
    var live = JsonNode.Parse(File.ReadAllText(liveFile)) as JsonObject;
    if (live is not null)
    {
        psid = live["__Secure-1PSID"]?.ToString() ?? psid;
        psidts = live["__Secure-1PSIDTS"]?.ToString() ?? psidts;
    }
}

Console.WriteLine($"account = {account}");
Console.WriteLine($"psidts  = {psidts[..Math.Min(30, psidts.Length)]}...");
Console.WriteLine();

const string url = "https://gemini.google.com/app";
const string chromeUa =
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " +
    "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36";

async Task Scenario(string label, bool redirect, bool withOrigin,
                     bool browserHeaders, int? httpMajor, int? httpMinor)
{
    using var handler = new HttpClientHandler
    {
        UseCookies = false,
        AllowAutoRedirect = redirect,
        AutomaticDecompression = DecompressionMethods.GZip | DecompressionMethods.Deflate
            | DecompressionMethods.Brotli,
    };
    using var http = new HttpClient(handler) { Timeout = TimeSpan.FromMinutes(2) };

    using var req = new HttpRequestMessage(HttpMethod.Get, url);
    if (httpMajor is not null)
    {
        req.Version = new Version(httpMajor.Value, httpMinor ?? 1);
        req.VersionPolicy = HttpVersionPolicy.RequestVersionExact;
    }
    req.Headers.TryAddWithoutValidation("User-Agent", chromeUa);
    if (withOrigin)
    {
        req.Headers.TryAddWithoutValidation("Origin", "https://gemini.google.com");
        req.Headers.TryAddWithoutValidation("Referer", "https://gemini.google.com/");
    }
    if (browserHeaders)
    {
        req.Headers.TryAddWithoutValidation("Accept",
            "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8");
        req.Headers.TryAddWithoutValidation("Accept-Language", "en-US,en;q=0.9");
        req.Headers.TryAddWithoutValidation("Sec-Fetch-Dest", "document");
        req.Headers.TryAddWithoutValidation("Sec-Fetch-Mode", "navigate");
        req.Headers.TryAddWithoutValidation("Sec-Fetch-Site", "same-origin");
        req.Headers.TryAddWithoutValidation("Sec-Fetch-User", "?1");
        req.Headers.TryAddWithoutValidation("Upgrade-Insecure-Requests", "1");
    }
    req.Headers.TryAddWithoutValidation("Cookie",
        $"__Secure-1PSID={psid}; __Secure-1PSIDTS={psidts}");

    using var resp = await http.SendAsync(req);
    string body = await resp.Content.ReadAsStringAsync();
    Console.WriteLine(
        $"  {label,-40} status={(int)resp.StatusCode} " +
        $"token={(body.Contains("SNlM0e") ? "YES" : "no "),-3} " +
        $"loc={resp.Headers.Location?.ToString() ?? "-"} " +
        $"final={resp.RequestMessage?.RequestUri}");
}

Console.WriteLine("--- .NET transport matrix (identical 2 cookies throughout) ---");
await Scenario("redirect=ON,  minimal headers", true, true, false, null, null);
await Scenario("redirect=OFF, minimal headers", false, true, false, null, null);
await Scenario("redirect=OFF, browser headers", false, false, true, null, null);
await Scenario("redirect=OFF, http/1.1 forced", false, true, false, 1, 1);
await Scenario("redirect=OFF, no Origin/Referer", false, false, false, null, null);

return 0;
