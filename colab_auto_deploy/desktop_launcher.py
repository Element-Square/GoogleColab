"""
Windows 交互桌面进程启动与管理工具
用于在 Windows 环境下将 Chrome 等可视化 GUI 进程显式调度至用户的交互桌面 (WinSta0\\Default)，
杜绝在隔离环境/后台服务中窗口被隐匿在非交互式虚拟桌面的问题。
"""

import sys
import time
import ctypes
from ctypes import wintypes
import subprocess
from typing import List, Union, Optional

kernel32 = ctypes.windll.kernel32
user32 = ctypes.windll.user32

class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ('cb', wintypes.DWORD),
        ('lpReserved', wintypes.LPWSTR),
        ('lpDesktop', wintypes.LPWSTR),
        ('lpTitle', wintypes.LPWSTR),
        ('dwX', wintypes.DWORD),
        ('dwY', wintypes.DWORD),
        ('dwXSize', wintypes.DWORD),
        ('dwYSize', wintypes.DWORD),
        ('dwXCountChars', wintypes.DWORD),
        ('dwYCountChars', wintypes.DWORD),
        ('dwFillAttribute', wintypes.DWORD),
        ('dwFlags', wintypes.DWORD),
        ('wShowWindow', wintypes.WORD),
        ('cbReserved2', wintypes.WORD),
        ('lpReserved2', ctypes.c_void_p),
        ('hStdInput', wintypes.HANDLE),
        ('hStdOutput', wintypes.HANDLE),
        ('hStdError', wintypes.HANDLE),
    ]

class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ('hProcess', wintypes.HANDLE),
        ('hThread', wintypes.HANDLE),
        ('dwProcessId', wintypes.DWORD),
        ('dwThreadId', wintypes.DWORD),
    ]

STILL_ACTIVE = 259
SW_SHOWNORMAL = 1
SW_SHOWMAXIMIZED = 3
SW_RESTORE = 9

class DesktopProcess:
    """兼容 subprocess.Popen 基础接口的 Windows 交互桌面进程封装"""

    def __init__(self, pi: PROCESS_INFORMATION, cmd: str):
        self.hProcess = pi.hProcess
        self.hThread = pi.hThread
        self.pid = pi.dwProcessId
        self.dwThreadId = pi.dwThreadId
        self.cmd = cmd
        self.returncode: Optional[int] = None

    def poll(self) -> Optional[int]:
        if self.returncode is not None:
            return self.returncode
        code = wintypes.DWORD()
        if kernel32.GetExitCodeProcess(self.hProcess, ctypes.byref(code)):
            if code.value == STILL_ACTIVE:
                return None
            self.returncode = code.value
            return self.returncode
        return None

    def wait(self, timeout: Optional[float] = None) -> Optional[int]:
        if self.returncode is not None:
            return self.returncode
        start = time.time()
        while self.poll() is None:
            if timeout is not None and (time.time() - start) >= timeout:
                break
            res = kernel32.WaitForSingleObject(self.hProcess, 500)
            if res == 0:  # WAIT_OBJECT_0
                break
        return self.poll()

    def terminate(self):
        if self.poll() is None:
            kernel32.TerminateProcess(self.hProcess, 1)
            self.returncode = 1
        self.close_handles()

    def kill(self):
        self.terminate()

    def close_handles(self):
        if self.hProcess:
            try:
                kernel32.CloseHandle(self.hProcess)
            except Exception:
                pass
            self.hProcess = None
        if self.hThread:
            try:
                kernel32.CloseHandle(self.hThread)
            except Exception:
                pass
            self.hThread = None

    def focus(self):
        """将该进程的窗口置顶并激活到用户交互界面"""
        focus_process_windows(self.pid)

    def __del__(self):
        self.close_handles()


def focus_process_windows(pid: int):
    """查找 WinSta0\\Default 桌面上属于该 pid 的可见窗口并尝试置顶"""
    try:
        h_desk = user32.OpenDesktopW("Default", 0, False, 0x01FF)
        if not h_desk:
            return
        hwnds = []
        def _enum_cb(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                wpid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
                if wpid.value == pid:
                    hwnds.append(hwnd)
            return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumDesktopWindows(h_desk, WNDENUMPROC(_enum_cb), 0)
        user32.CloseDesktop(h_desk)

        for hwnd in hwnds:
            user32.ShowWindow(hwnd, SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
            user32.BringWindowToTop(hwnd)
    except Exception:
        pass


def launch_on_default_desktop(cmd: Union[List[str], str]) -> DesktopProcess:
    """在用户交互桌面 WinSta0\\Default 上启动进程，确保窗口对用户物理显示器 100% 可见"""
    if isinstance(cmd, list):
        cmd_str = subprocess.list2cmdline(cmd)
    else:
        cmd_str = str(cmd)

    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(STARTUPINFOW)
    si.lpDesktop = "WinSta0\\Default"
    si.dwFlags = 0x00000001  # STARTF_USESHOWWINDOW
    si.wShowWindow = SW_SHOWNORMAL

    pi = PROCESS_INFORMATION()

    # 0x00000010 = CREATE_NEW_CONSOLE
    creation_flags = 0x00000010

    success = kernel32.CreateProcessW(
        None,
        cmd_str,
        None,
        None,
        False,
        creation_flags,
        None,
        None,
        ctypes.byref(si),
        ctypes.byref(pi)
    )

    if not success:
        err = kernel32.GetLastError()
        # 回退至普通 CreateProcessW (不指定 creation_flags)
        success = kernel32.CreateProcessW(
            None,
            cmd_str,
            None,
            None,
            False,
            0,
            None,
            None,
            ctypes.byref(si),
            ctypes.byref(pi)
        )
        if not success:
            raise RuntimeError(f"CreateProcessW failed on WinSta0\\Default with error code: {err}")

    proc = DesktopProcess(pi, cmd_str)
    # 稍作等待并尝试聚焦窗口
    time.sleep(0.5)
    proc.focus()
    return proc
