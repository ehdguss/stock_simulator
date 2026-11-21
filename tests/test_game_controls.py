"""게임 일시정지·재개·종료의 상태 전이와 공유 서버 동작을 검증한다."""
import unittest
from unittest.mock import patch
from bots.manager import BotManager
from market.models import MarketError
from tests import test_system


class GameControlTests(unittest.TestCase):
    def test_twenty_minutes_and_five_second_chart(self):
        """20분 제한과 5초 체결 집계, 빈 구간 생략을 확인한다."""
        from client import gui
        market = test_system.new_market()
        self.assertEqual(market.game_status()['remaining_seconds'], 1200)
        trades = [{'stock_code': 'STK001', 'timestamp': 1000 + elapsed,
                   'game_elapsed_seconds': elapsed, 'price': price, 'quantity': 2}
                  for elapsed, price in ((1, 100), (4, 110), (11, 90), (1200, 999))]
        with patch.dict(gui.state, {'game_start_epoch': 1000, 'trades': trades}):
            bars = gui.build_trade_bars('STK001')
            self.assertEqual([index for index, _ in bars], [0, 2])
            self.assertEqual(bars[0][1]['open'], 100)
            self.assertEqual(bars[0][1]['close'], 110)
            self.assertEqual(bars[0][1]['volume'], 4)

    def test_chart_excludes_pause_duration(self):
        """실제 시각이 30분을 넘어도 게임 경과 시간으로 체결을 집계하는지 확인한다."""
        from client import gui
        trade = {'stock_code': 'STK001', 'timestamp': 5000, 'game_elapsed_seconds': 20,
                 'price': 70100, 'quantity': 1}
        with patch.dict(gui.state, {'game_start_epoch': 1000, 'trades': [trade]}):
            self.assertEqual(gui.build_trade_bars('STK001')[0][0], 4)

    def test_pause_freezes_clock_and_rejects_orders(self):
        """일시정지한 동안 시간·주문·Bot 실행이 멈추고 남은 시간부터 재개하는지 검증한다."""
        market = test_system.new_market()
        account = market.create_account()['account_id']
        manager = BotManager(market)
        manager.add({'strategy': 'MARKET_MAKER'})
        with patch('market.market.time.monotonic', return_value=100):
            market.start_game()
        with patch('market.market.time.monotonic', return_value=110):
            paused = market.pause_game()
        with patch('market.market.time.monotonic', return_value=5000):
            self.assertEqual(market.game_status()['remaining_seconds'], 1190)
            self.assertEqual(market.pause_game()['remaining_seconds'], 1190)
            manager.tick()
            self.assertEqual(manager.bots['bot-1'].cycles, 0)
            with self.assertRaises(MarketError) as error:
                market.place_order(account, {'stock_code': 'STK001', 'side': 'BUY',
                    'order_type': 'MARKET', 'quantity': 1})
            self.assertEqual(error.exception.code, 'GAME_PAUSED')
            self.assertEqual(market.resume_game()['remaining_seconds'], 1190)
        with patch('market.market.time.monotonic', return_value=5010):
            self.assertEqual(market.game_status()['remaining_seconds'], 1180)
            manager.tick()
            self.assertEqual(manager.bots['bot-1'].cycles, 1)

    def test_end_releases_all_reservations_and_preserves_assets(self):
        """일시정지 상태에서 종료해도 모든 미체결을 취소하고 최종 자산을 보존한다."""
        market = test_system.new_market()
        account = market.create_account()['account_id']
        order = market.place_order(account, {'stock_code': 'STK001', 'side': 'BUY',
            'order_type': 'LIMIT', 'price': 69000, 'quantity': 10})
        cash = market.accounts[account].cash
        market.start_game()
        market.pause_game()
        self.assertTrue(market.end_game()['ended'])
        self.assertEqual(market.game_status()['end_reason'], 'USER_ENDED')
        self.assertEqual(market.accounts[account].reserved_cash, 0)
        self.assertEqual(market.accounts[account].cash, cash)
        self.assertEqual(market.orders[order['order_id']].status, 'CANCELLED')
        self.assertTrue(market.end_game()['ended'])
        self.assertTrue(market.start_game()['ended'])
        with self.assertRaises(MarketError):
            market.resume_game()

    def test_expiry_releases_user_reservations(self):
        """시간 만료 시 Bot뿐 아니라 사용자 예약도 해제하고 스냅샷에 반영한다."""
        market = test_system.new_market()
        account = market.create_account()['account_id']
        market.place_order(account, {'stock_code': 'STK001', 'side': 'BUY',
            'order_type': 'LIMIT', 'price': 69000, 'quantity': 10})
        market.start_game()
        market.game_deadline = 0
        snapshot = market.snapshot(account)
        self.assertEqual(snapshot['game_status']['end_reason'], 'TIME_LIMIT')
        self.assertEqual(snapshot['account']['reserved_cash'], 0)


class GameControlNetworkTests(unittest.TestCase):
    setUp = test_system.NetworkTests.setUp
    tearDown = test_system.NetworkTests.tearDown
    client = test_system.NetworkTests.client

    def test_shared_pause_resume_end(self):
        """두 클라이언트가 일시정지·재개·종료를 공유하고 종료 후 주문을 거절하는지 검증한다."""
        with self.client() as first, self.client() as second:
            first.request('CREATE_ACCOUNT')
            second.request('CREATE_ACCOUNT')
            first.request('START_GAME')
            first.request('ADD_BOT', {'strategy': 'MARKET_MAKER'})
            self.assertTrue(first.request('PAUSE_GAME')['data']['paused'])
            self.assertEqual(second.request('GET_SNAPSHOT')['data']['game_status']['status'], 'PAUSED')
            order = {'stock_code': 'STK001', 'side': 'BUY', 'order_type': 'LIMIT', 'price': 69000, 'quantity': 1}
            self.assertEqual(second.request('PLACE_ORDER', order)['error']['code'], 'GAME_PAUSED')
            self.assertEqual(second.request('RESUME_GAME')['data']['status'], 'RUNNING')
            self.assertTrue(second.request('PLACE_ORDER', order)['success'])
            self.assertTrue(first.request('END_GAME')['data']['ended'])
            snapshot = second.request('GET_SNAPSHOT')['data']
            self.assertEqual(snapshot['game_status']['status'], 'ENDED')
            self.assertEqual(snapshot['account']['reserved_cash'], 0)
            self.assertTrue(all(not b['active'] for b in snapshot['bots']))
            self.assertEqual(second.request('PLACE_ORDER', order)['error']['code'], 'GAME_FINISHED')
