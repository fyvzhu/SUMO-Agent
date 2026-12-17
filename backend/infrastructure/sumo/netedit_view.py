"""Capture only the drawing child of an application-owned NetEdit process."""

import base64
import ctypes as ct
from ctypes import wintypes as wt
from io import BytesIO
from pathlib import Path
import subprocess
import tempfile
import time
from xml.etree import ElementTree as ET

from backend.config.config import settings
from backend.infrastructure.logging import logger
from .environment import find_binary


def checked_snapshot(path, digest, dest):
    from backend.infrastructure.sumo.network_query import _read_xml

    root, checksum = _read_xml(path, 'net' if digest else 'additional')
    if digest and checksum != digest:
        raise ValueError('路网版本已经变化，请重新打开预览。')
    if any(
        el.tag.split('}')[-1] == 'include'
        or any(name in el.attrib for name in ('file', 'href', 'output', 'imgFile'))
        for el in root.iter()
    ):
        raise ValueError('预览不支持外部文件引用。')
    ET.ElementTree(root).write(dest, encoding='utf8', xml_declaration=True)


def _windows(pid, parent=None):
    user = ct.windll.user32
    windows = []

    @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def collect(hwnd, _):
        owner = wt.DWORD()
        user.GetWindowThreadProcessId(hwnd, ct.byref(owner))
        if owner.value == pid and user.IsWindowVisible(hwnd):
            r = wt.RECT()
            user.GetWindowRect(hwnd, ct.byref(r))
            windows.append((hwnd, r.left, r.top, r.right - r.left, r.bottom - r.top))
        return True

    if parent:
        user.EnumChildWindows(parent, collect, 0)
    else:
        user.EnumWindows(collect, 0)
    return windows


class NativeView:
    def __init__(self, path, digest, selection, viewport, background=None):
        self.proc = None
        self.temp = tempfile.TemporaryDirectory(prefix='sumo-view-')
        directory = Path(self.temp.name)
        try:
            checked_snapshot(path, digest, directory / 'preview.net.xml')
            cmd = [
                str(find_binary('netedit', settings.sumo_home)),
                '--sumo-net-file',
                'preview.net.xml',
                '--window-size',
                '1180,940',
                '--window-pos',
                '40,100',
            ]
            if selection:
                (directory / 'selected.txt').write_text('\n'.join(sorted(selection)) + '\n', encoding='utf8')
                cmd.extend(['--selection-file', 'selected.txt'])
            if viewport:
                root = ET.Element('viewsettings')
                ET.SubElement(root, 'viewport', **{key: str(value) for key, value in viewport.items()})
                ET.ElementTree(root).write(directory / 'view.xml')
                cmd.extend(['--gui-settings-file', 'view.xml'])
            if background:
                checked_snapshot(background, None, directory / 'background.poly.xml')
                cmd.extend(['--additional-files', 'background.poly.xml'])
            info = subprocess.STARTUPINFO()
            info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            info.wShowWindow = 4  # SW_SHOWNOACTIVATE
            self.proc = subprocess.Popen(
                cmd,
                cwd=directory,
                startupinfo=info,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self.placed = False
            self.ready = None
            self.computed = False
            logger.debug('NetEdit 预览进程启动 pid={} 高亮对象数={}', self.proc.pid, len(selection))
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=5)
            logger.info('NetEdit 预览已关闭 pid={}', self.proc.pid)
        self.temp.cleanup()

    def frame(self, action):
        user = ct.windll.user32
        old = user.SetThreadDpiAwarenessContext(ct.c_void_p(-4))
        try:
            return self._capture(user, action)
        finally:
            if old:
                user.SetThreadDpiAwarenessContext(ct.c_void_p(old))

    def _capture(self, user, action):
        from PIL import ImageGrab

        if self.proc.poll() is not None:
            raise ValueError('NetEdit 已退出，请重新打开预览。')
        tops = _windows(self.proc.pid)
        if not tops:
            return None
        hwnd, _, _, width, height = max(tops, key=lambda a: a[3] * a[4])
        if width < 600 or height < 360:
            return None
        if not self.placed:
            user.SetWindowPos(hwnd, 1, 40, 100, 0, 0, 17)
            self.placed = True
        origin = wt.POINT()
        user.ClientToScreen(hwnd, ct.byref(origin))
        candidates = [
            r
            for r in _windows(self.proc.pid, hwnd)
            if r[1] - origin.x > 120 and r[3] > width * 0.46 and r[4] > height * 0.34
        ]
        if not candidates:
            return None
        target, x, y, w, h = min(candidates, key=lambda a: a[3] * a[4])
        if not self.ready:
            self.ready = time.monotonic()
            user.SetWindowPos(hwnd, 1, 40, 100, 0, 0, 17)
            return None
        if time.monotonic() - self.ready < 0.35:
            return None
        if self.computed and action:
            # FOX handles keyboard navigation even when its window is behind
            # the browser. Never forward arbitrary keystrokes or desktop input.
            keys = [0x6B if action.zoom > 0 else 0x6D] * abs(action.zoom)
            for step, negative, positive in [(action.dx, 0x27, 0x25), (action.dy, 0x28, 0x26)]:
                if step:
                    keys.extend([positive if step > 0 else negative] * max(1, round(abs(step) * 13)))
            for key in keys:
                self._send_key(user, target, key)
            time.sleep(0.12)
        # ImageGrab(window=...) uses PrintWindow on this HWND. Never capture the desktop.
        if self.proc.poll() is not None or hwnd not in {r[0] for r in _windows(self.proc.pid)}:
            raise ValueError('预览窗口已关闭。')
        im = ImageGrab.grab(window=hwnd)
        left, top = x - origin.x, y - origin.y
        if left < 0 or top < 0 or left + w > im.width or top + h > im.height:
            raise ValueError('无法定位 NetEdit 路网视图。')
        im = im.crop((left, top, left + w, top + h))
        if im.getextrema()[0][0] == im.getextrema()[0][1]:
            return None
        if not self.computed:
            # FOX creates the canvas before loading the network. Wait for actual
            # drawing before computing junctions, and discard the uncomputed frame.
            self._send_key(user, target, 0x74)  # F5, Compute Junctions
            self.computed = True
            self.ready = time.monotonic()
            logger.info('[路网预览] 已通知 NetEdit 计算路口形状，等待预览画面刷新，进程 {}。', self.proc.pid)
            return None
        buf = BytesIO()
        im.save(buf, format='PNG', compress_level=1)
        return base64.b64encode(buf.getvalue()).decode('ascii')

    def _send_key(self, user, target, key):
        owner = wt.DWORD()
        user.GetWindowThreadProcessId(target, ct.byref(owner))
        if self.proc.poll() is not None or owner.value != self.proc.pid:
            raise ValueError('预览窗口已关闭。')
        flags = 1 | (user.MapVirtualKeyW(key, 0) << 16)
        if not (user.PostMessageW(target, 0x100, key, flags)
                and user.PostMessageW(target, 0x101, key, flags | 0xC0000000)):
            raise ValueError('无法向 NetEdit 预览窗口发送操作。')
