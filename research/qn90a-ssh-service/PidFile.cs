using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

internal sealed class PidFile : IDisposable
{
    private const int LockExclusive = 2;
    private const int LockNonblocking = 4;
    private const int LockUnlock = 8;
    private readonly FileStream stream;

    private PidFile(FileStream stream)
    {
        this.stream = stream;
    }

    public static PidFile Acquire(string path)
    {
        if (File.Exists(path) && (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
        {
            throw new InvalidOperationException("PID file must not be a symlink");
        }

        var stream = new FileStream(path, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.ReadWrite);
        try
        {
            if (flock(stream.SafeFileHandle.DangerousGetHandle(), LockExclusive | LockNonblocking) != 0)
            {
                var error = Marshal.GetLastWin32Error();
                throw new InvalidOperationException("flock failed with native error " + error);
            }
            stream.SetLength(0);
            var bytes = Encoding.ASCII.GetBytes(Process.GetCurrentProcess().Id + "\n");
            stream.Write(bytes, 0, bytes.Length);
            stream.Flush(true);
            return new PidFile(stream);
        }
        catch
        {
            stream.Dispose();
            throw;
        }
    }

    public void Dispose()
    {
        try { flock(stream.SafeFileHandle.DangerousGetHandle(), LockUnlock); } catch { }
        stream.Dispose();
    }

    [DllImport("libc", SetLastError = true)]
    private static extern int flock(IntPtr descriptor, int operation);
}
