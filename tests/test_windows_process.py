"""Real child execution and reaping under Uvicorn's Windows reload loop."""
import asyncio
import ctypes
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.infrastructure.sumo.environment import find_netconvert
from backend.infrastructure.sumo.process_runner import run_process


@unittest.skipUnless(sys.platform == 'win32', 'Windows reload compatibility')
class WindowsReloadProcessTests(unittest.TestCase):
    def under_reload_loop(self, operation):
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            return runner.run(operation)

    def test_netconvert_version_executes_under_selector_loop(self):
        try:
            binary = find_netconvert()
        except RuntimeError as exc:
            self.skipTest(str(exc))
        error = None
        try:
            result = self.under_reload_loop(run_process([str(binary), '--version']))
        except Exception as exc:
            error = type(exc).__name__
        self.assertIsNone(error, 'Real netconvert must work under the Windows reload loop')
        self.assertIn('SUMO', result)

    def assert_reaped(self, cancel):
        with tempfile.TemporaryDirectory() as temp:
            pid_path = Path(temp) / 'child.pid'
            code = 'import os,time,pathlib;pathlib.Path(' + repr(str(pid_path)) + ').write_text(str(os.getpid()));time.sleep(60)'
            async def scenario():
                task = asyncio.create_task(run_process([sys.executable, '-c', code]))
                try:
                    async with asyncio.timeout(5):
                        while not pid_path.exists() and not task.done():
                            await asyncio.sleep(0.01)
                    if task.done():
                        await task
                    if cancel:
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await task
                    else:
                        with self.assertRaises(TimeoutError):
                            await asyncio.wait_for(task, 0.02)
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
            self.under_reload_loop(scenario())
            pid = int(pid_path.read_text())
            kernel = ctypes.windll.kernel32
            kernel.OpenProcess.restype = ctypes.c_void_p
            handle = kernel.OpenProcess(0x1000, False, pid)
            if handle:
                try:
                    code = ctypes.c_ulong()
                    self.assertTrue(kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)))
                    self.assertNotEqual(259, code.value, 'Child must have exited before cancellation returns')
                finally:
                    kernel.CloseHandle(ctypes.c_void_p(handle))

    def test_selector_cancellation_waits_until_child_exits(self):
        self.assert_reaped(True)

    def test_selector_timeout_waits_until_child_exits(self):
        self.assert_reaped(False)


if __name__ == '__main__':
    unittest.main(verbosity=2)
