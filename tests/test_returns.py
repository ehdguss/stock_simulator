"""평균 매입 원가, 실현·평가 손익과 총자산 수익률 검증."""
from fractions import Fraction
import json
import unittest
from tests.test_system import new_market


class ReturnTests(unittest.TestCase):
    def test_weighted_cost_partial_sale_and_total_return(self):
        """다른 가격 매수와 부분 매도 시 이동평균 원가 및 전체 손익을 검증한다."""
        market = new_market()
        buyer, seller, other = [market.create_account()['account_id'] for _ in range(3)]
        market.accounts[seller].holdings['STK001'] = 100

        def order(account, side, qty, price=None):
            """검증용 지정가 또는 시장가 주문을 제출한다."""
            return market.place_order(account, {'stock_code': 'STK001', 'side': side,
                'quantity': qty, 'price': price, 'order_type': 'MARKET' if price is None else 'LIMIT'})

        order(seller, 'SELL', 2, 70100)
        order(seller, 'SELL', 1, 70300)
        order(buyer, 'BUY', 3)
        self.assertEqual(market.accounts[buyer].cost_basis['STK001'], 210500)
        order(other, 'BUY', 1, 70200)
        order(buyer, 'SELL', 1)
        account = market.account_snapshot(buyer)
        self.assertEqual(market.accounts[buyer].cost_basis['STK001'], Fraction(421000, 3))
        self.assertAlmostEqual(account['positions']['STK001']['average_price'], 210500 / 3)
        self.assertAlmostEqual(account['realized_profit'], 100 / 3)
        self.assertEqual(account['total_profit'], 100)
        self.assertAlmostEqual(account['return_percent'], 0.001)
        json.dumps(account)

    def test_close_and_rebuy_resets_position_cost(self):
        """전량 매도 후 재매수 원가가 과거 원가와 섞이지 않는지 확인한다."""
        market = new_market()
        seller, buyer = [market.create_account()['account_id'] for _ in range(2)]
        market.accounts[seller].holdings['STK001'] = 10
        def trade(side, price):
            """양측 계좌의 교차 주문으로 1주를 체결한다."""
            maker, taker = (seller, buyer) if side == 'BUY' else (buyer, seller)
            market.place_order(maker, {'stock_code': 'STK001', 'side': 'SELL',
                'order_type': 'LIMIT', 'price': price, 'quantity': 1})
            market.place_order(taker, {'stock_code': 'STK001', 'side': 'BUY',
                'order_type': 'MARKET', 'quantity': 1})
        trade('BUY', 70000)
        trade('SELL', 71000)
        self.assertNotIn('STK001', market.account_snapshot(buyer)['positions'])
        trade('BUY', 65000)
        account = market.account_snapshot(buyer)
        self.assertEqual(account['positions']['STK001']['average_price'], 65000)
        self.assertEqual(account['positions']['STK001']['return_percent'], 0)
        self.assertEqual(account['total_profit'], 1000)

    def test_reserved_assets_do_not_change_return(self):
        """미체결 주문 예약과 취소가 원금·수익률을 변경하지 않는지 확인한다."""
        market = new_market()
        user = market.create_account()['account_id']
        order = market.place_order(user, {'stock_code': 'STK001', 'side': 'BUY',
            'order_type': 'LIMIT', 'price': 69000, 'quantity': 10})
        self.assertEqual(market.account_snapshot(user)['return_percent'], 0)
        market.cancel_order(user, order['order_id'])
        self.assertEqual(market.account_snapshot(user)['return_percent'], 0)
