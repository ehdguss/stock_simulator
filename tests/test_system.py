import json
import socket
import struct
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from client.tcp_client import TradingClient
from common.protocol import receive_message
from market.market import Market
from market.models import MarketError
from market.liquidity_provider import seed_liquidity
from providers.manual import ManualMarketDataProvider
from server.tcp_server import TradingServer

ROOT = Path(__file__).resolve().parents[1]


def new_market():
    """종목 설정 파일을 사용해 테스트마다 독립적인 시장을 생성한다."""
    return Market(ManualMarketDataProvider(ROOT / "config/stocks.json").load_stocks())


class MarketTests(unittest.TestCase):
    def setUp(self):
        """시장과 매수·매도 계좌를 만들고 매도 테스트용 주식을 지급한다."""
        self.market = new_market()
        self.buyer = self.market.create_account()["account_id"]
        self.seller = self.market.create_account()["account_id"]
        self.market.accounts[self.seller].holdings["STK001"] = 100

    def order(self, who, side, qty, price=None, code="STK001"):
        """테스트 입력을 주문 데이터로 구성하여 시장에 직접 제출한다."""
        return self.market.place_order(who, {"stock_code": code, "side": side,
            "quantity": qty, "price": price, "order_type": "LIMIT" if price else "MARKET"})

    def test_configuration_and_no_trade_price(self):
        """종목 로드, 종목별 주문장 분리, 미체결 시 가격 유지를 검증한다."""
        self.assertEqual(len(self.market.stocks), 5)
        self.order(self.buyer, "BUY", 2, 69000)
        self.assertEqual(self.market.stocks["STK001"]["last_price"], 70000)
        self.assertEqual(self.market.books["STK002"].snapshot()["bids"], [])

    def test_partial_fill_price_improvement_and_conservation(self):
        """부분 체결과 예약금 정산, 가격 갱신, 현금·주식 총량 보존을 검증한다."""
        self.order(self.seller, "SELL", 3, 70100)
        before = sum(a.cash for a in self.market.accounts.values())
        order = self.order(self.buyer, "BUY", 5, 70200)
        self.assertEqual(order["filled_quantity"], 3)
        self.assertEqual(order["status"], "PARTIAL")
        self.assertEqual(self.market.accounts[self.buyer].reserved_cash, 140400)
        self.assertEqual(sum(a.cash for a in self.market.accounts.values()), before)
        self.assertEqual(sum(a.holdings.get("STK001", 0) for a in self.market.accounts.values()), 100)
        self.assertEqual(self.market.stocks["STK001"]["last_price"], 70100)
        self.market.cancel_order(self.buyer, order["order_id"])
        self.assertEqual(self.market.accounts[self.buyer].reserved_cash, 0)

    def test_price_and_time_priority(self):
        """유리한 가격의 주문과 같은 가격에서 먼저 접수된 주문의 우선 체결을 검증한다."""
        first = self.order(self.seller, "SELL", 1, 70200)
        second = self.order(self.seller, "SELL", 1, 70100)
        third = self.order(self.seller, "SELL", 1, 70100)
        self.order(self.buyer, "BUY", 1)
        self.assertEqual(self.market.orders[second["order_id"]].status, "FILLED")
        self.assertEqual(self.market.orders[third["order_id"]].status, "OPEN")
        self.assertEqual(self.market.orders[first["order_id"]].status, "OPEN")

    def test_market_affordability_and_remaining_cancellation(self):
        """시장가 매수가 가용 현금 한도 내에서 체결되고 잔량이 취소되는지 검증한다."""
        self.order(self.seller, "SELL", 10, 70100)
        self.market.accounts[self.buyer].cash = 150000
        order = self.order(self.buyer, "BUY", 10)
        self.assertEqual(order["filled_quantity"], 2)
        self.assertEqual(order["status"], "CANCELLED")
        self.assertEqual(self.market.accounts[self.buyer].cash, 9800)

    def test_reservations_and_validation(self):
        """중복 자산 사용 거절, 취소 후 예약 해제, 잘못된 주문 수량 거절을 검증한다."""
        self.order(self.buyer, "BUY", 100, 70000)
        with self.assertRaises(MarketError):
            self.order(self.buyer, "BUY", 100, 70000)
        sell = self.order(self.seller, "SELL", 100, 71000)
        with self.assertRaises(MarketError):
            self.order(self.seller, "SELL", 1)
        self.market.cancel_order(self.seller, sell["order_id"])
        self.assertEqual(self.market.accounts[self.seller].reserved_shares["STK001"], 0)
        for quantity in (0, -1, True, 1.5):
            with self.assertRaises(MarketError):
                self.order(self.buyer, "BUY", quantity, 70000)

    def test_self_trade_and_cancel_permission(self):
        """자기 거래를 방지하고 다른 계좌의 주문 취소를 거절하는지 검증한다."""
        order = self.order(self.seller, "SELL", 1, 70100)
        result = self.order(self.seller, "BUY", 1)
        self.assertEqual(result["filled_quantity"], 0)
        with self.assertRaises(MarketError):
            self.market.cancel_order(self.buyer, order["order_id"])

    def test_market_sell(self):
        """시장가 매도의 부분 체결과 잔량 취소 후 주식 예약 해제를 검증한다."""
        self.order(self.buyer, "BUY", 5, 69900)
        result = self.order(self.seller, "SELL", 7)
        self.assertEqual(result["filled_quantity"], 5)
        self.assertEqual(result["status"], "CANCELLED")
        self.assertEqual(self.market.accounts[self.seller].reserved_shares["STK001"], 0)


