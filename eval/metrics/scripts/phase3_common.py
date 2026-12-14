"""Shared helpers for Phase 3 load tests: uvicorn server, auth token refresh, Windows CPU/RAM sampler, stats."""

import asyncio
import ctypes
import math
import os
import statistics
import subprocess
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any, Optional

import httpx

PROJECT_ROOT = Path(__file__).resolve().parents[3]
PYTHON_EXE = PROJECT_ROOT / "backend" / "venv" / "Scripts" / "python.exe"
PHASE3_DIR = PROJECT_ROOT / "eval" / "metrics" / "runs" / "phase3"

TEST_USER_EMAIL = "loadtest_phase3@example.com"
TEST_USER_NAME = "Phase3 LoadTest"
_TEST_PASS = "Phase3!LoadTest#2026"
BASE_URL = "http://127.0.0.1:8011"
WS_BASE_URL = "ws://127.0.0.1:8011"


def quantile_linear(vals: list[float], q: float) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    if len(s) == 1:
        return float(s[0])
    pos = q * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    frac = pos - lo
    return float(s[lo] * (1.0 - frac) + s[hi] * frac)


def median_and_range(values: list[float]) -> dict[str, Optional[float]]:
    if not values:
        return {"median": None, "min": None, "max": None}
    return {
        "median": round(statistics.median(values), 3),
        "min": round(min(values), 3),
        "max": round(max(values), 3),
    }


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def get_process_tree_pids(root_pid: int) -> list[int]:
    """Return root_pid plus all descendant PIDs (handles Windows venv shim -> child python.exe)."""
    snap = ctypes.windll.kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snap == -1:
        return [root_pid]
    children: dict[int, list[int]] = {}
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if ctypes.windll.kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                children.setdefault(pe.th32ParentProcessID, []).append(pe.th32ProcessID)
                if not ctypes.windll.kernel32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        ctypes.windll.kernel32.CloseHandle(snap)

    pids = [root_pid]
    queue = [root_pid]
    while queue:
        cur = queue.pop(0)
        for ch in children.get(cur, []):
            if ch not in pids:
                pids.append(ch)
                queue.append(ch)
    return pids


def _ft_to_sec(ft: FILETIME) -> float:
    val = (ft.dwHighDateTime << 32) | ft.dwLowDateTime
    return val / 1e7


