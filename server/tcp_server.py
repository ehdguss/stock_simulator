import logging
import socket
import threading
from common.protocol import receive_message, send_message
from market.market import Market
from market.models import MarketError
from server.market_worker import MarketWorker
from bots.manager import BotManager
from bots.runner import BotRunner
from market.liquidity_provider import seed_liquidity


class TradingServer:
    def __init__(self, market: Market, host: str = "127.0.0.1", port: int = 5000,
                 bot_settings: dict | None = None):
        """시장 작업 스레드와 TCP 수신 소켓, 연결 관리 상태를 초기화한다."""
        self.market = market
        self.bots = BotManager(market, bot_settings)
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self.socket.bind((host, port))
            self.socket.listen(32)
        except OSError:
            self.socket.close()
            raise
        self.socket.settimeout(0.2)
        self.address = self.socket.getsockname()
        self.stopping = threading.Event()
        self.lock = threading.Lock()
        self.connections = set()
        self.handlers = set()
        self.close_lock = threading.Lock()
        self.closed = False
        self.player_accounts = set()
        self.worker = MarketWorker()
        self.bot_runner = BotRunner(self.worker, self.bots)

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
                if self.stopping.is_set():
                    connection.close()
                    break
                self.connections.add(connection)
                thread = threading.Thread(target=self.handle, args=(connection,), daemon=True)
                self.handlers.add(thread)
                thread.start()

    def dispatch(self, request: dict, account_id: str | None) -> tuple:
        """요청 형식과 세션 권한을 검증하고 해당 시장 기능의 결과와 계좌 ID를 반환한다."""
        kind, data = request.get("type"), request.get("data", {})
        if not isinstance(kind, str) or not isinstance(data, dict):
            raise MarketError("INVALID_REQUEST", "Expected type and data object")
        if "account_id" in data:
            raise MarketError("FORBIDDEN", "Account is selected by server session")
        mutations = {'PLACE_ORDER', 'CANCEL_ORDER', 'START_GAME', 'PAUSE_GAME', 'RESUME_GAME',
                     'END_GAME', 'ADD_BOT', 'SET_BOT_ACTIVE', 'STOP_ALL_BOTS'}
        if kind in mutations and 'game_id' in request:
            game_id = request['game_id']
            if type(game_id) is not int or game_id != self.market.game_id:
                raise MarketError('GAME_CHANGED', 'A new game has started; refresh the current state first')
        if kind == "CREATE_ACCOUNT":
            if account_id:
                raise MarketError("ACCOUNT_EXISTS", "Session already has an account")
            result = self.market.create_account()
            self.player_accounts.add(result['account_id'])
            return result, result["account_id"]
        if kind == "LIST_STOCKS":
            return [dict(s) for s in self.market.stocks.values()], account_id
        if kind == "GET_GAME_STATUS":
            return self.market.game_status(), account_id
        if kind == "GET_MARKET_TRADES":
            return self.market.public_trades(data.get("limit", 500)), account_id
        if kind in ("GET_STOCK", "GET_BOOK"):
            code = data.get("stock_code")
            stock = self.market.require_stock(code)
            return (dict(stock) if kind == "GET_STOCK" else self.market.books[code].snapshot()), account_id
        if not account_id:
            raise MarketError("NO_ACCOUNT", "Create an account first")
        if kind == "GET_ACCOUNT":
            result = self.market.account_snapshot(account_id)
        elif kind == "START_GAME":
            result = self.market.start_game()
            if not result['ended']:
                self.bots.start_defaults()
        elif kind == "GET_SNAPSHOT":
            result = self.market.snapshot(account_id, data.get("stock_code"))
            if result['game_status']['ended']:
                self.bots.stop_all('게임 종료')
            result['bots'] = self.bots.list_bots()
        elif kind == 'PAUSE_GAME':
            result = self.market.pause_game()
        elif kind == 'RESUME_GAME':
            result = self.market.resume_game()
        elif kind == 'END_GAME':
            result = self.market.end_game()
            self.bots.stop_all('게임 종료')
        elif kind == 'NEW_GAME':
            expected = data.get('game_id')
            if type(expected) is not int or expected != self.market.game_id:
                raise MarketError('GAME_CHANGED', 'Game has changed; refresh before starting a new game')
            if not self.market.game_status()['ended']:
                raise MarketError('GAME_NOT_ENDED', 'End the current game first')
            self.bots.stop_all('새 게임 초기화')
            self.market.reset_game(self.player_accounts)
            self.bots.reset()
            seed_liquidity(self.market)
            result = self.market.start_game()
            self.bots.start_defaults()
        elif kind == "LIST_BOTS":
            result = self.bots.list_bots()
        elif kind == "ADD_BOT":
            if self.market.game_status()['ended']:
                raise MarketError('GAME_FINISHED', 'Game time has ended')
            result = self.bots.add(data)
        elif kind == "SET_BOT_ACTIVE":
            result = self.bots.set_active(data.get('bot_id'), data.get('active'))
        elif kind == "STOP_ALL_BOTS":
            result = self.bots.stop_all('사용자 전체 중지')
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
                    if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
                        request_id = None
                        raise MarketError("INVALID_REQUEST", "request_id must be a string of 1 to 128 characters")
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
                try:
                    send_message(connection, response)
                except ValueError:
                    # 전송 전에 크기를 검사하므로 작은 오류 응답으로 대체해 연결을 유지한다.
                    send_message(connection, self.error(request_id, 'RESPONSE_TOO_LARGE',
                                 'Response exceeds message limit'))
        except OSError:
            pass
        finally:
            if account_id is not None:
                self.worker.call(self.player_accounts.discard, account_id)
            with self.lock:
                self.connections.discard(connection)
                self.handlers.discard(threading.current_thread())
            connection.close()

    @staticmethod
    def error(request_id, code: str, message: str) -> dict:
        """요청 ID, 오류 코드, 설명을 포함한 공통 오류 응답을 생성한다."""
        return {"type": "ERROR", "request_id": request_id, "success": False,
                "error": {"code": code, "message": message}}

    def close(self) -> None:
        """접속 대기와 클라이언트 통신을 종료하고 시장 작업 스레드를 정리한다."""
        with self.close_lock:
            if self.closed:
                return
            self.closed = True
            self.stopping.set()
            self.socket.close()
            with self.lock:
                handlers = list(self.handlers)
                for connection in self.connections:
                    try:
                        connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
            for thread in handlers:
                thread.join()
            self.bot_runner.close()
            self.worker.call(self.bots.stop_all)
            self.worker.close()
