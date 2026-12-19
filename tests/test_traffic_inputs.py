import tempfile,unittest
from pathlib import Path
from backend.uploads.store import UploadStore

class TrafficInputTests(unittest.TestCase):
    def test_owned_session_integrity_and_list(self):
        with tempfile.TemporaryDirectory() as directory:
            store=UploadStore(Path(directory));data=b'origin_lon,origin_lat,destination_lon,destination_lat,depart\n1,2,3,4,0\n'
            record=store.create_input('alice','session-a','task-a','od_data',data,'od.csv')
            self.assertEqual(1,len(store.list_inputs('alice','session-a')))
            self.assertFalse(store.list_inputs('alice','session-b'))
            self.assertEqual(data,store.input_path('alice',record['id'],'session-a').read_bytes())
            for owner,sid in [('bob','session-a'),('alice','session-b')]:
                with self.assertRaises(ValueError):store.input_path(owner,record['id'],sid)
            store.input_path('alice',record['id'],'session-a').write_bytes(b'corrupt')
            with self.assertRaises(ValueError):store.input_path('alice',record['id'],'session-a')
