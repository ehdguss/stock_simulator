"""Bot 전략, 자산 보존, 수명 주기와 실제 TCP 연동 검증."""
import json
from pathlib import Path
from random import Random
import threading
import time
import unittest
from unittest.mock import patch
from bots.manager import BotManager
from bots.strategies import TrendStrategy, ValueStrategy
from client.tcp_client import TradingClient
from market.models import MarketError
from server.tcp_server import TradingServer
from tests.test_system import new_market

ROOT = Path(__file__).resolve().parents[1]


def configured_manager(market):
    """실제 서버 설정으로 테스트용 Bot 관리자를 생성한다."""
    settings = json.loads((ROOT / 'config/bots.json').read_text(encoding='utf-8'))
    return BotManager(market, settings)


class BotTests(unittest.TestCase):
    def setUp(self):
        """각 테스트마다 독립 시장과 Bot 관리자를 준비한다."""
        self.market = new_market()
        self.manager = configured_manager(self.market)

    def test_defaults_start_once_and_wait_for_game(self):
        """중복 시작이 Bot과 자산을 추가하지 않고 시작 전 거래가 없는지 확인한다."""
        self.manager.start_defaults()
        self.assertEqual(len(self.manager.bots), len(self.manager.defaults))
        self.manager.tick()
        self.assertFalse(self.market.orders)
        self.manager.start_defaults()
        self.assertEqual(len(self.manager.bots), len(self.manager.defaults))
        self.market.start_game()
        self.manager.tick()
        self.assertGreater(len(self.market.trades), 0)
        self.assertTrue(all(b.cycles == 1 for b in self.manager.bots.values()))

    def test_repeated_trading_conserves_assets_and_valid_prices(self):
        """여러 전략의 반복 거래가 현금·주식 총량과 예약 자산 한도를 지키는지 확인한다."""
        self.manager.start_defaults()
        self.market.start_game()
        cash = sum(a.cash for a in self.market.accounts.values())
        shares = {c: sum(a.holdings.get(c, 0) for a in self.market.accounts.values())
                  for c in self.market.stocks}
        for _ in range(100):
            for bot in self.manager.bots.values():
                bot.next_run = 0
            self.manager.tick()
        self.assertGreater(len(self.market.trades), 10)
        self.assertEqual(sum(a.cash for a in self.market.accounts.values()), cash)
        for code, total in shares.items():
            self.assertEqual(sum(a.holdings.get(code, 0) for a in self.market.accounts.values()), total)
        for account in self.market.accounts.values():
            self.assertGreaterEqual(account.cash, account.reserved_cash)
            self.assertGreaterEqual(account.reserved_cash, 0)
            for code, reserved in account.reserved_shares.items():
                self.assertGreaterEqual(reserved, 0)
                self.assertLessEqual(reserved, account.holdings.get(code, 0))
        for trade in self.market.trades:
            self.assertNotEqual(trade['buyer'], trade['seller'])
            self.assertEqual(trade['price'] % self.market.stocks[trade['stock_code']]['tick_size'], 0)

    def test_market_maker_replenish_stop_and_resume(self):
        """호가 소진 후 보충, 중지 예약 해제, 재개 시 자산 재지급 방지를 확인한다."""
        result = self.manager.add({'strategy': 'MARKET_MAKER', 'quantity': 20})
        bot = self.manager.bots[result['bot_id']]
        user = self.market.create_account()['account_id']
        self.market.start_game()
        self.manager.tick()
        self.market.place_order(user, {'stock_code': 'STK001', 'side': 'BUY',
            'order_type': 'MARKET', 'quantity': 20})
        self.assertFalse(self.market.books['STK001'].snapshot()['asks'])
        bot.next_run = 0
        self.manager.tick()
        self.assertTrue(self.market.books['STK001'].snapshot()['asks'])
        account = self.market.accounts[bot.bot_id]
        self.manager.set_active(bot.bot_id, False)
        self.assertEqual(account.reserved_cash, 0)
        self.assertTrue(all(v == 0 for v in account.reserved_shares.values()))
        self.assertTrue(all(not book.orders for book in self.market.books.values()))
        cash, holdings = account.cash, dict(account.holdings)
        self.manager.set_active(bot.bot_id, True)
        self.assertEqual(account.cash, cash)
        self.assertEqual(account.holdings, holdings)

    def test_invalid_configuration_and_limits(self):
        """잘못된 요청과 등록 수 제한을 계좌 생성 전에 거절하는지 확인한다."""
        for spec in ({'strategy': 'NOPE'}, {'strategy': []}, {'interval': True},
                     {'interval': float('nan')}, {'interval': 0.1}, {'quantity': 0},
                     {'quantity': True}, {'interval': 10 ** 500}, {'initial_cash': 999999999}):
            with self.assertRaises(MarketError):
                self.manager.add(spec)
        self.assertFalse(self.market.accounts)
        manager = BotManager(self.market, {'max_bots': 1})
        bot = manager.add({})
        with self.assertRaises(MarketError):
            manager.add({})
        with self.assertRaises(MarketError):
            manager.set_active(bot['bot_id'], 'false')

    def test_expiry_cancels_orders_and_rejects_resume(self):
        """게임 종료 시 Bot 주문이 해제되고 재개·추가를 거절하는지 확인한다."""
        self.manager.add({'strategy': 'MARKET_MAKER'})
        self.market.start_game()
        self.manager.tick()
        self.market.game_deadline = time.monotonic() - 1
        before = len(self.market.orders)
        self.manager.tick()
        self.assertEqual(len(self.market.orders), before)
        self.assertTrue(all(not b.active for b in self.manager.bots.values()))
        self.assertTrue(all(not book.orders for book in self.market.books.values()))
        with self.assertRaises(MarketError):
            self.manager.set_active('bot-1', True)
        with self.assertRaises(MarketError):
            self.manager.add({})

    def test_strategy_directions(self):
        """추세와 기준 가치에 따른 방향을 무작위 가격 변경 없이 확인한다."""
        bot_id = self.manager.add({})['bot_id']
        context = self.manager.context(self.manager.bots[bot_id])
        stock = context['stocks'][0]
        context['stocks'] = [stock]
        context['history'][stock['code']] = [69000, 70000]
        trend = TrendStrategy().decide(context, Random(1), 5)
        self.assertEqual(trend[0]['side'], 'BUY')
        context['history'][stock['code']] = [71000, 70000]
        self.assertEqual(TrendStrategy().decide(context, Random(1), 5)[0]['side'], 'SELL')
        self.assertEqual(ValueStrategy().decide(context, Random(1), 5)[0]['side'], 'BUY')
        stock['reference_value'] = 60000
        self.assertEqual(ValueStrategy().decide(context, Random(1), 5)[0]['side'], 'SELL')


