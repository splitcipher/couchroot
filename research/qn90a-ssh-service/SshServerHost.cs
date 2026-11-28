using System;
using System.Collections.Concurrent;
using System.Diagnostics;
using System.Net.Sockets;
using System.Security.Claims;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.DevTunnels.Ssh;
using Microsoft.DevTunnels.Ssh.Algorithms;
using Microsoft.DevTunnels.Ssh.Events;
using Microsoft.DevTunnels.Ssh.Keys;
using Microsoft.DevTunnels.Ssh.Messages;

internal sealed class SshServerHost : IDisposable
{
    private readonly Program.Options options;
    private readonly SshSessionConfiguration configuration;
    private readonly IKeyPair hostKey;
    private readonly TraceSource trace;
    private int disposed;
    private readonly IKeyPair authorizedKey;
    private readonly ConcurrentDictionary<SshChannel, ShellChannel> channels = new();
    private readonly ConcurrentDictionary<SshServerSession, CancellationTokenSource> sessions = new();
    private int channelCount;

    public SshServerHost(
        Program.Options options,
        IKeyPair hostKey,
        IKeyPair authorizedKey,
        TraceSource trace)
    {
        this.options = options;
        this.authorizedKey = authorizedKey;
        this.hostKey = hostKey;
        this.trace = trace;
        configuration = new SshSessionConfiguration(
            useSecurity: true,
            enableCompression: false,
            enableReconnect: false);
        configuration.AuthenticationMethods.Clear();
        configuration.AuthenticationMethods.Add(AuthenticationMethods.PublicKey);
        configuration.MaxClientAuthenticationAttempts = 3;
    }

    public async Task RunAsync(CancellationToken cancellation, Action? listening = null)
    {
        var listener = new TcpListener(options.Bind, options.Port);
        try
        {
            var elapsed = Stopwatch.StartNew();
            while (true)
            {
                cancellation.ThrowIfCancellationRequested();
                try { listener.Start(); break; }
                catch (SocketException ex) when (
                    (ex.SocketErrorCode == SocketError.AddressNotAvailable ||
                     ex.SocketErrorCode == SocketError.AddressAlreadyInUse ||
                     ex.SocketErrorCode == SocketError.NetworkDown) &&
                    elapsed.Elapsed < TimeSpan.FromSeconds(options.BindRetrySeconds))
                {
                    listener.Stop();
                    await Task.Delay(250, cancellation).ConfigureAwait(false);
                }
            }
            listening?.Invoke();
            using var registration = cancellation.Register(listener.Stop);
            var consecutiveFailures = 0;
            while (!cancellation.IsCancellationRequested)
            {
                TcpClient? client = null;
                try
                {
                    client = await listener.AcceptTcpClientAsync().ConfigureAwait(false);
                    if (cancellation.IsCancellationRequested || sessions.Count >= options.MaxSessions)
                    {
                        client.Dispose();
                        continue;
                    }
                    ConfigureSocket(client);
                    var accepted = client;
                    var session = new FlowControlledSession(configuration, trace)
                    {
                        Credentials = new SshServerCredentials(hostKey),
                    };
                    session.Authenticating += OnAuthenticating;
                    session.ChannelOpening += OnChannelOpening;
                    session.Closed += (_, _) =>
                    {
                        if (sessions.TryRemove(session, out var lifetime)) lifetime.Dispose();
                        accepted.Dispose();
                    };
                    OnSessionOpened(this, session);
                    _ = ConnectSessionAsync(session, accepted, cancellation);
                    consecutiveFailures = 0;
                }
                catch (SocketException) when (cancellation.IsCancellationRequested) { break; }
                catch (ObjectDisposedException) when (cancellation.IsCancellationRequested) { break; }
                catch (Exception ex) when (!(ex is OperationCanceledException))
                {
                    // One aborted connection, a brief network loss or descriptor
                    // pressure must not end the only listener until reboot. A
                    // listener that keeps failing exits so a restart can rebind.
                    client?.Dispose();
                    trace.TraceEvent(TraceEventType.Warning, 2, "accept: " + ex.Message);
                    if (++consecutiveFailures >= MaxConsecutiveAcceptFailures) throw;
                    await Task.Delay(200, cancellation).ConfigureAwait(false);
                }
            }
        }
        catch (OperationCanceledException) when (cancellation.IsCancellationRequested) { }
        finally
        {
            listener.Stop();
            Dispose();
        }
    }

    internal const int MaxConsecutiveAcceptFailures = 50;

    // A client that disappears without closing (sleep, Wi-Fi loss) would hold a
    // session slot for the whole authenticated lifetime. Let the kernel notice.
    private static void ConfigureSocket(TcpClient client)
    {
        client.NoDelay = true;
        try
        {
            client.Client.SetSocketOption(SocketOptionLevel.Socket, SocketOptionName.KeepAlive, true);
            client.Client.SetSocketOption(SocketOptionLevel.Tcp, SocketOptionName.TcpKeepAliveTime, 30);
            client.Client.SetSocketOption(SocketOptionLevel.Tcp, SocketOptionName.TcpKeepAliveInterval, 10);
            client.Client.SetSocketOption(SocketOptionLevel.Tcp, SocketOptionName.TcpKeepAliveRetryCount, 3);
        }
        catch (SocketException) { /* Keepalive tuning is best effort on this kernel. */ }
    }