class NetworkTests(unittest.TestCase):
    def setUp(self):
        """초기 유동성이 있는 시장을 만들고 테스트용 TCP 서버를 별도 스레드에서 시작한다."""
        self.market = new_market()
        seed_liquidity(self.market)
        self.server = TradingServer(self.market, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever)
        self.thread.start()

    def tearDown(self):
        """테스트 서버와 작업 스레드를 정리하고 접속 대기 스레드의 종료를 확인한다."""
        self.server.close()
        self.thread.join(timeout=3)
        self.assertFalse(self.thread.is_alive())

    def client(self):
        """실행 중인 테스트 서버에 연결된 새 TCP 클라이언트를 반환한다."""
        return TradingClient(*self.server.address)

    def test_buy_sell_and_session_authorization(self):
        """TCP 계좌 생성, 조회, 매수·매도와 다른 계좌 사칭 거절을 검증한다."""
        with self.client() as client:
            self.assertTrue(client.request("CREATE_ACCOUNT")["success"])
            self.assertEqual(len(client.request("LIST_STOCKS")["data"]), 5)
            order = {"stock_code": "STK001", "side": "BUY", "order_type": "MARKET", "quantity": 2}
            self.assertEqual(client.request("PLACE_ORDER", order)["data"]["filled_quantity"], 2)
            order["side"] = "SELL"
            self.assertEqual(client.request("PLACE_ORDER", order)["data"]["filled_quantity"], 2)
            self.assertEqual(len(client.request("GET_TRADES")["data"]), 2)
            order["account_id"] = "liquidity"
            self.assertEqual(client.request("PLACE_ORDER", order)["error"]["code"], "FORBIDDEN")

    def test_concurrent_clients(self):
        """여러 클라이언트의 동시 매수 결과와 합산 거래량을 검증한다."""
        def buy(_):
            """독립 클라이언트로 계좌를 생성하고 시장가 매수 후 체결 수량을 반환한다."""
            with self.client() as client:
                client.request("CREATE_ACCOUNT")
                result = client.request("PLACE_ORDER", {"stock_code": "STK001", "side": "BUY",
                    "order_type": "MARKET", "quantity": 10})
                return result["data"]["filled_quantity"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(buy, range(4))), [10] * 4)
        self.assertEqual(self.market.stocks["STK001"]["volume"], 40)

    def test_same_account_concurrent_queue_prevents_overspending(self):
        """동일 계좌의 동시 주문이 큐에서 처리되어 중복 지출되지 않는지 검증한다."""
        account = self.server.worker.call(self.market.create_account)["account_id"]
        data = {"stock_code": "STK001", "side": "BUY", "order_type": "LIMIT", "quantity": 100, "price": 69000}
        def place(_):
            """공유 계좌의 주문을 작업 큐에 제출하고 승인 여부를 반환한다."""
            try:
                self.server.worker.call(self.market.place_order, account, data)
                return True
            except MarketError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(place, range(2))), [False, True])

    def test_fragmented_frame(self):
        """메시지를 한 바이트씩 전송해 TCP 분할 수신과 요청 ID 응답을 검증한다."""
        with socket.create_connection(self.server.address) as sock:
            payload = json.dumps({"type": "LIST_STOCKS", "request_id": "split", "data": {}}).encode()
            frame = struct.pack("!I", len(payload)) + payload
            for byte in frame:
                sock.sendall(bytes([byte]))
            self.assertEqual(receive_message(sock)["request_id"], "split")

    def test_bad_json_and_size(self):
        """잘못된 JSON과 초과 크기 메시지에 대한 오류 응답 및 연결 종료를 검증한다."""
        for frame in (struct.pack("!I", 1) + b"{", struct.pack("!I", 2000000)):
            with socket.create_connection(self.server.address) as sock:
                sock.sendall(frame)
                self.assertEqual(receive_message(sock)["error"]["code"], "INVALID_MESSAGE")
                self.assertEqual(sock.recv(1), b"")

    def test_disconnect_does_not_stop_server(self):
        """불완전한 메시지 도중 연결이 끊겨도 서버가 다른 요청을 처리하는지 검증한다."""
        sock = socket.create_connection(self.server.address)
        sock.sendall(b"\x00")
        sock.close()
        with self.client() as client:
            self.assertTrue(client.request("LIST_STOCKS")["success"])


if __name__ == "__main__":
    unittest.main()