class BotNetworkTests(unittest.TestCase):
    def test_defaults_shared_control_and_shutdown(self):
        """실제 TCP 두 연결이 기본 Bot 상태·체결을 공유하고 서버 종료 시 스케줄러가 끝나는지 확인한다."""
        market = new_market()
        settings = json.loads((ROOT / 'config/bots.json').read_text(encoding='utf-8'))
        server = TradingServer(market, port=0, bot_settings=settings)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            with TradingClient(*server.address) as first, TradingClient(*server.address) as second:
                first.request('CREATE_ACCOUNT')
                second.request('CREATE_ACCOUNT')
                first.request('START_GAME')
                second.request('START_GAME')
                self.assertEqual(len(second.request('LIST_BOTS')['data']), len(settings['defaults']))
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    snapshot = first.request('GET_SNAPSHOT')['data']
                    if snapshot['trades']:
                        break
                    time.sleep(0.05)
                self.assertTrue(snapshot['trades'])
                self.assertEqual(len(snapshot['bots']), len(settings['defaults']))
                self.assertFalse(first.request('ADD_BOT', {'strategy': 'INVALID'})['success'])
                self.assertTrue(second.request('STOP_ALL_BOTS')['success'])
                self.assertTrue(all(not b['active'] for b in first.request('LIST_BOTS')['data']))
                self.assertTrue(first.request('SET_BOT_ACTIVE', {'bot_id': 'bot-1', 'active': True})['success'])
                first.request('STOP_ALL_BOTS')
                first.request('PLACE_ORDER', {'stock_code': 'STK001', 'side': 'BUY',
                    'order_type': 'LIMIT', 'price': 100, 'quantity': 1})
                self.assertTrue(first.request('GET_ACCOUNT')['success'])
        finally:
            server.close()
            thread.join(timeout=3)
        self.assertFalse(server.bot_runner.thread.is_alive())
        self.assertFalse(server.worker.thread.is_alive())
