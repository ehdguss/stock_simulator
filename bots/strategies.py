"""체결가를 직접 바꾸지 않는 네 가지 규칙 기반 투자 전략."""
from random import Random
from bots.base import BotStrategy, limit_order


class MarketMakerStrategy(BotStrategy):
    def decide(self, snapshot: dict, rng: Random, quantity: int) -> list[dict]:
        """각 종목 최근가 양쪽에 유한한 매수·매도 호가를 재공급한다."""
        orders = []
        for stock in snapshot['stocks']:
            tick, price = stock['tick_size'], stock['last_price']
            # 목표 변동성이 큰 종목에는 더 넓은 스프레드를 사용한다.
            spread = max(tick, min(3 * tick, int(price * stock['volatility'] / 10)))
            for side, sign in (('BUY', -1), ('SELL', 1)):
                orders.append(limit_order(stock, side, price + sign * spread, quantity))
        return orders


class RandomStrategy(BotStrategy):
    def decide(self, snapshot: dict, rng: Random, quantity: int) -> list[dict]:
        """종목과 방향을 선택해 최우선 호가 또는 최근가 주변으로 주문한다."""
        stock = rng.choice(snapshot['stocks'])
        side = rng.choice(('BUY', 'SELL'))
        book = snapshot['books'][stock['code']]
        levels = book['asks'] if side == 'BUY' else book['bids']
        ticks = max(1, min(5, round(stock['last_price'] * stock['volatility'] / stock['tick_size'])))
        price = (levels[0]['price'] if levels and rng.random() < 0.7 else
                 stock['last_price'] + rng.randint(-ticks, ticks) * stock['tick_size'])
        return [limit_order(stock, side, price, rng.randint(1, quantity))]


class TrendStrategy(BotStrategy):
    def decide(self, snapshot: dict, rng: Random, quantity: int) -> list[dict]:
        """최근 체결가가 이전 체결 평균보다 높으면 매수, 낮으면 매도한다."""
        candidates = [s for s in snapshot['stocks'] if len(snapshot['history'][s['code']]) >= 2]
        if not candidates:
            return []
        stock = rng.choice(candidates)
        prices = snapshot['history'][stock['code']]
        average = sum(prices[:-1]) / len(prices[:-1])
        if prices[-1] == average:
            return []
        side = 'BUY' if prices[-1] > average else 'SELL'
        book = snapshot['books'][stock['code']]
        levels = book['asks'] if side == 'BUY' else book['bids']
        price = levels[0]['price'] if levels else stock['last_price']
        return [limit_order(stock, side, price, quantity)]


class ValueStrategy(BotStrategy):
    def decide(self, snapshot: dict, rng: Random, quantity: int) -> list[dict]:
        """기준 가치와 현재가 차이가 1% 이상인 종목을 가치 방향으로 거래한다."""
        candidates = [s for s in snapshot['stocks']
                      if abs(s['reference_value'] - s['last_price']) / s['reference_value'] >= 0.01]
        if not candidates:
            return []
        stock = rng.choice(candidates)
        side = 'BUY' if stock['last_price'] < stock['reference_value'] else 'SELL'
        book = snapshot['books'][stock['code']]
        levels = book['asks'] if side == 'BUY' else book['bids']
        # 기준 가치보다 불리한 가격에는 추격하지 않는다.
        price = (min(levels[0]['price'], stock['reference_value']) if side == 'BUY' else
                 max(levels[0]['price'], stock['reference_value'])) if levels else stock['reference_value']
        return [limit_order(stock, side, price, quantity)]


STRATEGIES = {'MARKET_MAKER': MarketMakerStrategy, 'RANDOM': RandomStrategy,
              'TREND': TrendStrategy, 'VALUE': ValueStrategy}
