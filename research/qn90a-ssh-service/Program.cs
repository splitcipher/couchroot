using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.DevTunnels.Ssh;

internal static class Program
{
    private static int Main(string[] args)
    {
        try
        {
            var options = Options.Parse(args);
            // Each running command parks pool threads on blocking pipe reads.
            System.Threading.ThreadPool.SetMinThreads(32, 32);
            return RunAsync(options).GetAwaiter().GetResult();
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine("SshService: " + ex.Message);
            return 64;
        }
    }

    internal const int RestartableFault = 70;

    private static async Task<int> RunAsync(Options options)
    {
        if (!options.AllowNonRoot && geteuid() != 0)
        {
            throw new InvalidOperationException("root is required; use --allow-non-root only for local tests");
        }

        var hostKey = KeyPair.ImportKeyFile(options.HostKey);
        var authorizedKey = KeyPair.ImportKeyFile(options.AuthorizedKey);
        if (!hostKey.HasPrivateKey)
        {
            throw new InvalidOperationException("host key does not contain a private key");
        }

        using var shutdown = new CancellationTokenSource();
        using var signals = new SignalShutdown(shutdown);
        using var pidFile = PidFile.Acquire(options.PidFile);
        using var readiness = new ReadinessFile(options.ReadyFile, options.StartupToken);
        var trace = new TraceSource("Couchroot.Ssh", SourceLevels.Warning);
        trace.Listeners.Add(new ConsoleTraceListener());
        using var host = new SshServerHost(
            options,
            hostKey,
            authorizedKey,
            trace);
        try
        {
            await host.RunAsync(shutdown.Token, readiness.Publish).ConfigureAwait(false);
        }
        catch (Exception ex)
        {
            // The listener failed after valid configuration and singleton
            // ownership: an address not yet available, or repeated accept
            // faults. A supervisor may retry this; exit 64 stays "do not".
            Console.Error.WriteLine("SshService: listener fault: " + ex.Message);
            return RestartableFault;
        }
        Console.Error.WriteLine("SshService: shutdown complete");
        return 0;
    }

    [DllImport("libc")]
    private static extern uint geteuid();

    internal sealed class Options
    {
        public IPAddress Bind { get; private set; } = IPAddress.None;
        public int Port { get; private set; }
        public string HostKey { get; private set; } = string.Empty;
        public string AuthorizedKey { get; private set; } = string.Empty;
        public string PidFile { get; private set; } = string.Empty;
        public string ReadyFile { get; private set; } = string.Empty;
        public string StartupToken { get; private set; } = string.Empty;
        public int BindRetrySeconds { get; private set; } = 120;
        public bool AllowNonRoot { get; private set; }
        // Automation opens one short connection per operation, sometimes in bursts.
        public int MaxSessions { get; private set; } = 16;
        public int MaxChannels { get; private set; } = 32;
        public int MaxCommandBytes { get; private set; } = 16384;
        public int SessionLifetimeMinutes { get; private set; } = 720;

        public static Options Parse(string[] args)
        {
            var result = new Options();
            for (var i = 0; i < args.Length; i++)
            {
                if (args[i] == "--allow-non-root")
                {
                    result.AllowNonRoot = true;
                    continue;
                }

                if (i + 1 >= args.Length)
                {
                    throw new ArgumentException("missing value for " + args[i]);
                }

                var value = args[++i];
                switch (args[i - 1])
                {
                    case "--bind":
                        if (!IPAddress.TryParse(value, out var address))
                        {
                            throw new ArgumentException("invalid bind address");
                        }
                        result.Bind = address;
                        break;
                    case "--port":
                        result.Port = Positive(value, 65535, "port");
                        break;
                    case "--host-key":
                        result.HostKey = ExistingFile(value, "host key");
                        break;
                    case "--authorized-key":
                        result.AuthorizedKey = ExistingFile(value, "authorized key");
                        break;
                    case "--pid-file":
                        result.PidFile = Path.GetFullPath(value);
                        break;
                    case "--ready-file":
                        result.ReadyFile = Path.GetFullPath(value);
                        break;
                    case "--startup-token":
                        if (!Guid.TryParseExact(value, "N", out _))
                            throw new ArgumentException("invalid startup token");
                        result.StartupToken = value;
                        break;
                    case "--bind-retry-seconds":
                        result.BindRetrySeconds = Positive(value, 600, "bind retry seconds");
                        break;
                    case "--max-sessions":
                        result.MaxSessions = Positive(value, 64, "max sessions");
                        break;
                    case "--max-channels":
                        result.MaxChannels = Positive(value, 128, "max channels");
                        break;
                    case "--max-command-bytes":
                        result.MaxCommandBytes = Positive(value, 65536, "max command bytes");
                        break;
                    case "--session-lifetime-minutes":
                        result.SessionLifetimeMinutes = Positive(value, 10080, "session lifetime");
                        break;
                    default:
                        throw new ArgumentException("unknown option: " + args[i - 1]);
                }
            }

            if (result.Bind == IPAddress.None || result.Port == 0 || result.HostKey.Length == 0 ||
                result.AuthorizedKey.Length == 0 || result.PidFile.Length == 0)
            {
                throw new ArgumentException("--bind, --port, --host-key, --authorized-key, and --pid-file are required");
            }
            if ((result.ReadyFile.Length == 0) != (result.StartupToken.Length == 0) ||
                (result.ReadyFile.Length != 0 && (result.ReadyFile == result.PidFile ||
                 result.ReadyFile == result.HostKey || result.ReadyFile == result.AuthorizedKey)))
                throw new ArgumentException("readiness requires a separate path and startup token");
            return result;
        }

        private static int Positive(string value, int maximum, string name)
        {
            if (!int.TryParse(value, out var parsed) || parsed < 1 || parsed > maximum)
            {
                throw new ArgumentException("invalid " + name);
            }
            return parsed;
        }

        private static string ExistingFile(string value, string name)
        {
            var path = Path.GetFullPath(value);
            if (!File.Exists(path))
            {
                throw new FileNotFoundException("missing " + name, path);
            }
            return path;
        }
    }
}