    private async Task ConnectSessionAsync(SshServerSession session, TcpClient client, CancellationToken cancellation)
    {
        try
        {
            await session.ConnectAsync(client.GetStream(), cancellation).ConfigureAwait(false);
        }
        catch (Exception ex)
        {
            trace.TraceEvent(TraceEventType.Warning, 1, ex.Message);
            // ConnectAsync failure is specific to this session. IsConnected=false
            // is also normal during a healthy handshake; never prune its peers.
            session.Dispose();
            client.Dispose();
        }
    }

    private void OnAuthenticating(object? sender, SshAuthenticatingEventArgs args)
    {
        var correctMethod = args.AuthenticationType == SshAuthenticationType.ClientPublicKey ||
            args.AuthenticationType == SshAuthenticationType.ClientPublicKeyQuery;
        var correctKey = args.PublicKey != null && Canonical(args.PublicKey) == Canonical(authorizedKey);
        if (!correctMethod || args.Username != "root" || !correctKey)
        {
            args.AuthenticationTask = Task.FromResult<ClaimsPrincipal?>(null);
            return;
        }

        var identity = args.AuthenticationType == SshAuthenticationType.ClientPublicKey
            ? new ClaimsIdentity("publickey")
            : new ClaimsIdentity();
        args.AuthenticationTask = Task.FromResult<ClaimsPrincipal?>(new ClaimsPrincipal(identity));
    }

    private void OnSessionOpened(object? sender, SshServerSession session)
    {
        if (sessions.Count >= options.MaxSessions)
        {
            session.Dispose();
            return;
        }

        var preauthentication = new CancellationTokenSource(TimeSpan.FromSeconds(15));
        if (!sessions.TryAdd(session, preauthentication))
        {
            preauthentication.Dispose();
            session.Dispose();
            return;
        }
        // Runs on a timer thread: an exception here would end the whole service.
        preauthentication.Token.Register(() => { try { session.Dispose(); } catch { } });
        session.ClientAuthenticated += (_, _) => ExtendAuthenticatedLifetime(session);
    }

    private void ExtendAuthenticatedLifetime(SshServerSession session)
    {
        if (!sessions.TryGetValue(session, out var previous))
        {
            return;
        }
        try { previous.CancelAfter(TimeSpan.FromMinutes(options.SessionLifetimeMinutes)); }
        catch (ObjectDisposedException) { /* The session closed concurrently. */ }
    }

    private void OnChannelOpening(object? sender, SshChannelOpeningEventArgs args)
    {
        if (!args.IsRemoteRequest || args.Channel.ChannelType != SshChannel.SessionChannelType ||
            args.Channel.Session.Principal?.Identity?.IsAuthenticated != true || args.Channel.MaxPacketSize == 0)
        {
            args.FailureReason = SshChannelOpenFailureReason.AdministrativelyProhibited;
            return;
        }
        if (Interlocked.Increment(ref channelCount) > options.MaxChannels)
        {
            Interlocked.Decrement(ref channelCount);
            args.FailureReason = SshChannelOpenFailureReason.ResourceShortage;
            return;
        }

        ((FlowControlledSession)args.Channel.Session).AddOutputChannel(args.Channel);
        args.Channel.Request += OnChannelRequest;
        args.Channel.Closed += (_, _) => Interlocked.Decrement(ref channelCount);
    }

    private void OnChannelRequest(object? sender, SshRequestEventArgs<ChannelRequestMessage> args)
    {
        if (args.Principal?.Identity?.IsAuthenticated != true ||
            (args.RequestType != ChannelRequestTypes.Command && args.RequestType != ChannelRequestTypes.Shell))
        {
            args.IsAuthorized = false;
            return;
        }

        var channel = (SshChannel)sender!;
        string? command = null;
        if (args.RequestType == ChannelRequestTypes.Command)
        {
            command = args.Request.ConvertTo<CommandRequestMessage>().Command;
            if (command == null || Encoding.UTF8.GetByteCount(command) > options.MaxCommandBytes)
            {
                args.IsAuthorized = false;
                return;
            }
        }

        if (!channels.TryAdd(channel, ShellChannel.Create(channel, command)))
        {
            args.IsAuthorized = false;
            return;
        }

        args.IsAuthorized = true;
        args.ResponseContinuation = _ =>
        {
            if (channels.TryGetValue(channel, out var shell)) shell.Start();
            return Task.CompletedTask;
        };
        channel.Closed += (_, _) =>
        {
            if (channels.TryRemove(channel, out var shell))
            {
                shell.Dispose();
            }
        };
    }

    private static Microsoft.DevTunnels.Ssh.Buffer Canonical(IKeyPair key) => key.GetPublicKeyBytes();

    public void Dispose()
    {
        if (Interlocked.Exchange(ref disposed, 1) != 0) return;
        foreach (var shell in channels.Values)
        {
            shell.Dispose();
        }
        channels.Clear();
        foreach (var session in sessions.Keys)
        {
            session.Dispose();
        }
        sessions.Clear();
    }
}