class WindowsProcessSampler:
    """Samples CPU % and Working Set memory (MB) across a Windows process tree every interval_s."""

    def __init__(self, root_pid: int, interval_s: float = 1.0):
        self.root_pid = root_pid
        self.interval_s = interval_s
        self.logical_cpus = os.cpu_count() or 1
        self.samples: list[dict[str, float]] = []
        self.pids: list[int] = [root_pid]
        self._running = False
        self._task: Optional[asyncio.Task] = None

    def _read_tree(self, pids: list[int]) -> tuple[float, float]:
        total_cpu = 0.0
        total_mem_mb = 0.0
        for pid in pids:
            handle = ctypes.windll.kernel32.OpenProcess(0x1000 | 0x0400, False, pid)
            if not handle:
                continue
            try:
                ct, et, kt, ut = FILETIME(), FILETIME(), FILETIME(), FILETIME()
                pmc = PROCESS_MEMORY_COUNTERS()
                pmc.cb = ctypes.sizeof(pmc)
                if ctypes.windll.kernel32.GetProcessTimes(handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
                    total_cpu += _ft_to_sec(kt) + _ft_to_sec(ut)
                if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
                    total_mem_mb += pmc.WorkingSetSize / (1024.0 * 1024.0)
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        return total_cpu, total_mem_mb

    async def _loop(self) -> None:
        self.pids = get_process_tree_pids(self.root_pid)
        prev_cpu, _ = self._read_tree(self.pids)
        prev_wall = time.perf_counter()
        while self._running:
            await asyncio.sleep(self.interval_s)
            if not self._running:
                break
            cur_cpu, mem_mb = self._read_tree(self.pids)
            cur_wall = time.perf_counter()
            dt = max(1e-6, cur_wall - prev_wall)
            dcpu = max(0.0, cur_cpu - prev_cpu)
            cpu_pct_single_core = (dcpu / dt) * 100.0
            cpu_pct_machine = cpu_pct_single_core / self.logical_cpus
            self.samples.append(
                {
                    "cpu_pct_single_core": round(cpu_pct_single_core, 2),
                    "cpu_pct_machine": round(cpu_pct_machine, 2),
                    "mem_mb": round(mem_mb, 2),
                }
            )
            prev_cpu = cur_cpu
            prev_wall = cur_wall

    def start(self) -> None:
        self.samples.clear()
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> dict[str, Any]:
        self._running = False
        if self._task is not None:
            try:
                await self._task
            except Exception:
                pass
            self._task = None
        if not self.samples:
            return {"samples": 0, "pids": self.pids}
        cpu1 = [s["cpu_pct_single_core"] for s in self.samples]
        cpum = [s["cpu_pct_machine"] for s in self.samples]
        mem = [s["mem_mb"] for s in self.samples]
        return {
            "samples": len(self.samples),
            "pids": self.pids,
            "logical_cpus": self.logical_cpus,
            "cpu_single_core_avg_pct": round(statistics.mean(cpu1), 2),
            "cpu_single_core_peak_pct": round(max(cpu1), 2),
            "cpu_machine_avg_pct": round(statistics.mean(cpum), 2),
            "cpu_machine_peak_pct": round(max(cpum), 2),
            "mem_avg_mb": round(statistics.mean(mem), 2),
            "mem_peak_mb": round(max(mem), 2),
        }


def start_uvicorn_server(log_path: Path) -> subprocess.Popen:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PROJECT_ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["GEMINI_API_KEY"] = "your-gemini-key"  # disables Gemini cleanly -> HAS_GEMINI=False
    log_f = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [
            str(PYTHON_EXE),
            "-m",
            "uvicorn",
            "backend.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8011",
            "--workers",
            "1",
            "--log-level",
            "info",
            "--no-access-log",
        ],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=log_f,
        stderr=subprocess.STDOUT,
    )
    proc._log_file = log_f  # type: ignore[attr-defined]
    return proc


def stop_uvicorn_server(proc: subprocess.Popen) -> None:
    pids = get_process_tree_pids(proc.pid)
    subprocess.run(
        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for pid in reversed(pids):
        h = ctypes.windll.kernel32.OpenProcess(0x0001, False, pid)
        if h:
            ctypes.windll.kernel32.TerminateProcess(h, 1)
            ctypes.windll.kernel32.CloseHandle(h)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    log_f = getattr(proc, "_log_file", None)
    if log_f is not None:
        log_f.close()


async def wait_for_server_ready(timeout_s: float = 90.0) -> None:
    deadline = time.monotonic() + timeout_s
    async with httpx.AsyncClient(timeout=5.0, trust_env=False) as c:
        while time.monotonic() < deadline:
            try:
                r = await c.get(f"{BASE_URL}/health")
                if r.status_code == 200:
                    return
            except Exception:
                pass
            await asyncio.sleep(0.5)
    raise RuntimeError("uvicorn server did not become ready within timeout")


class TokenManager:
    """Registers/logs in loadtest user and refreshes JWT before 15-minute expiry."""

    def __init__(self, email: str = TEST_USER_EMAIL, name: str = TEST_USER_NAME):
        self.email = email
        self.name = name
        self.access_token: str = ""
        self.last_login_mono: float = 0.0

    async def ensure_token(self, force: bool = False) -> str:
        if not force and self.access_token and (time.monotonic() - self.last_login_mono) < 600.0:
            return self.access_token
        async with httpx.AsyncClient(timeout=60.0, trust_env=False) as c:
            if not self.access_token:
                reg = await c.post(
                    f"{BASE_URL}/auth/register",
                    json={"email": self.email, "name": self.name, "password": _TEST_PASS},
                )
                if reg.status_code in (200, 201):
                    self.access_token = reg.json()["access_token"]
                    self.last_login_mono = time.monotonic()
                    return self.access_token
            login = await c.post(
                f"{BASE_URL}/auth/login",
                json={"email": self.email, "password": _TEST_PASS},
            )
            login.raise_for_status()
            self.access_token = login.json()["access_token"]
            self.last_login_mono = time.monotonic()
            return self.access_token
