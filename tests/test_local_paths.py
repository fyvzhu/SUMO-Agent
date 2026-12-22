"""Use production file registration, dialogues, isolated MySQL and native SUMO."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from backend.config.config import settings
from backend.service.path_inputs import checked_input, split_paths



class InputPaths(unittest.TestCase):
    def test_paths_with_spaces_and_multiple_files(self):
        base = Path(tempfile.gettempdir()) / 'SUMO 输出'
        a, b = base / '道路 1.net.xml', base / '计数.csv'
        files, dirs, _ = split_paths(f'使用 {a} 和 {b}，输出到 {base}')
        self.assertEqual(([str(a), str(b)], [str(base)]), (files, dirs))
        self.assertEqual([str(base)], split_paths(str(base))[1])
        self.assertEqual([str(base)], split_paths(f'请保存到{base}并确认提交任务')[1])

    def test_outside_roots_and_link_rejected(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            settings, 'local_input_roots', str(Path(tmp) / 'shared')
        ):
            src = Path(tmp) / 'data.csv'
            src.write_bytes(b'private')
            with self.assertRaises(ValueError):
                checked_input(str(src))
            shared = Path(tmp) / 'shared'
            shared.mkdir()
            (shared / 'linked.csv').hardlink_to(src)
            with self.assertRaises(ValueError):
                checked_input(str(shared / 'linked.csv'))
