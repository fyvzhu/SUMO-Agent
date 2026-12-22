import unittest
import json
from unittest.mock import AsyncMock, patch


class PlaceConfirmationTests(unittest.IsolatedAsyncioTestCase):
    async def test_geocoder_handles_empty_connection_error_and_retries_once(self):
        import httpx
        from backend.infrastructure.sumo import real_network as rn
        candidate = {'boundingbox':['1','2','3','4']}
        with patch.object(rn.asyncio,'sleep',new_callable=AsyncMock), patch.object(rn,'_request',
                side_effect=[httpx.ConnectError(''),json.dumps([candidate]),httpx.ConnectError(''),httpx.ConnectError('')]) as request:
            box, _ = await rn.resolve_place_area(None,'某区')
            self.assertEqual([3,1,4,2],box)
            with self.assertRaisesRegex(RuntimeError,'无法连接服务.*ConnectError'):
                await rn.resolve_place_area(None,'某区')
            self.assertEqual(4,request.await_count)
