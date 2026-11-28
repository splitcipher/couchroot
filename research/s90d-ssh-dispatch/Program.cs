using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;

// Runtime trial only. The parent unit's TimeoutStartSec covers CLR initialization;
// this deadline covers the complete submission shell, including a stalled D-Bus call.
internal static class Program
{
    private static int Main(string[] args)
    {
        try
        {
            if (args.Length != 1 || (args[0] != "submit" && args[0] != "rollback"))
                return 64;
            string directory = AppContext.BaseDirectory.TrimEnd('/');
            if (!Regex.IsMatch(directory, "^/run/couchroot-s90d-trial-[0-9a-f]{32}/payload$"))
                return 64;
            // Submission is only supported inside the disposable parent. Its
            // non-ignored post failure and KillMode cover SIGKILL of this CLR,
            // when no managed finally/deadline handler can possibly execute.
            if (args[0] == "submit" && !InParentUnit(directory)) return 64;
            return Run(directory + "/" + args[0] + ".sh", args[0] == "submit" ? 1800 : 20000);
        }
        catch (Exception error)
        {
            Console.Error.WriteLine("S90D dispatcher refused: " + error.Message);
            return 70;
        }
    }

    private static bool InParentUnit(string directory)
    {
        string unit = Path.GetFileName(Path.GetDirectoryName(directory)) + "-probe.service";
        foreach (string line in File.ReadAllLines("/proc/self/cgroup"))
        {
            string[] fields = line.Split(new[] { ':' }, 3);
            if (fields.Length == 3 && (fields[1] == "name=systemd" || (fields[0] == "0" && fields[1] == ""))
                && fields[2] == "/system.slice/" + unit) return true;
        }
        return false;
    }

    internal static int Run(string script, int milliseconds)
    {
        var info = new ProcessStartInfo("/usr/bin/setsid") { UseShellExecute = false };
        info.ArgumentList.Add("/bin/sh");
        info.ArgumentList.Add(script);
        info.Environment.Clear();
        info.Environment["PATH"] = "/usr/bin:/bin";
        info.Environment["LC_ALL"] = "C";
        using var process = Process.Start(info) ?? throw new IOException("Cannot start submission");
        if (process.WaitForExit(milliseconds)) return process.ExitCode;
        // setsid execs the shell; its PID is also its session/process-group ID.
        // Keep the child unreaped until after signaling to avoid PID reuse.
        kill(-process.Id, 9);
        try { process.Kill(); } catch (InvalidOperationException) { }
        if (!process.WaitForExit(200)) return 71; // outer unit deadline is the last bound
        return 124; // submission outcome is uncertain; never claim readiness
    }

    [DllImport("libc", SetLastError = true)]
    private static extern int kill(int pid, int signal);
}
