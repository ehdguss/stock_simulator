"""서버 연결을 유지한 새 게임 초기화와 이전 게임 요청 차단 검증."""
from concurrent.futures import ThreadPoolExecutor
import unittest
from tests import test_system


class NewGameTests(unittest.TestCase):
    setUp = test_system.NetworkTests.setUp
    tearDown = test_system.NetworkTests.tearDown
    client = test_system.NetworkTests.client

    def test_reset_players_market_history_and_stale_requests(self):
        """계좌 식별자는 보존하고 자산·기록을 초기화하며 다른 연결도 새 상태로 복귀한다."""
        with self.client() as first, self.client() as second:
            first_id = first.request('CREATE_ACCOUNT')['data']['account_id']
            second_id = second.request('CREATE_ACCOUNT')['data']['account_id']
            status = first.request('START_GAME')['data']
            self.assertFalse(first.request('NEW_GAME', {'game_id': status['game_id']})['success'])
            buy = {'stock_code': 'STK001', 'side': 'BUY', 'order_type': 'MARKET', 'quantity': 1}
            first.request('PLACE_ORDER', buy)
            pending = dict(buy, order_type='LIMIT', price=100)
            old_order = second.request('PLACE_ORDER', pending)['data']['order_id']
            first.request('ADD_BOT', {'strategy': 'RANDOM'})
            first.request('END_GAME')
            result = first.request('NEW_GAME', {'game_id': status['game_id']})
            self.assertTrue(result['success'])
            self.assertEqual(result['data']['game_id'], 2)
            self.assertEqual(result['data']['remaining_seconds'], 1200)
            self.assertEqual(result['data']['status'], 'RUNNING')
            self.assertEqual(second.request('PLACE_ORDER', buy)['error']['code'], 'GAME_CHANGED')
            for client, account_id in ((first, first_id), (second, second_id)):
                snapshot = client.request('GET_SNAPSHOT', {'stock_code': 'STK001'})['data']
                self.assertEqual(snapshot['account']['account_id'], account_id)
                self.assertEqual(snapshot['account']['cash'], 10000000)
                self.assertEqual(snapshot['account']['holdings'], {})
                self.assertEqual(snapshot['account']['total_profit'], 0)
                self.assertEqual(snapshot['orders'], [])
                self.assertEqual(snapshot['trades'], [])
                self.assertEqual(snapshot['bots'], [])
                self.assertTrue(all(s['last_price'] == s['initial_price'] and s['volume'] == 0
                                    for s in snapshot['stocks']))
                self.assertEqual(len(snapshot['book']['asks']), 3)
            new_order = second.request('PLACE_ORDER', pending)['data']['order_id']
            self.assertNotEqual(old_order, new_order)
            self.assertEqual(second.request('CANCEL_ORDER', {'order_id': old_order})['error']['code'], 'UNKNOWN_ORDER')
            self.assertTrue(first.request('PLACE_ORDER', buy)['success'])

    def test_two_restart_requests_only_start_one_game(self):
        """같은 종료 게임을 두 사용자가 동시에 초기화해도 새 게임 하나만 시작한다."""
        with self.client() as first, self.client() as second:
            for client in (first, second):
                client.request('CREATE_ACCOUNT')
            first.request('START_GAME')
            first.request('END_GAME')
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda client: client.request('NEW_GAME', {'game_id': 1}), (first, second)))
            self.assertEqual(sum(result['success'] for result in results), 1)
            self.assertEqual(first.request('GET_GAME_STATUS')['data']['game_id'], 2)

    def test_default_bots_recreated_with_same_scheduler(self):
        """기본 Bot은 초기화 후 한 번만 다시 생성하며 스케줄러 연결을 유지한다."""
        self.server.worker.call(lambda: setattr(self.server.bots, 'defaults', [{'strategy': 'MARKET_MAKER'}]))
        runner = self.server.bot_runner
        with self.client() as client:
            client.request('CREATE_ACCOUNT')
            client.request('START_GAME')
            self.assertEqual(len(client.request('LIST_BOTS')['data']), 1)
            self.server.worker.call(self.server.bots.tick)
            client.request('END_GAME')
            self.assertTrue(client.request('NEW_GAME', {'game_id': 1})['success'])
            bots = client.request('LIST_BOTS')['data']
            self.assertEqual(len(bots), 1)
            self.assertTrue(bots[0]['active'])
            self.assertIs(self.server.bot_runner, runner)
            self.server.worker.call(self.server.bots.tick)
            self.assertGreater(client.request('LIST_BOTS')['data'][0]['cycles'], 0)
