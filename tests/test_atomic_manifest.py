"""Atomic publication survives transient Windows scanner/read-sharing locks."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from backend.infrastructure import artifacts


class AtomicManifestTests(unittest.TestCase):
    def test_transient_windows_access_denied_retries_without_truncation(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory=Path(temporary)
            artifacts.write_manifest(directory,{'old':True})
            replace=artifacts.os.replace
            failure=PermissionError('sharing violation');failure.winerror=5
            calls=[]
            def locked(source,target):
                calls.append(1)
                if len(calls)<3:
                    self.assertEqual({'old':True},json.loads(Path(target).read_text()))
                    raise failure
                replace(source,target)
            with patch.object(artifacts.os,'replace',locked),patch.object(artifacts.time,'sleep') as sleep:
                artifacts.write_manifest(directory,{'new':True})
            self.assertEqual(3,len(calls));self.assertEqual(2,sleep.call_count)
            self.assertEqual({'new':True},json.loads((directory/'manifest.json').read_text()))
            self.assertEqual(['manifest.json'],[p.name for p in directory.iterdir()])
    def test_persistent_denial_retains_old_manifest_and_cleans_temporary(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory=Path(temporary);artifacts.write_manifest(directory,{'old':True})
            with patch.object(artifacts.os,'replace',side_effect=PermissionError('denied')),patch.object(artifacts.time,'sleep') as sleep:
                with self.assertRaises(PermissionError):artifacts.write_manifest(directory,{'new':True})
            self.assertFalse(sleep.called)
            self.assertEqual({'old':True},json.loads((directory/'manifest.json').read_text()))
            self.assertEqual(['manifest.json'],[p.name for p in directory.iterdir()])
