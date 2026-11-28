using System;
using System.Diagnostics;
using System.IO;

// The caller holds the PID-file flock for this entire object's lifetime. An
// unsuccessful duplicate must never clear another instance's readiness marker.
internal sealed class ReadinessFile : IDisposable
{
    private readonly string path;
    private readonly string value;
    public ReadinessFile(string path, string token)
    {
        this.path = path;
        value = Process.GetCurrentProcess().Id + " " + token + "\n";
        if (path.Length == 0) return;
        if (File.Exists(path) && (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
            throw new InvalidOperationException("readiness path must not be a symlink");
        File.Delete(path);
    }

    public void Publish()
    {
        if (path.Length == 0) return;
        var temporary = path + "." + Guid.NewGuid().ToString("N");
        try
        {
            File.WriteAllText(temporary, value);
            File.Move(temporary, path);
        }
        finally { File.Delete(temporary); }
    }

    public void Dispose()
    {
        if (path.Length != 0 && File.Exists(path) && File.ReadAllText(path) == value)
            File.Delete(path);
    }
}
