"""Windows process-tree ownership for Studio subprocesses (no pywin32)."""
import ctypes as ct
import subprocess
import time

# Fixed-width Win32 fields, pointer-sized SIZE_T and ULONG_PTR.
DWORD, HANDLE, SIZE_T = ct.c_uint32, ct.c_void_p, ct.c_size_t
KILL_ON_JOB_CLOSE = 0x2000
EXTENDED_LIMIT_INFORMATION = 9
BASIC_ACCOUNTING_INFORMATION = 1


class BasicLimits(ct.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ct.c_int64), ("PerJobUserTimeLimit", ct.c_int64),
        ("LimitFlags", DWORD), ("MinimumWorkingSetSize", SIZE_T), ("MaximumWorkingSetSize", SIZE_T),
        ("ActiveProcessLimit", DWORD), ("Affinity", SIZE_T), ("PriorityClass", DWORD),
        ("SchedulingClass", DWORD),
    ]


class ExtendedLimits(ct.Structure):
    _fields_ = [
        ("BasicLimitInformation", BasicLimits), ("IoInfo", ct.c_uint64 * 6),
        ("ProcessMemoryLimit", SIZE_T), ("JobMemoryLimit", SIZE_T),
        ("PeakProcessMemoryUsed", SIZE_T), ("PeakJobMemoryUsed", SIZE_T),
    ]


class Accounting(ct.Structure):
    _fields_ = [
        ("Times", ct.c_int64 * 4), ("TotalPageFaultCount", DWORD), ("TotalProcesses", DWORD),
        ("ActiveProcesses", DWORD), ("TotalTerminatedProcesses", DWORD),
    ]


def _kernel():
    api = ct.WinDLL("kernel32", use_last_error=True)
    api.CreateJobObjectW.argtypes = [ct.c_void_p, ct.c_wchar_p]
    api.CreateJobObjectW.restype = HANDLE
    api.SetInformationJobObject.argtypes = [HANDLE, ct.c_int, ct.c_void_p, DWORD]
    api.AssignProcessToJobObject.argtypes = [HANDLE, HANDLE]
    api.TerminateJobObject.argtypes = [HANDLE, DWORD]
    api.QueryInformationJobObject.argtypes = [HANDLE, ct.c_int, ct.c_void_p, DWORD, ct.c_void_p]
    api.CloseHandle.argtypes = [HANDLE]
    return api


def attach(proc):
    """Assign immediately after Popen. A restricted parent job can deny nesting."""
    try:
        api = _kernel()
        handle = api.CreateJobObjectW(None, None)
        if not handle:
            return
        try:
            limits = ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = KILL_ON_JOB_CLOSE
            if (api.SetInformationJobObject(handle, EXTENDED_LIMIT_INFORMATION, ct.byref(limits), ct.sizeof(limits))
                    and api.AssignProcessToJobObject(handle, int(proc._handle))):
                proc._studio_job = (api, handle)
                handle = None
        finally:
            if handle:
                api.CloseHandle(handle)
    except (AttributeError, OSError):
        # Cancellation uses taskkill when the OS cannot assign the process.
        pass


def close(proc, *, cancel=False):
    # The cancelling thread and the worker may both finish at the same time.
    job = vars(proc).pop("_studio_job", None)
    if job:
        api, handle = job
        try:
            # Wait for encoders to release staged files before closing our last handle.
            if api.TerminateJobObject(handle, 1):
                stats = Accounting()
                deadline = time.monotonic() + 4
                while api.QueryInformationJobObject(handle, BASIC_ACCOUNTING_INFORMATION,
                                                    ct.byref(stats), ct.sizeof(stats), None):
                    if not stats.ActiveProcesses or time.monotonic() >= deadline:
                        break
                    time.sleep(.02)
        finally:
            api.CloseHandle(handle)
    elif cancel:
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], timeout=5,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            pass
    if cancel and proc.poll() is None:
        proc.kill()
