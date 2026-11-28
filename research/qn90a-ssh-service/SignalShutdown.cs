using System;
using System.Reflection;
using System.Threading;

// Keep the 3.1 binary compatible with QN90A, but use the runtime-dispatched
// POSIX API on S90D (6.0+). ProcessExit alone no longer handles SIGTERM there.
// Neither path installs a managed callback into a native POSIX signal handler.
internal sealed class SignalShutdown : IDisposable
{
    private readonly CancellationTokenSource shutdown;
    private readonly ManualResetEventSlim completed = new(false);
    private readonly IDisposable? termRegistration;
    private readonly PropertyInfo? cancelSignal;
    private int requested;

    public SignalShutdown(CancellationTokenSource shutdown)
    {
        this.shutdown = shutdown;
        if (Environment.Version.Major >= 6)
        {
            // Resolve the newer API only on newer runtimes; no static reference
            // to its types may enter the netcoreapp3.1 assembly contract.
            var registration = Type.GetType("System.Runtime.InteropServices.PosixSignalRegistration, System.Runtime.InteropServices", true)!;
            var signal = Type.GetType("System.Runtime.InteropServices.PosixSignal, System.Runtime.InteropServices", true)!;
            var context = Type.GetType("System.Runtime.InteropServices.PosixSignalContext, System.Runtime.InteropServices", true)!;
            cancelSignal = context.GetProperty("Cancel") ?? throw new MissingMemberException(context.FullName, "Cancel");
            var callbackType = typeof(Action<>).MakeGenericType(context);
            var callback = Delegate.CreateDelegate(callbackType, this,
                typeof(SignalShutdown).GetMethod(nameof(OnPosixSignal), BindingFlags.Instance | BindingFlags.NonPublic)!);
            termRegistration = (IDisposable)registration.GetMethod("Create", new[] { signal, callbackType })!
                .Invoke(null, new[] { Enum.Parse(signal, "SIGTERM"), callback })!;
        }
        AppDomain.CurrentDomain.ProcessExit += OnProcessExit;
        Console.CancelKeyPress += OnCancelKeyPress;
    }

    private void OnPosixSignal(object context)
    {
        // The runtime invokes this on a managed thread, outside signal context.
        cancelSignal!.SetValue(context, true);
        RequestShutdown();
    }

    private void RequestShutdown()
    {
        if (Interlocked.Exchange(ref requested, 1) == 0)
        {
            try { shutdown.Cancel(); } catch (ObjectDisposedException) { }
        }
    }

    private void OnProcessExit(object? sender, EventArgs args)
    {
        RequestShutdown();
        // The main path disposes channels/children before acknowledging shutdown.
        // Bound this wait; a stuck cleanup must not hold process exit indefinitely.
        Environment.ExitCode = completed.Wait(TimeSpan.FromSeconds(10)) ? 0 : 1;
    }

    private void OnCancelKeyPress(object? sender, ConsoleCancelEventArgs args)
    {
        args.Cancel = true;
        RequestShutdown();
    }

    public void Dispose()
    {
        completed.Set();
        termRegistration?.Dispose();
        AppDomain.CurrentDomain.ProcessExit -= OnProcessExit;
        Console.CancelKeyPress -= OnCancelKeyPress;
        // Do not dispose completed while a ProcessExit callback may be waiting.
    }
}
