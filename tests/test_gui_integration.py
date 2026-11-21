"""창을 띄우지 않고 GUI용 서버 기능과 네트워크 스레드를 검증한다."""
import importlib
import time
import unittest
from unittest.mock import patch
from client.gui_connection import MarketConnection
from tests import test_system
from market.models import MarketError


class GameTests(unittest.TestCase):
    def test_clock_and_finished_order(self):
        """게임 시작의 멱등성과 단조 시계 기반 종료 후 주문 거절을 검증한다."""
        market = test_system.new_market()
        account = market.create_account()['account_id']
        self.assertFalse(market.game_status()['started'])
        with patch('market.market.time.monotonic', return_value=100):
            first = market.start_game()
        with patch('market.market.time.monotonic', return_value=110):
            self.assertEqual(market.start_game()['started_at'], first['started_at'])
            self.assertEqual(market.game_status()['remaining_seconds'], 1190)
        with patch('market.market.time.monotonic', return_value=1900):
            self.assertTrue(market.game_status()['ended'])
            with self.assertRaises(MarketError) as error:
                market.place_order(account, {'stock_code': 'STK001', 'side': 'BUY',
                    'order_type': 'MARKET', 'quantity': 1})
            self.assertEqual(error.exception.code, 'GAME_FINISHED')

    def test_import_without_window(self):
        """GUI 모듈을 import하는 것만으로 창이나 연결을 생성하지 않는지 확인한다."""
        import tkinter
        with patch.object(tkinter, 'Tk', side_effect=AssertionError('unexpected window')):
            importlib.import_module('client.gui')

    def test_chart_ohlcv_without_synthetic_candles(self):
        """체결 순서와 분별 OHLCV 및 빈 구간 생략을 검증한다."""
        from client import gui
        trades = [{'stock_code': 'STK001', 'timestamp': timestamp, 'price': price, 'quantity': 2}
                  for timestamp, price in ((1040, 110), (1010, 100), (1020, 90), (1130, 120))]
        with patch.dict(gui.state, {'game_start_epoch': 1000, 'trades': trades}):
            bars = gui.build_trade_bars('STK001', 60)
            self.assertEqual([minute for minute, _ in bars], [0, 2])
            self.assertEqual(bars[0][1], {'open': 100, 'high': 110, 'low': 90,
                                          'close': 110, 'volume': 6, 'trades': 3})
            self.assertEqual(gui.build_trade_bars('STK002', 60), [])


class GuiNetworkTests(unittest.TestCase):
    setUp = test_system.NetworkTests.setUp
    tearDown = test_system.NetworkTests.tearDown
    client = test_system.NetworkTests.client

    def test_snapshot_and_public_trades(self):
        """스냅샷, 체결 시간과 계좌 비공개, 잘못된 입력 거절을 확인한다."""
        with self.client() as client:
            client.request('CREATE_ACCOUNT')
            client.request('START_GAME')
            client.request('PLACE_ORDER', {'stock_code': 'STK001', 'side': 'BUY',
                'order_type': 'MARKET', 'quantity': 1})
            snapshot = client.request('GET_SNAPSHOT', {'stock_code': 'STK001'})['data']
            self.assertEqual(snapshot['account']['holdings']['STK001'], 1)
            self.assertIn('timestamp', snapshot['trades'][0])
            self.assertNotIn('buyer', snapshot['trades'][0])
            self.assertNotIn('seller', snapshot['trades'][0])
            for limit in (True, 0, 5001):
                self.assertFalse(client.request('GET_MARKET_TRADES', {'limit': limit})['success'])
            self.assertFalse(client.request('GET_SNAPSHOT', {'stock_code': 'BAD'})['success'])

    def test_network_worker_order_cancel_and_shutdown(self):
        """GUI 작업 스레드의 접속·주문·취소, 업무 오류 이후 조회, 종료를 검증한다."""
        connection = MarketConnection(*self.server.address)
        connection.start()

        def wait_event(kind):
            """제한 시간 안에 지정한 네트워크 이벤트를 반환한다."""
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                event, payload = connection.events.get(timeout=5)
                if event == 'error':
                    self.fail(payload)
                if event == kind:
                    return payload
            self.fail('Missing event: ' + kind)

        try:
            account, status = wait_event('connected')
            self.assertTrue(status['started'])
            connection.place_order({'stock_code': 'STK001', 'side': 'BUY',
                'order_type': 'LIMIT', 'price': 69000, 'quantity': 1})
            order, error = wait_event('order')
            self.assertIsNone(error)
            connection.cancel_order(order['order_id'])
            cancelled, error = wait_event('order')
            self.assertEqual(cancelled['status'], 'CANCELLED')
            connection.place_order({'stock_code': 'STK001', 'side': 'SELL',
                'order_type': 'MARKET', 'quantity': 1})
            result, error = wait_event('order')
            self.assertIsNone(result)
            self.assertIn('INSUFFICIENT_SHARES', error)
            self.assertEqual(wait_event('update')['account']['account_id'], account['account_id'])
        finally:
            connection.close()
            connection.thread.join(timeout=3)
            self.assertFalse(connection.thread.is_alive())
