using System;
using System.Collections.Concurrent;
using System.Diagnostics;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.DevTunnels.Ssh;
using Microsoft.DevTunnels.Ssh.Messages;
using SshBuffer = Microsoft.DevTunnels.Ssh.Buffer;

// 3.12.42 has no extended-data send API. Own the output credit for BOTH streams
// and intercept its window adjustments. Never mix this adapter with Channel.SendAsync.
// Only the pinned session serializer is invoked internally; window state is ours.
internal sealed class FlowControlledSession : SshServerSession
{
    private static readonly MethodInfo SendMessageMethod = typeof(SshSession).GetMethod(
        "SendMessageAsync", BindingFlags.Instance | BindingFlags.NonPublic,
        null, new[] { typeof(SshMessage), typeof(CancellationToken) }, null)
        ?? throw new NotSupportedException("Pinned SSH serializer is unavailable");
    private readonly ConcurrentDictionary<uint, OutputWindow> outputs = new();

    public FlowControlledSession(SshSessionConfiguration configuration, TraceSource trace)
        : base(configuration, trace) { }

    public void AddOutputChannel(SshChannel channel)
    {
        var output = new OutputWindow(channel.OpenMessage.MaxWindowSize, channel.MaxPacketSize);
        if (!outputs.TryAdd(channel.ChannelId, output)) throw new InvalidOperationException("Duplicate channel");
        channel.Closed += (_, _) =>
        {
            if (outputs.TryRemove(channel.ChannelId, out var removed)) removed.Close();
        };
    }

    protected override Task HandleMessageAsync(SshMessage message, CancellationToken cancellation)
    {
        if (message is ChannelWindowAdjustMessage adjustment &&
            outputs.TryGetValue(adjustment.RecipientChannel, out var output))
        {
            output.Adjust(adjustment.BytesToAdd);
            // The library's output window is unused for these channels. Do not
            // update a second counter or let stdout bypass our shared counter.
            return Task.CompletedTask;
        }
        return base.HandleMessageAsync(message, cancellation);
    }

    public async Task SendOutputAsync(SshChannel channel, SshBuffer data, bool stderr, CancellationToken cancellation)
    {
        if (!outputs.TryGetValue(channel.ChannelId, out var output))
            throw new ObjectDisposedException(nameof(SshChannel));
        using var linked = CancellationTokenSource.CreateLinkedTokenSource(cancellation, output.Closed);
        await output.Writer.WaitAsync(linked.Token).ConfigureAwait(false);
        try
        {
            var offset = 0;
            while (offset < data.Count)
            {
                var count = await output.ReserveAsync(data.Count - offset, linked.Token).ConfigureAwait(false);
                ChannelMessage message = stderr
                    ? new ChannelExtendedDataMessage { RecipientChannel = channel.RemoteChannelId, DataTypeCode = 1, Data = data.Slice(offset, count) }
                    : new ChannelDataMessage { RecipientChannel = channel.RemoteChannelId, Data = data.Slice(offset, count) };
                await ((Task)SendMessageMethod.Invoke(this, new object[] { message, linked.Token })!).ConfigureAwait(false);
                offset += count;
            }
        }
        finally { output.Writer.Release(); }
    }

    private sealed class OutputWindow
    {
        private readonly object gate = new();
        private readonly SemaphoreSlim changed = new(0, 1);
        private readonly CancellationTokenSource closed = new();
        private readonly uint packetSize;
        private uint available;
        public readonly SemaphoreSlim Writer = new(1, 1);
        public CancellationToken Closed => closed.Token;

        public OutputWindow(uint available, uint packetSize)
        {
            if (packetSize == 0) throw new ArgumentException("Zero channel packet size");
            this.available = available;
            this.packetSize = packetSize;
        }

        public void Adjust(uint count)
        {
            lock (gate)
            {
                if (count > uint.MaxValue - available)
                    throw new SshConnectionException("Channel window overflow", SshDisconnectReason.ProtocolError);
                available += count;
                if (changed.CurrentCount == 0) changed.Release();
            }
        }

        public async Task<int> ReserveAsync(int remaining, CancellationToken cancellation)
        {
            while (true)
            {
                cancellation.ThrowIfCancellationRequested();
                lock (gate)
                {
                    var count = (int)Math.Min((uint)remaining, Math.Min(available, packetSize));
                    if (count != 0)
                    {
                        available -= (uint)count;
                        return count;
                    }
                }
                await changed.WaitAsync(cancellation).ConfigureAwait(false);
            }
        }

        public void Close() => closed.Cancel();
    }
}
