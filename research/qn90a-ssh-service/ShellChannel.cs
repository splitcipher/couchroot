using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.DevTunnels.Ssh;

internal sealed class ShellChannel : IDisposable
{
    private readonly SshChannel channel;
    private readonly string? command;
    private readonly CancellationTokenSource cancellation = new();
    private readonly object lifecycle = new();
    private int terminated;
    private Process? process;
    private int processId;
    private bool processGroup;
    private int started;
    private int disposed;

    private ShellChannel(SshChannel channel, string? command)
    {
        this.channel = channel;
        this.command = command;
    }

    public static ShellChannel Create(SshChannel channel, string? command) => new(channel, command);

    public void Start()
    {
        lock (lifecycle)
        {
            if (started != 0 || disposed != 0) return;
            started = 1;
            _ = RunAsync();
        }
    }

    internal static int DrainMilliseconds = 5000;

    private async Task RunAsync()
    {
        try
        {
            var start = CreateProcess(command);
            process = Process.Start(start) ?? throw new InvalidOperationException("failed to start shell");
            processId = process.Id;
            processGroup = File.Exists("/usr/bin/setsid");
            using var sshStream = new SshStream(channel);
            var input = CopyInputAsync(sshStream, process.StandardInput, cancellation.Token);
            var stdout = CopyOutputAsync(process.StandardOutput.BaseStream, extendedData: false);
            var stderr = CopyOutputAsync(process.StandardError.BaseStream, extendedData: true);
            await Task.Run(() => process.WaitForExit(), cancellation.Token).ConfigureAwait(false);
            var exitCode = process.ExitCode;
            // Descendants may retain pipe writers after the shell exits. Kill
            // those writers without cancelling buffered stdout/stderr delivery.
            TerminateProcesses();
            // A descendant that left the process group can hold the pipes open
            // for ever. Deliver what arrives within the bound, then close the
            // pipes so the client still receives the real exit status.
            var drained = Task.WhenAll(stdout, stderr);
            if (await Task.WhenAny(drained, Task.Delay(DrainMilliseconds)).ConfigureAwait(false) != drained)
            {
                try { process.StandardOutput.Dispose(); } catch { }
                try { process.StandardError.Dispose(); } catch { }
                await Task.WhenAny(drained, Task.Delay(1000)).ConfigureAwait(false);
            }
            _ = drained.ContinueWith(t => _ = t.Exception, TaskScheduler.Default);
            await channel.CloseAsync((uint)exitCode).ConfigureAwait(false);
            cancellation.Cancel();
            try { await input.ConfigureAwait(false); } catch { }
        }
        catch
        {
            try { await channel.CloseAsync(1).ConfigureAwait(false); } catch { }
        }
        finally
        {
            Dispose();
            process?.Dispose();
            cancellation.Dispose();
        }
    }

    private static ProcessStartInfo CreateProcess(string? command)
    {
        var bash = "/bin/bash";
        var setsid = "/usr/bin/setsid";
        var start = new ProcessStartInfo
        {
            FileName = File.Exists(setsid) ? setsid : bash,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
        };
        if (File.Exists(setsid))
        {
            start.ArgumentList.Add(bash);
        }
        start.ArgumentList.Add("--noprofile");
        start.ArgumentList.Add("--norc");
        if (command == null)
        {
            start.ArgumentList.Add("-i");
        }
        else
        {
            start.ArgumentList.Add("-c");
            start.ArgumentList.Add(command);
        }
        start.Environment.Clear();
        start.Environment["HOME"] = Environment.GetEnvironmentVariable("HOME") ?? "/root";
        start.Environment["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin";
        start.Environment["LANG"] = "C";
        start.Environment["TERM"] = "dumb";
        start.Environment["SHELL"] = bash;
        return start;
    }

    private async Task CopyOutputAsync(Stream input, bool extendedData)
    {
        var buffer = new byte[16384];
        while (!channel.IsClosed)
        {
            var count = await input.ReadAsync(buffer, 0, buffer.Length, cancellation.Token).ConfigureAwait(false);
            if (count == 0)
            {
                break;
            }
            await ((FlowControlledSession)channel.Session).SendOutputAsync(
                channel, Microsoft.DevTunnels.Ssh.Buffer.From(buffer, 0, count), extendedData, cancellation.Token)
                .ConfigureAwait(false);
        }
    }

    private static async Task CopyInputAsync(Stream input, StreamWriter output, CancellationToken cancellation)
    {
        try
        {
            await input.CopyToAsync(output.BaseStream, 32768, cancellation).ConfigureAwait(false);
        }
        catch { }
        finally
        {
            try { output.Close(); } catch { }
        }
    }

    public void Dispose()
    {
        lock (lifecycle)
        {
            if (disposed != 0) return;
            disposed = 1;
            cancellation.Cancel();
            TerminateProcesses();
            if (started == 0) cancellation.Dispose();
        }
    }

    private void TerminateProcesses()
    {
        lock (lifecycle)
        {
            if (Interlocked.Exchange(ref terminated, 1) != 0) return;
            var current = process;
            if (current == null) return;
            try
            {
                if (processGroup)
                {
                    if (GroupExists(processId))
                    {
                        kill(-processId, 15);
                        Thread.Sleep(250);
                    }
                    if (GroupExists(processId)) kill(-processId, 9);
                }
                else if (!current.HasExited)
                {
                    kill(processId, 15);
                    if (!current.WaitForExit(1000))
                    {
                        kill(processId, 9);
                        current.WaitForExit(1000);
                    }
                }
            }
            catch { }
        }
    }

    private static bool GroupExists(int processGroup)
    {
        try { return kill(-processGroup, 0) == 0; }
        catch { return false; }
    }

    [DllImport("libc")]
    private static extern int kill(int pid, int signal);
}
