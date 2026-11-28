"""두 방과 방장 권한, 확정 순위를 실제 TCP 연결에서 검증한다."""
import unittest

from tests import test_system


class RoomTests(unittest.TestCase):
    setUp = test_system.NetworkTests.setUp
    tearDown = test_system.NetworkTests.tearDown
    client = test_system.NetworkTests.client

    def test_isolation_host_transfer_and_final_ranking(self):
        """같은 방의 권한·공동 순위와 독립 시장의 수명 주기를 확인한다."""
        with self.client() as host, self.client() as guest, self.client() as other:
            created = host.request('CREATE_ROOM', {'nickname': '방장'})['data']
            room_id = created['game_status']['room_id']
            guest.request('JOIN_ROOM', {'nickname': '참가자', 'room_id': room_id})
            other.request('CREATE_ROOM', {'nickname': '다른 방'})
            self.assertEqual(guest.request('START_GAME')['error']['code'], 'NOT_HOST')
            self.assertTrue(host.request('START_GAME')['success'])
            other.request('START_GAME')
            snapshot = guest.request('GET_SNAPSHOT')['data']
            self.assertEqual([row['rank'] for row in snapshot['ranking']], [1, 1])
            order = {'stock_code': 'STK001', 'order_type': 'MARKET', 'quantity': 1}
            guest.request('PLACE_ORDER', {**order, 'side': 'BUY'})
            guest.request('PLACE_ORDER', {**order, 'side': 'SELL'})
            self.assertEqual(other.request('GET_SNAPSHOT')['data']['trades'], [])
            self.assertEqual(guest.request('END_GAME')['error']['code'], 'NOT_HOST')
            host.request('LEAVE_ROOM')
            self.assertTrue(guest.request('GET_GAME_STATUS')['data']['is_host'])
            self.assertTrue(guest.request('END_GAME')['success'])
            final = guest.request('GET_SNAPSHOT')['data']['ranking']
            self.assertEqual([row['rank'] for row in final], [1, 2])
            self.assertEqual(final, guest.request('GET_SNAPSHOT')['data']['ranking'])
            self.assertTrue(guest.request('NEW_GAME', {'game_id': 1})['success'])
            self.assertEqual(len(guest.request('GET_SNAPSHOT')['data']['ranking']), 1)
            self.assertEqual(other.request('GET_GAME_STATUS')['data']['status'], 'RUNNING')
            self.assertEqual(other.request('GET_GAME_STATUS')['data']['game_id'], 1)
