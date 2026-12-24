param(
    [ValidateSet('metrics')]
    [string]$Action = 'metrics'
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

function Initialize-SensorHelper {
    if ('AmdAdlTemp' -as [type]) { return $true }
    $dll = Join-Path $env:TEMP 'tern_quota_sensors_v1.dll'
    if (Test-Path -LiteralPath $dll) {
        try { Add-Type -Path $dll -ErrorAction Stop; return $true } catch {}
    }
    $src = @'
using System;
using System.Collections.Generic;
using System.IO.MemoryMappedFiles;
using System.Runtime.InteropServices;
using System.Text;

public static class AmdAdlTemp {
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    delegate IntPtr AdlMalloc(int size);

    [StructLayout(LayoutKind.Sequential)]
    struct SingleSensor { public int supported; public int value; }

    [StructLayout(LayoutKind.Sequential)]
    struct PmLogOut {
        public int size;
        [MarshalAs(UnmanagedType.ByValArray, SizeConst = 256)]
        public SingleSensor[] sensors;
    }

    [DllImport("atiadlxx.dll", CallingConvention = CallingConvention.Cdecl)]
    static extern int ADL2_Main_Control_Create(AdlMalloc cb, int enumConnectedOnly, out IntPtr ctx);

    [DllImport("atiadlxx.dll", CallingConvention = CallingConvention.Cdecl)]
    static extern int ADL2_Main_Control_Destroy(IntPtr ctx);

    [DllImport("atiadlxx.dll", CallingConvention = CallingConvention.Cdecl)]
    static extern int ADL2_Adapter_NumberOfAdapters_Get(IntPtr ctx, out int num);

    [DllImport("atiadlxx.dll", CallingConvention = CallingConvention.Cdecl)]
    static extern int ADL2_New_QueryPMLogData_Get(IntPtr ctx, int adapterIndex, ref PmLogOut data);

    public static int[] Read() {
        var allocs = new List<IntPtr>();
        AdlMalloc cb = (sz) => { var p = Marshal.AllocHGlobal(sz); allocs.Add(p); return p; };
        IntPtr ctx = IntPtr.Zero;
        try {
            if (ADL2_Main_Control_Create(cb, 1, out ctx) != 0) return null;
            int n = 0;
            if (ADL2_Adapter_NumberOfAdapters_Get(ctx, out n) != 0 || n <= 0) return null;
            for (int i = 0; i < Math.Min(n, 8); i++) {
                var data = new PmLogOut { sensors = new SingleSensor[256] };
                data.size = Marshal.SizeOf(typeof(PmLogOut));
                if (ADL2_New_QueryPMLogData_Get(ctx, i, ref data) == 0 && data.sensors != null) {
                    int edge = data.sensors[8].supported != 0 ? data.sensors[8].value : -1;
                    int mem  = data.sensors[9].supported != 0 ? data.sensors[9].value : -1;
                    int fan  = data.sensors[15].supported != 0 ? data.sensors[15].value : -1;
                    int hot  = data.sensors[27].supported != 0 ? data.sensors[27].value : -1;
                    if (edge > 0 || hot > 0 || mem > 0) return new[] { edge, hot, mem, fan };
                }
            }
            return null;
        } finally {
            if (ctx != IntPtr.Zero) try { ADL2_Main_Control_Destroy(ctx); } catch {}
            foreach (var p in allocs) try { Marshal.FreeHGlobal(p); } catch {}
            GC.KeepAlive(cb);
        }
    }
}

public static class HwInfoCpuTemp {
    public static double Read() {
        try {
            using (var mmf = MemoryMappedFile.OpenExisting("Global\\HWiNFO_SENS_SM2", MemoryMappedFileRights.Read))
            using (var acc = mmf.CreateViewAccessor(0, 0, MemoryMappedFileAccess.Read)) {
                uint readingOffset = acc.ReadUInt32(32);
                uint readingSize   = acc.ReadUInt32(36);
                uint readingCount  = acc.ReadUInt32(40);
                if (readingSize < 300 || readingCount == 0 || readingCount > 4096) return -1;
                byte[] labelBuf = new byte[128];
                double fallback = -1;
                for (uint i = 0; i < readingCount; i++) {
                    long off = (long)readingOffset + (long)i * readingSize;
                    uint type = acc.ReadUInt32(off);
                    if (type != 1) continue;
                    acc.ReadArray(off + 140, labelBuf, 0, 128);
                    int nul = Array.IndexOf(labelBuf, (byte)0);
                    string name = Encoding.ASCII.GetString(labelBuf, 0, nul >= 0 ? nul : 128);
                    double val = acc.ReadDouble(off + 284);
                    if (val <= 5 || val >= 130) continue;
                    if (name.IndexOf("Tctl/Tdie", StringComparison.OrdinalIgnoreCase) >= 0 ||
                        name.IndexOf("CPU Package", StringComparison.OrdinalIgnoreCase) >= 0) return Math.Round(val, 1);
                    if (fallback < 0 && name.IndexOf("CPU", StringComparison.OrdinalIgnoreCase) >= 0) fallback = Math.Round(val, 1);
                }
                return fallback;
            }
        } catch { return -1; }
    }
}
'@
    try {
        Add-Type -TypeDefinition $src -OutputAssembly $dll -ErrorAction Stop
        Add-Type -Path $dll -ErrorAction Stop
        return $true
    } catch {
        try { Add-Type -TypeDefinition $src -ErrorAction Stop; return $true } catch { return $false }
    }
}

function Get-AmdGpuTemps {
    $out = @{ edge = $null; hotspot = $null; mem = $null; fan_pct = $null }
    if (!(Test-Path "$env:WINDIR\System32\atiadlxx.dll")) { return $out }
    try {
        if (Initialize-SensorHelper) {
            $vals = [AmdAdlTemp]::Read()
            if ($vals) {
                if ($vals[0] -gt 0) { $out.edge = [int]$vals[0] }
                if ($vals[1] -gt 0) { $out.hotspot = [int]$vals[1] }
                if ($vals[2] -gt 0) { $out.mem = [int]$vals[2] }
                if ($vals[3] -ge 0) { $out.fan_pct = [int]$vals[3] }
            }
        }
    } catch {}
    return $out
}

function Get-CpuTemp {
    # 1. HWiNFO64 shared memory (zero-admin if Sensors-only + Shared Memory is running)
    try {
        if (Initialize-SensorHelper) {
            $t = [HwInfoCpuTemp]::Read()
            if ($t -gt 0) { return [math]::Round($t, 0) }
        }
    } catch {}
    # 2. LibreHardwareMonitor / OpenHardwareMonitor WMI (if FanControl/LHM exposes WMI)
    foreach ($ns in @('root\LibreHardwareMonitor', 'root\OpenHardwareMonitor')) {
        try {
            $s = Get-CimInstance -Namespace $ns -ClassName Sensor -ErrorAction Stop |
                Where-Object { $_.SensorType -eq 'Temperature' -and $_.Name -match 'Tctl|Package|CPU' -and $_.Value -gt 5 -and $_.Value -lt 130 } |
                Select-Object -First 1
            if ($s) { return [math]::Round([double]$s.Value, 0) }
        } catch {}
    }
    # 3. Windows ACPI Thermal Zone fallback
    try {
        $tz = (Get-Counter '\Thermal Zone Information(*)\Temperature' -ErrorAction Stop).CounterSamples |
            Where-Object { $_.CookedValue -gt 278 -and $_.CookedValue -lt 400 } |
            Select-Object -First 1
        if ($tz) { return [math]::Round($tz.CookedValue - 273.15, 0) }
    } catch {}
    return $null
}

function Get-Metrics {
    $m = [ordered]@{
        cpu_pct = $null; cpu_temp_c = $null; ram_used_gb = $null; ram_total_gb = $null
        gpu_pct = $null; gpu_name = $null; gpu_temp_c = $null; gpu_hotspot_c = $null
        gpu_mem_temp_c = $null; gpu_fan_pct = $null
        vram_used_gb = $null; vram_total_gb = $null; shared_gb = $null
    }
    $paths = @(
        '\Processor(_Total)\% Processor Time'
        '\Memory\Available MBytes'
        '\GPU Adapter Memory(*)\Dedicated Usage'
        '\GPU Adapter Memory(*)\Shared Usage'
        '\GPU Engine(*)\Utilization Percentage'
    )
    $samples = @()
    try { $samples = (Get-Counter -Counter $paths -ErrorAction SilentlyContinue).CounterSamples } catch {}
    # Retry individually only if PDH rejected the whole set.
    if (!$samples) {
        $samples = foreach ($path in $paths) {
            try { (Get-Counter -Counter $path).CounterSamples } catch {}
        }
    }
    $shared = @{}
    $engines = @{}
    $dedicated = -1
    $adapter = $null
    $available = $null
    foreach ($sample in $samples) {
        try {
            if ($sample.Status -gt 1 -or $null -eq $sample.CookedValue) { continue }
            $v = [double]$sample.CookedValue
            if ([double]::IsNaN($v) -or [double]::IsInfinity($v)) { continue }
            $id = $sample.InstanceName
            switch -Wildcard ($sample.Path) {
                '*\% Processor Time' { $m.cpu_pct = [math]::Round([math]::Min(100.0, [math]::Max(0.0, $v)), 1) }
                '*\Available MBytes' { $available = $v / 1024 }
                '*\Dedicated Usage' {
                    if ($v -gt $dedicated) { $dedicated = $v; $adapter = $id }
                }
                '*\Shared Usage' { $shared[$id] = $v }
                '*\Utilization Percentage' {
                    if ($id -match '(luid_.+?_phys_\d+)_eng_\d+_(engtype_.+)$') {
                        $key = $Matches[1]
                        if (!$engines[$key]) { $engines[$key] = @{} }
                        $engines[$key][$Matches[2]] += $v
                    }
                }
            }
        } catch {}
    }
    $total = 0.0
    try {
        Add-Type -AssemblyName Microsoft.VisualBasic
        $total = [Microsoft.VisualBasic.Devices.ComputerInfo]::new().TotalPhysicalMemory / 1GB
    } catch {
        try {
            $total = (Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB
        } catch {}
    }
    if ($total -gt 0) {
        $m.ram_total_gb = [math]::Round($total, 1)
        if ($null -ne $available) {
            $m.ram_used_gb = [math]::Round([math]::Max(0.0, $total - $available), 1)
        }
    }
    if ($dedicated -ge 0) {
        $m.vram_used_gb = [math]::Round($dedicated / 1GB, 2)
        if ($adapter -and $shared.ContainsKey($adapter)) {
            $m.shared_gb = [math]::Round($shared[$adapter] / 1GB, 2)
        }
    }
    try {
        $peak = $null
        foreach ($key in $engines.Keys) {
            if ($adapter -and $key -ne $adapter) { continue }
            foreach ($sum in $engines[$key].Values) {
                if ($null -eq $peak -or $sum -gt $peak) { $peak = $sum }
            }
        }
        if ($null -ne $peak) { $m.gpu_pct = [math]::Round([math]::Min(100.0, [math]::Max(0.0, $peak)), 1) }
    } catch {}
    try {
        $class = 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*'
        $largest = 0
        foreach ($gpu in Get-ItemProperty -Path $class -ErrorAction SilentlyContinue) {
            try {
                $v = $gpu.'HardwareInformation.qwMemorySize'
                if ($v -is [byte[]]) { $v = [BitConverter]::ToUInt64($v, 0) }
                if ($v -gt $largest) {
                    $largest = $v
                    $m.vram_total_gb = [math]::Round($v / 1GB, 1)
                    $m.gpu_name = $gpu.DriverDesc
                }
            } catch {}
        }
    } catch {}
    $gt = Get-AmdGpuTemps
    $m.gpu_temp_c = $gt.edge
    $m.gpu_hotspot_c = $gt.hotspot
    $m.gpu_mem_temp_c = $gt.mem
    $m.gpu_fan_pct = $gt.fan_pct
    $m.cpu_temp_c = Get-CpuTemp
    return $m
}

try {
    $result = switch ($Action) {
        'metrics' { Get-Metrics }
    }
} catch {
    $result = @{ok=$false; error=$_.Exception.Message}
}
$result | ConvertTo-Json -Compress
