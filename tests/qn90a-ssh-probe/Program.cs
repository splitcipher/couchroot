using System;
using System.Diagnostics;
using System.Net.Sockets;
using System.Reflection;
using System.Security.Claims;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.DevTunnels.Ssh;
using Microsoft.DevTunnels.Ssh.Messages;

// A deliberately slow protocol peer. Account incoming DATA and EXTENDED_DATA
// against one advertised budget, independently of the service implementation.
sealed class ProbeSession : SshClientSession
{
    private readonly object gate = new();
    private int credit = 32768;
    public int Stdout, Stderr;
    public string? Failure;
    public ProbeSession(SshSessionConfiguration config) : base(config, new TraceSource("probe")) { }
    protected override Task HandleMessageAsync(SshMessage message, CancellationToken cancellation)
    {
        if (message is ChannelDataMessage data) Receive(data.Data.Count, false);
        else if (message is ChannelExtendedDataMessage extended) Receive(extended.Data.Count, true);
        else return base.HandleMessageAsync(message, cancellation);
        return Task.CompletedTask;
    }
    private void Receive(int count, bool stderr)
    {
        lock (gate)
        {
            if (count > 4096) Failure = "peer exceeded channel packet limit";
            credit -= count;
            if (credit < 0) Failure = "peer exceeded shared receive window";
            if (stderr) Stderr += count; else Stdout += count;
        }
    }
    public async Task GrantAsync(SshChannel channel)
    {
        lock (gate) credit += 1048576;
        var method = typeof(SshSession).GetMethod("SendMessageAsync", BindingFlags.Instance | BindingFlags.NonPublic)!;
        await ((Task)method.Invoke(this, new object[] {
            new ChannelWindowAdjustMessage { RecipientChannel = channel.RemoteChannelId, BytesToAdd = 1048576 }, CancellationToken.None })!);
    }
}
static class Program
{
    static async Task<int> Main(string[] args)
    {
        try
        {
            var config = new SshSessionConfiguration(useSecurity: true, enableReconnect: false);
            config.AddMessage(typeof(ChannelExtendedDataMessage));
            using var client = new TcpClient();
            await client.ConnectAsync(args[0], int.Parse(args[1]));
            using var session = new ProbeSession(config);
            var expected = KeyPair.ImportKeyFile(args[3]);
            session.Authenticating += (_, e) => e.AuthenticationTask = Task.FromResult<ClaimsPrincipal?>(
                e.PublicKey != null && e.PublicKey.GetPublicKeyBytes() == expected.GetPublicKeyBytes()
                    ? new ClaimsPrincipal(new ClaimsIdentity("pinned-host")) : null);
            using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(12));
            await session.ConnectAsync(client.GetStream(), deadline.Token);
            if (!await session.AuthenticateAsync(new SshClientCredentials("root", KeyPair.ImportKeyFile(args[2])), deadline.Token))
                throw new Exception("authentication failed");
            if (args[4] == "forward")
            {
                try
                {
                    using var forwarded = await session.OpenChannelAsync(new PortForwardChannelOpenMessage {
                        ChannelType = "direct-tcpip", Host = "127.0.0.1", Port = 80,
                        OriginatorIPAddress = "127.0.0.1", OriginatorPort = 12345,
                    }, null, deadline.Token);
                    throw new Exception("forwarding was accepted");
                }
                catch (SshChannelException ex) when (
                    ex.OpenFailureReason == SshChannelOpenFailureReason.AdministrativelyProhibited)
                {
                    Console.WriteLine("PASS forward: SSH channel-open failure reason 1 (administratively prohibited)");
                    return 0;
                }
            }
            var channel = await session.OpenChannelAsync(new ChannelOpenMessage {
                ChannelType = "session", MaxWindowSize = 32768, MaxPacketSize = 4096 }, null, deadline.Token);
            var closed = new TaskCompletionSource<uint?>(TaskCreationOptions.RunContinuationsAsynchronously);
            channel.Closed += (_, e) => closed.TrySetResult(e.ExitStatus);
            var mode = args[4];
            var command = mode == "stdout" ? "head -c 65536 /dev/zero" : mode == "stderr" ?
                "head -c 262144 /dev/zero >&2" : "head -c 65536 /dev/zero; head -c 65536 /dev/zero >&2";
            if (!await channel.RequestAsync(new CommandRequestMessage { Command = command, WantReply = true }, deadline.Token))
                throw new Exception("exec refused");
            await Task.Delay(1000, deadline.Token);
            if (session.Failure != null) throw new Exception(session.Failure);
            if (closed.Task.IsCompleted) throw new Exception("channel closed before buffered output could drain");
            await session.GrantAsync(channel);
            if (await Task.WhenAny(closed.Task, Task.Delay(8000, deadline.Token)) != closed.Task)
                throw new Exception("channel did not finish after window adjustment");
            if (session.Failure != null) throw new Exception(session.Failure);
            var expectedOut = mode == "stderr" ? 0 : 65536;
            var expectedErr = mode == "stdout" ? 0 : mode == "stderr" ? 262144 : 65536;
            if (closed.Task.Result != 0 || session.Stdout != expectedOut || session.Stderr != expectedErr)
                throw new Exception($"incomplete output: stdout={session.Stdout}, stderr={session.Stderr}, exit={closed.Task.Result}");
            Console.WriteLine($"PASS {mode}: stdout={session.Stdout} stderr={session.Stderr}; shared window and packet limits respected");
            return 0;
        }
        catch (Exception ex) { Console.Error.WriteLine(ex.Message); return 1; }
    }
}
