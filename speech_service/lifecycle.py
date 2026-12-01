"""The bundled speech worker must not outlive its owning backend."""
from __future__ import annotations

import os
import threading
import time


def watch_owner() -> None:
    raw = os.environ.get('SELP_SPEECH_OWNER_PID', '')
    if not raw:
        return  # standalone speech service
    owner = int(raw)
    if owner <= 0 or owner == os.getpid():
        raise RuntimeError('Invalid speech service owner PID')

    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.OpenProcess(0x100000, False, owner)  # SYNCHRONIZE only
        if not handle:
            if ctypes.get_last_error() == 87:  # owner already exited
                os._exit(0)
            raise RuntimeError('Cannot monitor the speech service owner')

        def wait() -> None:
            try:
                result = kernel.WaitForSingleObject(handle, 0xFFFFFFFF)
            finally:
                kernel.CloseHandle(handle)
            os._exit(0 if result == 0 else 1)
    else:
        def wait() -> None:
            while True:
                try:
                    os.kill(owner, 0)
                except ProcessLookupError:
                    os._exit(0)
                except PermissionError:
                    pass
                time.sleep(0.5)

    threading.Thread(target=wait, name='speech-owner', daemon=True).start()
