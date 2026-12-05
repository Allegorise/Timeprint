"""Tray icon (Windows notification area) for Timeprint. Standard library only.

The icon shows that the tracker is running; a click offers Open report / Open folder / Quit.
It runs in its own thread with its own message loop and does not affect measuring.
"""
import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys
import threading

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HANDLE), ("hIcon", wt.HANDLE),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HANDLE), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR)]


class GUID(ctypes.Structure):
    _fields_ = [("a", wt.DWORD), ("b", wt.WORD), ("c", wt.WORD), ("d", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HANDLE), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", GUID), ("hBalloonIcon", wt.HANDLE)]


class ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD),
                ("hbmMask", wt.HANDLE), ("hbmColor", wt.HANDLE)]


def _sig(fn, restype, *argtypes):
    fn.restype, fn.argtypes = restype, list(argtypes)


_sig(user32.DefWindowProcW, LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(user32.RegisterClassW, wt.ATOM, ctypes.POINTER(WNDCLASSW))
_sig(user32.CreateWindowExW, wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
     ctypes.c_int, ctypes.c_int, wt.HWND, wt.HANDLE, wt.HANDLE, ctypes.c_void_p)
_sig(user32.GetMessageW, ctypes.c_int, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
_sig(user32.TranslateMessage, wt.BOOL, ctypes.POINTER(wt.MSG))
_sig(user32.DispatchMessageW, LRESULT, ctypes.POINTER(wt.MSG))
_sig(user32.PostMessageW, wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(user32.PostQuitMessage, None, ctypes.c_int)
_sig(user32.RegisterWindowMessageW, wt.UINT, wt.LPCWSTR)
_sig(user32.SetTimer, ctypes.c_size_t, wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p)
_sig(user32.CreatePopupMenu, wt.HANDLE)
_sig(user32.AppendMenuW, wt.BOOL, wt.HANDLE, wt.UINT, ctypes.c_size_t, wt.LPCWSTR)
_sig(user32.TrackPopupMenu, wt.BOOL, wt.HANDLE, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, ctypes.c_void_p)
_sig(user32.DestroyMenu, wt.BOOL, wt.HANDLE)
_sig(user32.GetCursorPos, wt.BOOL, ctypes.POINTER(wt.POINT))
_sig(user32.SetForegroundWindow, wt.BOOL, wt.HWND)
_sig(user32.GetDC, wt.HANDLE, wt.HWND)
_sig(user32.ReleaseDC, ctypes.c_int, wt.HWND, wt.HANDLE)
_sig(user32.CreateIconIndirect, wt.HANDLE, ctypes.POINTER(ICONINFO))
_sig(user32.DestroyWindow, wt.BOOL, wt.HWND)
_sig(kernel32.GetModuleHandleW, wt.HANDLE, wt.LPCWSTR)
_sig(shell32.Shell_NotifyIconW, wt.BOOL, wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
_sig(gdi32.CreateCompatibleDC, wt.HANDLE, wt.HANDLE)
_sig(gdi32.CreateCompatibleBitmap, wt.HANDLE, wt.HANDLE, ctypes.c_int, ctypes.c_int)
_sig(gdi32.CreateBitmap, wt.HANDLE, ctypes.c_int, ctypes.c_int, wt.UINT, wt.UINT, ctypes.c_void_p)
_sig(gdi32.SelectObject, wt.HANDLE, wt.HANDLE, wt.HANDLE)
_sig(gdi32.CreateSolidBrush, wt.HANDLE, wt.DWORD)
_sig(gdi32.GetStockObject, wt.HANDLE, ctypes.c_int)
_sig(gdi32.PatBlt, wt.BOOL, wt.HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.DWORD)
_sig(gdi32.Ellipse, wt.BOOL, wt.HANDLE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int)
_sig(gdi32.DeleteObject, wt.BOOL, wt.HANDLE)
_sig(gdi32.DeleteDC, wt.BOOL, wt.HANDLE)

WM_DESTROY, WM_TIMER, WM_CLOSE, WM_APP = 0x0002, 0x0113, 0x0010, 0x8000
WM_TRAY = WM_APP + 1
WM_LBUTTONUP, WM_RBUTTONUP = 0x0202, 0x0205
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4
MF_STRING, MF_GRAYED, MF_SEPARATOR = 0x0, 0x1, 0x800
ID_REPORT, ID_FOLDER, ID_QUIT = 1, 2, 3


def make_icon(rgb=(0x2A, 0x78, 0xD6), size=32):
    """A simple round icon drawn at runtime (filled circle with a light centre)."""
    screen = user32.GetDC(None)
    dc = gdi32.CreateCompatibleDC(screen)
    color = gdi32.CreateCompatibleBitmap(screen, size, size)
    mask = gdi32.CreateBitmap(size, size, 1, 1, None)
    null_pen = gdi32.GetStockObject(8)
    old_bmp = gdi32.SelectObject(dc, color)
    old_pen = gdi32.SelectObject(dc, null_pen)
    gdi32.PatBlt(dc, 0, 0, size, size, 0x00000042)                    # BLACKNESS (transparent under the mask)
    brush = gdi32.CreateSolidBrush(rgb[0] | (rgb[1] << 8) | (rgb[2] << 16))
    old_brush = gdi32.SelectObject(dc, brush)
    gdi32.Ellipse(dc, 2, 2, size - 1, size - 1)
    white = gdi32.CreateSolidBrush(0x00FFFFFF)
    gdi32.SelectObject(dc, white)
    gdi32.Ellipse(dc, size // 2 - 5, size // 2 - 5, size // 2 + 6, size // 2 + 6)
    gdi32.SelectObject(dc, mask)
    gdi32.PatBlt(dc, 0, 0, size, size, 0x00FF0062)                    # WHITENESS = transparent
    gdi32.SelectObject(dc, gdi32.GetStockObject(4))                   # BLACK_BRUSH = opaque
    gdi32.Ellipse(dc, 2, 2, size - 1, size - 1)
    gdi32.SelectObject(dc, old_brush)
    gdi32.SelectObject(dc, old_pen)
    gdi32.SelectObject(dc, old_bmp)
    info = ICONINFO(True, 0, 0, mask, color)
    icon = user32.CreateIconIndirect(ctypes.byref(info))
    for h in (brush, white, color, mask):
        gdi32.DeleteObject(h)
    gdi32.DeleteDC(dc)
    user32.ReleaseDC(None, screen)
    return icon


class TrayIcon:
    def __init__(self, base_dir, log=lambda m: None):
        self.base, self.log = base_dir, log
        self.quit_event = threading.Event()     # set when 'Quit' is chosen
        self.status = "starting…"
        self.report_url = None                  # set when the local web UI is running
        self.hwnd = None
        self._shown_tip = None
        self._thread = threading.Thread(target=self._run, name="tray", daemon=True)

    def start(self):
        self._thread.start()

    def set_status(self, text):
        self.status = text                      # applied to the icon from the icon thread (timer)

    def stop(self):
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

    # --- icon thread ---
    def _nid(self, flags=0):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(nid)
        nid.hWnd, nid.uID, nid.uFlags = self.hwnd, 1, flags
        return nid

    def _add(self):
        nid = self._nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
        nid.uCallbackMessage, nid.hIcon = WM_TRAY, self.icon
        nid.szTip = self._tip()
        self._shown_tip = nid.szTip
        ok = shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        self.log(f"tray icon: {'shown' if ok else 'FAILED to add'}")

    def _tip(self):
        return ("Timeprint – " + self.status)[:127]

    def _refresh_tip(self):
        tip = self._tip()
        if tip != self._shown_tip:
            nid = self._nid(NIF_TIP)
            nid.szTip = tip
            if shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)):
                self._shown_tip = tip

    def _menu(self):
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, MF_STRING | MF_GRAYED, 0, self._tip())
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, ID_REPORT, "Open report")
        user32.AppendMenuW(menu, MF_STRING, ID_FOLDER, "Open tracker folder")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, ID_QUIT, "Quit tracker")
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)   # otherwise the menu does not close when clicking elsewhere
        cmd = user32.TrackPopupMenu(menu, 0x0100 | 0x0080 | 0x0002, pt.x, pt.y, 0, self.hwnd, None)
        user32.DestroyMenu(menu)
        if cmd == ID_REPORT and self.report_url:
            os.startfile(self.report_url)       # live page (can save website assignments)
        elif cmd == ID_REPORT:
            subprocess.Popen([sys.executable, os.path.join(self.base, "report.py")], cwd=self.base,
                             creationflags=0x08000000)
        elif cmd == ID_FOLDER:
            os.startfile(self.base)
        elif cmd == ID_QUIT:
            self.quit_event.set()
            user32.DestroyWindow(self.hwnd)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY and lparam in (WM_LBUTTONUP, WM_RBUTTONUP):
                self._menu()
                return 0
            if msg == WM_TIMER:
                self._refresh_tip()
                return 0
            if msg == self.taskbar_created:     # Explorer restarted -> add the icon again
                self._add()
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid()))
                user32.PostQuitMessage(0)
                return 0
        except Exception as e:                  # an icon error must never stop measuring
            self.log(f"tray icon: {e}")
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _run(self):
        try:
            self._proc = WNDPROC(self._wndproc)                      # keep a reference
            hinst = kernel32.GetModuleHandleW(None)
            cls = WNDCLASSW()
            cls.lpfnWndProc, cls.hInstance, cls.lpszClassName = self._proc, hinst, "TimeprintTray"
            user32.RegisterClassW(ctypes.byref(cls))
            self.taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
            self.hwnd = user32.CreateWindowExW(0, cls.lpszClassName, "Timeprint", 0, 0, 0, 0, 0,
                                               None, None, hinst, None)
            if not self.hwnd:
                self.log("tray icon: could not create the window")
                return
            self.icon = make_icon()
            self._add()
            user32.SetTimer(self.hwnd, 1, 2000, None)
            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as e:
            self.log(f"tray icon failed: {e}")
