from market.models import Account
from market.market import Market


def seed_liquidity(market: Market) -> None:
    """플레이어와 동일한 주문 경로로 실제 보유 자산에 기반한 초기 유동성을 공급한다."""
    holdings = {code: 300 for code in market.stocks}
    cash = sum(max(0, s["initial_price"] - i * s["tick_size"]) * 100
               for s in market.stocks.values() for i in (1, 2, 3))
    market.accounts["liquidity"] = Account("liquidity", cash, holdings)
    for code, stock in market.stocks.items():
        for level in (1, 2, 3):
            for side, sign in (("BUY", -1), ("SELL", 1)):
                price = stock['initial_price'] + sign * level * stock['tick_size']
                if price <= 0:
                    continue
                market.place_order("liquidity", {"stock_code": code, "side": side,
                    "order_type": "LIMIT", "quantity": 100,
                    "price": price})
