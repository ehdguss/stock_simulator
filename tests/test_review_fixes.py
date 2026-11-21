"""코드 검토에서 수정한 종료·입력·응답·게임 번호 처리의 회귀 테스트."""
import socket
import struct
import time
import unittest
from unittest.mock import patch
from unittest.mock import MagicMock
from contextlib import redirect_stdout
import io
from client.gui_connection import MarketConnection
from common.protocol import receive_message, send_message
from market.liquidity_provider import seed_liquidity
from market.market import Market
from server.market_worker import MarketWorker
from tests import test_system


class WorkerReviewTests(unittest.TestCase):
    def test_console_rejects_extra_order_arguments(self):
        """추가 인자를 잘못 입력한 지정가 주문이 시장가로 바뀌어 전송되지 않도록 한다."""
        from client import main
        client = MagicMock()
        client.__enter__.return_value = client
        client.request.return_value = {'success': True, 'data': {}}
        with patch('sys.argv', ['client']), patch('builtins.input', side_effect=[
            'buy STK001 1 70000 extra', 'botadd RANDOM 1 5 extra', 'quit']), \
                patch('client.main.TradingClient', return_value=client), redirect_stdout(io.StringIO()):
            main.main()
        client.request.assert_called_once_with('CREATE_ACCOUNT')

    def test_close_twice_and_reject_late_work(self):
        """작업 스레드의 중첩 호출과 중복 종료가 교착 없이 처리되는지 확인한다."""
        worker = MarketWorker()
        self.assertEqual(worker.call(worker.call, lambda: 7), 7)
        worker.close()
        worker.close()
        with self.assertRaises(RuntimeError):
            worker.call(lambda: None)

    def test_invalid_stock_settings(self):
        """누락·중복·비유한 수·호가 단위 오류를 초기화 단계에서 거절한다."""
        stock = dict(next(iter(test_system.new_market().stocks.values())))
        for stocks in ([], [{}], [stock, stock], [dict(stock, volatility=float('nan'))],
                       [dict(stock, volatility=True)], [dict(stock, reference_value=0)],
                       [dict(stock, initial_price=70001)]):
            with self.subTest(stocks=stocks), self.assertRaises(ValueError):
                Market(stocks)

    def test_low_price_liquidity_skips_nonpositive_bids(self):
        """낮은 초기 가격에서도 0원 이하의 초기 매수 호가를 제출하지 않는다."""
        stock = dict(next(iter(test_system.new_market().stocks.values())), initial_price=100)
        market = Market([stock])
        seed_liquidity(market)
        self.assertEqual(market.books['STK001'].snapshot()['bids'], [])
        self.assertEqual(len(market.books['STK001'].snapshot()['asks']), 3)


class NetworkReviewTests(unittest.TestCase):
    setUp = test_system.NetworkTests.setUp
    tearDown = test_system.NetworkTests.tearDown
    client = test_system.NetworkTests.client

    def test_response_size_error_preserves_connection(self):
        """응답이 너무 크면 작은 오류로 대체하고 같은 연결에서 후속 요청을 처리한다."""
        with self.client() as client:
            client.request('CREATE_ACCOUNT')
            with patch('common.protocol.MAX_MESSAGE_SIZE', 256):
                response = client.request('LIST_STOCKS')
                self.assertEqual(response['error']['code'], 'RESPONSE_TOO_LARGE')
                self.assertTrue(client.request('GET_ORDERS')['success'])

    def test_invalid_json_number_and_game_id(self):
        """JSON 비표준 숫자와 bool 게임 번호를 거절한다."""
        with socket.create_connection(self.server.address) as sock:
            payload = b'{"type":"LIST_STOCKS","request_id":"bad","data":NaN}'
            sock.sendall(struct.pack('!I', len(payload)) + payload)
            self.assertEqual(receive_message(sock)['error']['code'], 'INVALID_MESSAGE')
        with socket.create_connection(self.server.address) as sock:
            send_message(sock, {'type': 'CREATE_ACCOUNT', 'request_id': 'create', 'data': {}})
            receive_message(sock)
            send_message(sock, {'type': 'START_GAME', 'request_id': 'bad-id', 'game_id': True, 'data': {}})
            self.assertEqual(receive_message(sock)['error']['code'], 'GAME_CHANGED')
        with socket.create_connection(self.server.address) as sock:
            send_message(sock, {'type': 'LIST_STOCKS', 'request_id': 'x' * 1000, 'data': {}})
            response = receive_message(sock)
            self.assertEqual(response['error']['code'], 'INVALID_REQUEST')
            self.assertIsNone(response['request_id'])

    def test_finished_handlers_are_removed_and_close_is_idempotent(self):
        """종료한 통신 스레드를 보관하지 않고 서버 중복 종료도 안전한지 확인한다."""
        with self.client() as client:
            client.request('LIST_STOCKS')
        deadline = time.monotonic() + 2
        while self.server.handlers and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(self.server.handlers)
        self.server.close()
        self.server.close()

    def test_gui_command_keeps_original_game_id(self):
        """새 스냅샷을 조회한 뒤에도 이전 화면에서 만든 변경 명령의 게임 번호를 보존한다."""
        connection = MarketConnection(*self.server.address)
        connection.start()
        try:
            while True:
                event, payload = connection.events.get(timeout=5)
                if event == 'connected':
                    break
                self.assertNotEqual(event, 'error')
            with self.client() as other:
                other.request('CREATE_ACCOUNT')
                other.request('END_GAME')
                other.request('NEW_GAME', {'game_id': 1})
            connection.commands.put(('SELECT_STOCK', 'STK001'))
            while True:
                event, payload = connection.events.get(timeout=5)
                if event == 'update' and payload['game_status']['game_id'] == 2:
                    break
                self.assertNotEqual(event, 'error')
            connection.manage_bot('ADD_BOT', {}, game_id=1)
            while True:
                event, payload = connection.events.get(timeout=5)
                if event == 'bot':
                    self.assertIsNone(payload[0])
                    self.assertIn('GAME_CHANGED', payload[1])
                    break
                self.assertNotEqual(event, 'error')
        finally:
            connection.close()
            connection.thread.join(timeout=3)
