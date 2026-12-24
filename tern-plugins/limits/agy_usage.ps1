# Runs `agy --settings '{"modelProvider":""}' usage --json` attached to an
# offscreen Win32 ConPTY so agy's internal console allocation never flashes a
# Windows Terminal window when polled in the background by Tern on Windows.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

function Initialize-ConPtyRunner {
    if ('TernConPtyRunner' -as [type]) { return }
    $dll = Join-Path $env:TEMP 'tern_conpty_v1.dll'
    if (Test-Path -LiteralPath $dll) {
        try { Add-Type -Path $dll -ErrorAction Stop; return } catch {}
    }
    $src = @'
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

public static class TernConPtyRunner {
    const uint EXTENDED_STARTUPINFO_PRESENT = 0x00080000;
    const uint STARTF_USESTDHANDLES = 0x00000100;
    const int PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016;
    const uint WAIT_OBJECT_0 = 0x00000000;

    [StructLayout(LayoutKind.Sequential)] struct COORD { public short X; public short Y; }
    [StructLayout(LayoutKind.Sequential)] struct SECURITY_ATTRIBUTES {
        public int nLength; public IntPtr lpSecurityDescriptor; public bool bInheritHandle;
    }
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)] struct STARTUPINFO {
        public int cb; public string lpReserved; public string lpDesktop; public string lpTitle;
        public int dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute;
        public uint dwFlags;
        public short wShowWindow, cbReserved2;
        public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError;
    }
    [StructLayout(LayoutKind.Sequential)] struct STARTUPINFOEX {
        public STARTUPINFO StartupInfo; public IntPtr lpAttributeList;
    }
    [StructLayout(LayoutKind.Sequential)] struct PROCESS_INFORMATION {
        public IntPtr hProcess, hThread; public int dwProcessId, dwThreadId;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool CreatePipe(out IntPtr hRead, out IntPtr hWrite, ref SECURITY_ATTRIBUTES sa, uint size);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool SetHandleInformation(IntPtr hObject, uint dwMask, uint dwFlags);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern int CreatePseudoConsole(COORD size, IntPtr hInput, IntPtr hOutput, uint flags, out IntPtr hPC);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern void ClosePseudoConsole(IntPtr hPC);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool InitializeProcThreadAttributeList(IntPtr list, int count, int flags, ref IntPtr size);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool UpdateProcThreadAttribute(IntPtr list, uint flags, IntPtr attr, IntPtr val, IntPtr cbSize, IntPtr prev, IntPtr retSize);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern void DeleteProcThreadAttributeList(IntPtr list);
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool CreateProcessW(string app, string cmd, IntPtr pa, IntPtr ta, bool inherit, uint flags, IntPtr env, string cwd, ref STARTUPINFOEX si, out PROCESS_INFORMATION pi);
    [DllImport("kernel32.dll")] static extern uint WaitForSingleObject(IntPtr h, uint ms);
    [DllImport("kernel32.dll")] static extern bool TerminateProcess(IntPtr h, uint exitCode);
    [DllImport("kernel32.dll")] static extern bool GetExitCodeProcess(IntPtr h, out uint exitCode);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll")] static extern bool ReadFile(IntPtr h, byte[] buf, uint toRead, out uint read, IntPtr ov);

    public sealed class RunResult {
        public int ExitCode;
        public string Stdout;
        public string Stderr;
    }

    public static RunResult Run(string commandLine, int timeoutMs) {
        var sa = new SECURITY_ATTRIBUTES { nLength = Marshal.SizeOf(typeof(SECURITY_ATTRIBUTES)), bInheritHandle = true };
        IntPtr ptyInR = IntPtr.Zero, ptyInW = IntPtr.Zero;
        IntPtr ptyOutR = IntPtr.Zero, ptyOutW = IntPtr.Zero;
        IntPtr outR = IntPtr.Zero, outW = IntPtr.Zero;
        IntPtr errR = IntPtr.Zero, errW = IntPtr.Zero;
        IntPtr hPC = IntPtr.Zero, attrList = IntPtr.Zero;
        try {
            if (!CreatePipe(out ptyInR, out ptyInW, ref sa, 0) ||
                !CreatePipe(out ptyOutR, out ptyOutW, ref sa, 0) ||
                !CreatePipe(out outR, out outW, ref sa, 0) ||
                !CreatePipe(out errR, out errW, ref sa, 0)) {
                throw new IOException("CreatePipe failed: " + Marshal.GetLastWin32Error());
            }
            // Only the child's write ends should be inheritable.
            SetHandleInformation(outR, 1, 0);
            SetHandleInformation(errR, 1, 0);
            SetHandleInformation(ptyInW, 1, 0);
            SetHandleInformation(ptyOutR, 1, 0);

            int hr = CreatePseudoConsole(new COORD { X = 120, Y = 30 }, ptyInR, ptyOutW, 0, out hPC);
            CloseHandle(ptyInR); ptyInR = IntPtr.Zero;
            CloseHandle(ptyOutW); ptyOutW = IntPtr.Zero;
            if (hr != 0) throw new IOException("CreatePseudoConsole failed: 0x" + hr.ToString("X8"));

            IntPtr attrSize = IntPtr.Zero;
            InitializeProcThreadAttributeList(IntPtr.Zero, 1, 0, ref attrSize);
            attrList = Marshal.AllocHGlobal(attrSize);
            if (!InitializeProcThreadAttributeList(attrList, 1, 0, ref attrSize))
                throw new IOException("InitializeProcThreadAttributeList failed: " + Marshal.GetLastWin32Error());
            if (!UpdateProcThreadAttribute(attrList, 0, (IntPtr)PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, hPC, (IntPtr)IntPtr.Size, IntPtr.Zero, IntPtr.Zero))
                throw new IOException("UpdateProcThreadAttribute failed: " + Marshal.GetLastWin32Error());

            var si = new STARTUPINFOEX();
            si.StartupInfo.cb = Marshal.SizeOf(typeof(STARTUPINFOEX));
            si.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
            si.StartupInfo.hStdInput = IntPtr.Zero;
            si.StartupInfo.hStdOutput = outW;
            si.StartupInfo.hStdError = errW;
            si.lpAttributeList = attrList;

            PROCESS_INFORMATION pi;
            if (!CreateProcessW(null, commandLine, IntPtr.Zero, IntPtr.Zero, true, EXTENDED_STARTUPINFO_PRESENT, IntPtr.Zero, null, ref si, out pi))
                throw new IOException("CreateProcessW failed: " + Marshal.GetLastWin32Error());

            CloseHandle(outW); outW = IntPtr.Zero;
            CloseHandle(errW); errW = IntPtr.Zero;

            var outMs = new MemoryStream();
            var errMs = new MemoryStream();
            var tOut = new Thread(() => {
                byte[] buf = new byte[4096]; uint n;
                while (ReadFile(outR, buf, (uint)buf.Length, out n, IntPtr.Zero) && n > 0) outMs.Write(buf, 0, (int)n);
            });
            var tErr = new Thread(() => {
                byte[] buf = new byte[4096]; uint n;
                while (ReadFile(errR, buf, (uint)buf.Length, out n, IntPtr.Zero) && n > 0) errMs.Write(buf, 0, (int)n);
            });
            var tPty = new Thread(() => {
                byte[] buf = new byte[1024]; uint n;
                while (ReadFile(ptyOutR, buf, (uint)buf.Length, out n, IntPtr.Zero) && n > 0) {}
            });
            tOut.IsBackground = true; tErr.IsBackground = true; tPty.IsBackground = true;
            tOut.Start(); tErr.Start(); tPty.Start();

            uint wait = WaitForSingleObject(pi.hProcess, (uint)Math.Max(1000, timeoutMs));
            uint exitCode = 1;
            if (wait != WAIT_OBJECT_0) {
                TerminateProcess(pi.hProcess, 124);
                exitCode = 124;
            } else {
                GetExitCodeProcess(pi.hProcess, out exitCode);
            }
            CloseHandle(pi.hThread);
            CloseHandle(pi.hProcess);
            if (hPC != IntPtr.Zero) { ClosePseudoConsole(hPC); hPC = IntPtr.Zero; }
            tOut.Join(2000);
            tErr.Join(2000);
            return new RunResult {
                ExitCode = (int)exitCode,
                Stdout = Encoding.UTF8.GetString(outMs.ToArray()),
                Stderr = Encoding.UTF8.GetString(errMs.ToArray()),
            };
        } finally {
            if (attrList != IntPtr.Zero) { DeleteProcThreadAttributeList(attrList); Marshal.FreeHGlobal(attrList); }
            if (hPC != IntPtr.Zero) ClosePseudoConsole(hPC);
            foreach (var h in new[] { ptyInR, ptyInW, ptyOutR, ptyOutW, outR, outW, errR, errW }) {
                if (h != IntPtr.Zero) CloseHandle(h);
            }
        }
    }
}
'@
    try {
        Add-Type -TypeDefinition $src -OutputAssembly $dll -ErrorAction Stop
        Add-Type -Path $dll -ErrorAction Stop
    } catch {
        Add-Type -TypeDefinition $src -ErrorAction Stop
    }
}

$agy = (Get-Command agy -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
# Every ~15m agy's auto_updater spawns a detached --bg-updater process outside
# the hidden ConPTY, which flashes Windows Terminal on Windows 11. agy checks
# this env var strictly against the literal string "true".
$env:AGY_CLI_DISABLE_AUTO_UPDATE = 'true'
Initialize-ConPtyRunner
$cmd = '"{0}" --settings "{{\"modelProvider\":\"\"}}" usage --json' -f $agy
$res = [TernConPtyRunner]::Run($cmd, 30000)
if ($res.Stdout) { [Console]::Out.Write($res.Stdout) }
if ($res.Stderr -and $res.ExitCode -ne 0) { [Console]::Error.Write($res.Stderr) }
exit $res.ExitCode
