"""
מודול להטמעת SumatraPDF בתוך חלון pywebview
גישה: פתח SumatraPDF, מצא את החלון שלו, שנה parent ל-WebView2
"""
import ctypes
import ctypes.wintypes
import subprocess
import threading
import time
import os

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_SYSMENU = 0x00080000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
WS_OVERLAPPEDWINDOW = WS_CAPTION | WS_THICKFRAME | WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
HWND_TOP = 0

_sumatra_process = None
_sumatra_hwnd = None

def get_webview2_hwnd(parent_hwnd):
    """מוצא את ה-HWND של WebView2"""
    found = [0]
    EnumChildProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
    def cb(h, l):
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(h, buf, 256)
        if 'Chrome_WidgetWin_1' in buf.value:
            found[0] = h
            return False
        return True
    user32.EnumChildWindows(parent_hwnd, EnumChildProc(cb), 0)
    return found[0]

def find_window_by_pid(pid, timeout=5.0):
    """מוצא חלון ראשי לפי PID"""
    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = [None]
        def cb(hwnd, lparam):
            pid_found = ctypes.wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_found))
            if pid_found.value == pid and user32.IsWindowVisible(hwnd):
                buf = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, buf, 256)
                # SumatraPDF main window class
                if 'SUMATRA_PDF_FRAME' in buf.value or 'SumatraPDF' in buf.value:
                    found[0] = hwnd
                    return False
            return True
        user32.EnumWindows(EnumWindowsProc(cb), 0)
        if found[0]:
            return found[0]
        time.sleep(0.1)
    return None

def embed_window(sumatra_hwnd, target_hwnd, w, h):
    """מטמיע חלון SumatraPDF בתוך target_hwnd"""
    # הסר סגנון חלון רגיל
    style = user32.GetWindowLongW(sumatra_hwnd, GWL_STYLE)
    style = (style & ~WS_OVERLAPPEDWINDOW) | WS_CHILD | WS_VISIBLE
    user32.SetWindowLongW(sumatra_hwnd, GWL_STYLE, style)
    
    # שנה parent
    user32.SetParent(sumatra_hwnd, target_hwnd)
    
    # שנה גודל ומיקום
    user32.SetWindowPos(
        sumatra_hwnd, HWND_TOP,
        0, 0, w, h,
        SWP_NOZORDER | SWP_FRAMECHANGED
    )
    user32.ShowWindow(sumatra_hwnd, 1)
    user32.UpdateWindow(sumatra_hwnd)

def open_in_sumatra(path, page, parent_hwnd, x, y, w, h, sumatra_exe):
    """פותח קובץ ב-SumatraPDF ומטמיע אותו"""
    global _sumatra_process, _sumatra_hwnd

    # סגור תהליך קודם
    if _sumatra_process and _sumatra_process.poll() is None:
        _sumatra_process.terminate()
        time.sleep(0.5)
        _sumatra_process = None

    # מצא WebView2 HWND
    webview_hwnd = get_webview2_hwnd(parent_hwnd)
    target_hwnd = webview_hwnd if webview_hwnd else parent_hwnd

    # קבל גודל ה-target
    rect = ctypes.wintypes.RECT()
    user32.GetClientRect(target_hwnd, ctypes.byref(rect))
    tw = rect.right - rect.left
    th = rect.bottom - rect.top
    if tw <= 0: tw = w
    if th <= 0: th = h

    # הפעל SumatraPDF
    cmd = [sumatra_exe]
    if page > 1:
        cmd += ['-page', str(page)]
    cmd.append(path)
    _sumatra_process = subprocess.Popen(cmd)

    # המתן לחלון ואז הטמע
    def wait_and_embed():
        global _sumatra_hwnd
        hwnd = find_window_by_pid(_sumatra_process.pid, timeout=8.0)
        if hwnd:
            _sumatra_hwnd = hwnd
            time.sleep(0.3)  # המתן שהחלון יסיים לצייר
            embed_window(hwnd, target_hwnd, tw, th)
        else:
            print(f"[sumatra] Could not find window for PID {_sumatra_process.pid}")

    threading.Thread(target=wait_and_embed, daemon=True).start()
    return {'status': 'ok', 'pid': _sumatra_process.pid}

def resize_sumatra(w, h):
    """שנה גודל חלון SumatraPDF"""
    global _sumatra_hwnd
    if _sumatra_hwnd and user32.IsWindow(_sumatra_hwnd):
        user32.SetWindowPos(_sumatra_hwnd, HWND_TOP, 0, 0, w, h, SWP_NOZORDER | SWP_FRAMECHANGED)

def close_sumatra():
    global _sumatra_process, _sumatra_hwnd
    if _sumatra_process and _sumatra_process.poll() is None:
        _sumatra_process.terminate()
    _sumatra_process = None
    _sumatra_hwnd = None
