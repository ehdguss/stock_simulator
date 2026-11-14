import logging
import socket
import threading
from common.protocol import receive_message, send_message
from market.market import Market
from market.models import MarketError
from server.market_worker import MarketWorker


class TradingServer:
    def __init__(self, market: Market, host: str = "127.0.0.1", port: int = 5000):
        """시장 작업 스레드와 TCP 수신 소켓, 연결 관리 상태를 초기화한다."""
        self.market = market
        self.worker = MarketWorker()
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind((host, port))
        self.socket.listen(32)
        self.socket.settimeout(0.2)
        self.address = self.socket.getsockname()
        self.stopping = threading.Event()
        self.lock = threading.Lock()
        self.connections = set()
        self.handlers = []

    def serve_forever(self) -> None:
        """종료 요청 전까지 접속을 수락하고 클라이언트별 통신 스레드를 시작한다."""
        logging.info("Listening on %s:%s", *self.address)
        while not self.stopping.is_set():
            try:
                connection, _ = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            connection.settimeout(30)
            with self.lock:
                self.connections.add(connection)
            thread = threading.Thread(target=self.handle, args=(connection,), daemon=True)
            self.handlers.append(thread)
            thread.start()

    def dispatch(self, request: dict, account_id: str | None) -> tuple:
        """요청 형식과 세션 권한을 검증하고 해당 시장 기능의 결과와 계좌 ID를 반환한다."""
        kind, data = request.get("type"), request.get("data", {})
        if not isinstance(kind, str) or not isinstance(data, dict):
            raise MarketError("INVALID_REQUEST", "Expected type and data object")
        if "account_id" in data:
            raise MarketError("FORBIDDEN", "Account is selected by server session")
        if kind == "CREATE_ACCOUNT":
            if account_id:
                raise MarketError("ACCOUNT_EXISTS", "Session already has an account")
            result = self.market.create_account()
            return result, result["account_id"]
        if kind == "LIST_STOCKS":
            return [dict(s) for s in self.market.stocks.values()], account_id
        if kind in ("GET_STOCK", "GET_BOOK"):
            code = data.get("stock_code")
            stock = self.market.require_stock(code)
            return (dict(stock) if kind == "GET_STOCK" else self.market.books[code].snapshot()), account_id
        if not account_id:
            raise MarketError("NO_ACCOUNT", "Create an account first")
        if kind == "GET_ACCOUNT":
            result = self.market.account_snapshot(account_id)
        elif kind == "PLACE_ORDER":
            result = self.market.place_order(account_id, data)
        elif kind == "CANCEL_ORDER":
            result = self.market.cancel_order(account_id, data.get("order_id"))
        elif kind == "GET_ORDERS":
            result = [self.market.order_snapshot(o) for o in self.market.orders.values()
                      if o.account_id == account_id]
        elif kind == "GET_TRADES":
            result = [dict(t) for t in self.market.trades
                      if account_id in (t["buyer"], t["seller"])]
        else:
            raise MarketError("UNKNOWN_REQUEST", "Unknown request type")
        return result, account_id

    def handle(self, connection: socket.socket) -> None:
        """한 연결의 요청을 수신하고 세션 계좌를 유지하며 처리 결과나 오류를 전송한다."""
        account_id = None
        try:
            while not self.stopping.is_set():
                request_id = None
                try:
                    request = receive_message(connection)
                    request_id = request.get("request_id")
                    if not isinstance(request_id, str) or not request_id:
                        raise MarketError("INVALID_REQUEST", "request_id must be a nonempty string")
                    result, account_id = self.worker.call(self.dispatch, request, account_id)
                    response = {"type": "RESULT", "request_id": request_id,
                                "success": True, "data": result}
                except MarketError as error:
                    response = self.error(request_id, error.code, str(error))
                except (ValueError, UnicodeError) as error:
                    send_message(connection, self.error(request_id, "INVALID_MESSAGE", str(error)))
                    break  # 메시지 경계가 손상되었을 수 있으므로 연결을 재사용하지 않는다.
                except (EOFError, OSError):
                    break
                except Exception:
                    logging.exception("Request failed")
                    response = self.error(request_id, "INTERNAL_ERROR", "Internal server error")
                send_message(connection, response)
        except OSError:
            pass
        finally:
            with self.lock:
                self.connections.discard(connection)
            connection.close()

    @staticmethod
    def error(request_id, code: str, message: str) -> dict:
        """요청 ID, 오류 코드, 설명을 포함한 공통 오류 응답을 생성한다."""
        return {"type": "ERROR", "request_id": request_id, "success": False,
                "error": {"code": code, "message": message}}

    def close(self) -> None:
        """접속 대기와 클라이언트 통신을 종료하고 시장 작업 스레드를 정리한다."""
        self.stopping.set()
        self.socket.close()
        with self.lock:
            for connection in self.connections:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        for thread in self.handlers:
            thread.join(timeout=5)
        self.worker.close()
