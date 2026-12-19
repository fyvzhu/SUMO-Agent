import unittest
from unittest.mock import AsyncMock
from fastapi import HTTPException
from pydantic import ValidationError
from backend.api.router import netedit as viewer


class PreviewTests(unittest.IsolatedAsyncioTestCase):
    def test_navigation_is_bounded_and_no_desktop_input(self):
        for kwargs in (dict(zoom=100), dict(dx=float("nan")), dict(key="F4"), dict(hwnd=1)):
            with self.assertRaises(ValidationError):
                viewer.Navigation(token='x' * 36, **kwargs)

    def test_selection_separates_linked_geometry_from_target(self):
        change = dict(changed_edges={'A1A2': {}, 'A2A1': {}, 'left2A2': {}}, added_edges=[], deleted_edges=[])
        net = dict(selected_edges=[], changes=change)
        self.assertEqual({'left2A2'}, viewer.targets({'edge_ids': ['left2A2']}, net))
        self.assertEqual(
            {'A1A2', 'B2A2'}, viewer.targets({'connections': [{'from_edge': 'A1A2', 'to_edge': 'B2A2'}]}, net)
        )

    def test_first_painted_frame_computes_junctions_once_before_display(self):
        from unittest.mock import Mock, patch
        from PIL import Image
        from backend.infrastructure.sumo import netedit_view as native

        view = native.NativeView.__new__(native.NativeView)
        view.proc = Mock(pid=123)
        view.proc.poll.return_value = None
        view.placed, view.ready, view.computed = True, 1, False
        view._send_key = Mock()
        user = Mock()
        def windows(pid, parent=None):
            return [(22, 150, 0, 700, 500)] if parent else [(11, 0, 0, 900, 600)]
        blank = Image.new('RGB', (900, 600), 'white')
        painted = blank.copy()
        painted.putpixel((400, 300), (0,0,0))
        with patch.object(native, '_windows', windows), patch.object(native.time, 'monotonic', return_value=10) as timer, \
             patch('PIL.ImageGrab.grab', side_effect=[blank, painted, painted, painted]):
            self.assertIsNone(view._capture(user, None))
            view._send_key.assert_not_called()
            self.assertIsNone(view._capture(user, None))
            self.assertIsNone(view._capture(user, None))
            timer.return_value = 11
            self.assertTrue(view._capture(user, None))
            self.assertTrue(view._capture(user, None))
            view._send_key.assert_called_once_with(user, 22, 0x74)

    async def test_wrong_owner_or_session_cannot_read_or_stop_window(self):
        item = viewer.Preview('alice', 'session-a')
        item.dispose = AsyncMock()
        nav = viewer.Navigation(token='x' * 36, close=True)
        viewer._views[nav.token] = item
        self.addCleanup(viewer._views.pop, nav.token, None)
        for name, sid in [('bob', 'session-a'), ('alice', 'session-b')]:
            with self.assertRaises(HTTPException) as problem:
                await viewer.update(nav, sid, name)
            self.assertEqual(404, problem.exception.status_code)
        item.dispose.assert_not_awaited()
        await viewer.update(nav, 'session-a', 'alice')
        item.dispose.assert_awaited_once()
        self.assertNotIn(nav.token, viewer._views)
