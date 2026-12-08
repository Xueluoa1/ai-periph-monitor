"""Run a widget command after Windows has finished dismissing its popup."""
import ctypes
from ctypes import wintypes

user = ctypes.WinDLL('user32', use_last_error=True)
user.CreatePopupMenu.argtypes = []
user.CreatePopupMenu.restype = wintypes.HMENU
user.DestroyMenu.argtypes = [wintypes.HMENU]
user.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
user.SetForegroundWindow.argtypes = [wintypes.HWND]
user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]


def pick_action(hwnd, x, y, entries):
    """Entries are separators (None) or (label, callback/submenu[, checked])."""
    actions = {}

    def make_menu(items):
        menu = user.CreatePopupMenu()
        if not menu:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            for item in items:
                flags, value, label = 0x800, 0, None  # MF_SEPARATOR
                if item is not None:
                    label, target, *checked = item
                    if isinstance(target, list):
                        flags, value = 0x10, make_menu(target)  # MF_POPUP
                    else:
                        flags = 8 if checked and checked[0] else 0  # MF_CHECKED
                        value = len(actions) + 1
                        actions[value] = target
                if not user.AppendMenuW(menu, flags, value, label):
                    error = ctypes.WinError(ctypes.get_last_error())
                    if flags == 0x10:
                        user.DestroyMenu(value)
                    raise error
            return menu
        except Exception:
            user.DestroyMenu(menu)
            raise

    menu = make_menu(entries)
    try:
        user.SetForegroundWindow(hwnd)
        # TPM_RIGHTBUTTON | TPM_NONOTIFY | TPM_RETURNCMD
        selected = user.TrackPopupMenu(menu, 0x182, x, y, 0, hwnd, None)
        user.PostMessageW(hwnd, 0, 0, 0)
        return actions.get(selected)
    finally:
        user.DestroyMenu(menu)
