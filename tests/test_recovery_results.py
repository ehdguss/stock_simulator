"""복구 세션과 SQLite 결과를 TCP 요청으로 검증한다."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest

from client.tcp_client import TradingClient
from server.tcp_server import TradingServer
from tests.test_system import new_market


class RecoveryAndResultsTests(unittest.TestCase):
    def test_last_player_leaving_saves_result(self):
        """마지막 참가자가 퇴장해도 시작한 경기의 결과를 잃지 않는다."""
        with TemporaryDirectory() as directory:
            server = TradingServer(new_market(), port=0, results_path=Path(directory) / 'results.sqlite3')
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                with TradingClient(*server.address) as client:
                    self.assertTrue(client.request('CREATE_ROOM', {'nickname': '참가자'})['success'])
                    self.assertTrue(client.request('START_GAME')['success'])
                    self.assertTrue(client.request('LEAVE_ROOM')['success'])
                    games = client.request('LIST_RESULTS')['data']
                    self.assertEqual(len(games), 1)
                    self.assertEqual(games[0]['reason'], 'ROOM_EMPTY')
                    self.assertEqual(games[0]['ranking'][0]['nickname'], '참가자')
            finally:
                server.close()
                thread.join()

    def test_recovery_and_result_after_restart(self):
        """같은 계좌를 복구하고 종료 결과를 서버 재시작 후 조회한다."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'results.sqlite3'
            server = TradingServer(new_market(), port=0, results_path=path)
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                with TradingClient(*server.address) as host:
                    room = host.request('CREATE_ROOM', {'nickname': '방장'})['data']
                    code = room['game_status']['room_id']
                    recovery = {'room_id': code, 'recovery_token': room['recovery_token']}
                    host.request('START_GAME')
                    order = {'stock_code': 'STK001', 'side': 'BUY', 'order_type': 'LIMIT',
                             'price': 100, 'quantity': 1}
                    order_id = host.request('PLACE_ORDER', order)['data']['order_id']
                    with TradingClient(*server.address) as duplicate:
                        self.assertEqual(duplicate.request('REJOIN_ROOM', recovery)['error']['code'], 'ACCOUNT_ACTIVE')
                with TradingClient(*server.address) as client:
                    for _ in range(100):
                        resumed = client.request('REJOIN_ROOM', recovery)
                        if resumed['success']:
                            break
                        time.sleep(0.01)
                    self.assertTrue(resumed['success'])
                    self.assertEqual(resumed['data']['account']['account_id'], room['account']['account_id'])
                    self.assertEqual(client.request('GET_ORDERS')['data'][0]['order_id'], order_id)
                    client.request('END_GAME')
                    client.request('END_GAME')
                    self.assertEqual(len(client.request('LIST_RESULTS')['data']), 1)
                    client.request('LEAVE_ROOM')
                    self.assertEqual(client.request('REJOIN_ROOM', recovery)['error']['code'], 'RECOVERY_EXPIRED')
            finally:
                server.close()
                thread.join()
            server = TradingServer(new_market(), port=0, results_path=path)
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                with TradingClient(*server.address) as client:
                    games = client.request('LIST_RESULTS')['data']
                    self.assertEqual(len(games), 1)
                    self.assertEqual(games[0]['ranking'][0]['nickname'], '방장')
                    self.assertEqual(games[0]['ranking'][0]['equity'], 10000000)
            finally:
                server.close()
                thread.join()
