import logging
import socket
import threading
import time
import secrets
import sqlite3
from pathlib import Path
from server.results import Results
from uuid import uuid4
from server.rooms import Room
from common.protocol import receive_message, send_message
from market.market import Market
from market.models import MarketError
from server.market_worker import MarketWorker
from bots.manager import BotManager
from bots.runner import BotRunner
from market.liquidity_provider import seed_liquidity


class TradingServer:
    def __init__(self, market: Market, host: str = "127.0.0.1", port: int = 5000,
                 bot_settings: dict | None = None, results_path: Path | None = None):
        """시장 작업 스레드와 TCP 수신 소켓, 연결 관리 상태를 초기화한다."""
        self.market = market
        self.bots = BotManager(market, bot_settings)
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        address_option = getattr(socket, 'SO_EXCLUSIVEADDRUSE', socket.SO_REUSEADDR)
        self.socket.setsockopt(socket.SOL_SOCKET, address_option, 1)
        try:
            self.socket.bind((host, port))
            self.socket.listen(32)
            self.results = Results(results_path) if results_path is not None else None
        except (OSError, sqlite3.Error):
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
        self.default_room = Room("default", market, self.bots)
        self.player_accounts = self.default_room.connected
        self.rooms = {}
        self.session_rooms = {}
        self.worker = MarketWorker()
        self.bot_runner = BotRunner(self.worker, self)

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

    def room_status(self, room: Room, account_id: str | None) -> dict:
        """방 코드와 방장, 참가자의 접속 상태를 반환한다."""
        return {'room_id': room.code, 'is_host': room is self.default_room or room.host == account_id,
                'members': [{'nickname': name, 'is_host': key == room.host, 'connected': key in room.connected}
                            for key, name in room.members.items() if key in room.connected or key in room.reconnect_until]}

    def enter_room(self, kind: str, data: dict) -> tuple:
        """새 방을 만들거나 대기 중인 방에 참가한다."""
        name = data.get('nickname')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 24 or not name.strip().isprintable():
            raise MarketError('INVALID_NICKNAME', 'Enter a nickname of 1 to 24 characters')
        name = name.strip()
        if kind == 'CREATE_ROOM':
            if len(self.rooms) >= 32:
                raise MarketError('ROOM_LIMIT', 'Too many rooms')
            code = uuid4().hex[:8].upper()
            while code in self.rooms:
                code = uuid4().hex[:8].upper()
            market = Market(list(self.market.stocks.values()), self.market.initial_cash)
            market.game_duration_seconds = self.market.game_duration_seconds
            seed_liquidity(market)
            room = Room(code, market, BotManager(market, self.bots.settings))
            self.rooms[code] = room
        else:
            code = data.get('room_id')
            room = self.rooms.get(code.strip().upper()) if isinstance(code, str) else None
            if room is None:
                raise MarketError('ROOM_NOT_FOUND', 'Check the room code')
            if room.market.game_status()['started']:
                raise MarketError('ROOM_STARTED', 'Join before the game starts')
            if len(room.connected) + len(room.reconnect_until) >= 16:
                raise MarketError('ROOM_FULL', 'The room is full')
            if name.casefold() in {value.casefold() for value in room.members.values()}:
                raise MarketError('NICKNAME_TAKEN', 'Choose another nickname')
        local_id = room.market.create_account()['account_id']
        account_id = f'{room.code}:{local_id}'
        account = room.market.accounts.pop(local_id)
        account.account_id = account_id
        room.market.accounts[account_id] = account
        room.members[account_id] = name
        room.connected.add(account_id)
        self.session_rooms[account_id] = room
        status = room.market.game_status()
        status.update(self.room_status(room, account_id))
        token = secrets.token_urlsafe(32)
        room.tokens[token] = account_id
        return {'account': room.market.account_snapshot(account_id), 'game_status': status,
                'recovery_token': token}, account_id

    def leave_room(self, account_id: str | None) -> None:
        """참가자의 복구 권한과 미체결 주문을 정리한다."""
        room = self.session_rooms.pop(account_id, self.default_room)
        room.connected.discard(account_id)
        room.reconnect_until.pop(account_id, None)
        room.tokens = {token: key for token, key in room.tokens.items() if key != account_id}
        if room is self.default_room:
            return
        status = room.market.game_status()
        if status['started'] and not status['ended'] and not room.connected and not room.reconnect_until:
            room.market.end_game()
            room.market.game_end_reason = 'ROOM_EMPTY'
        if room.market.game_status()['ended']:
            room.bots.stop_all('게임 종료')
            self.save_result(room)
        for order in list(room.market.orders.values()):
            if order.account_id == account_id and order.status in ('OPEN', 'PARTIAL'):
                room.market.cancel_order(account_id, order.order_id)
        if not room.market.game_status()['started']:
            room.members.pop(account_id, None)
            room.market.accounts.pop(account_id, None)
        if (not room.connected and not room.reconnect_until
                and (room.ended_at is None or room.result_saved or self.results is None)):
            room.bots.stop_all()
            del self.rooms[room.code]

    def disconnect(self, account_id: str) -> None:
        """연결이 끊긴 참가자에게 60초의 계좌 복구 시간을 부여한다."""
        room = self.session_rooms.get(account_id)
        if room is None:
            self.leave_room(account_id)
            return
        room.connected.discard(account_id)
        room.reconnect_until[account_id] = time.monotonic() + 60

    def reconnect(self, data: dict) -> tuple:
        """유효한 복구 토큰으로 기존 계좌를 다시 연결한다."""
        code, token = data.get('room_id'), data.get('recovery_token')
        room = self.rooms.get(code) if isinstance(code, str) else None
        account_id = room.tokens.get(token) if room and isinstance(token, str) else None
        if account_id and account_id in room.connected:
            raise MarketError('ACCOUNT_ACTIVE', 'Wait for the previous connection to close')
        if not account_id or room.reconnect_until.get(account_id, 0) <= time.monotonic():
            raise MarketError('RECOVERY_EXPIRED', 'Room recovery is unavailable')
        del room.reconnect_until[account_id]
        room.connected.add(account_id)
        status = {**room.market.game_status(), **self.room_status(room, account_id)}
        return {'account': room.market.account_snapshot(account_id), 'game_status': status,
                'recovery_token': token}, account_id

    def save_result(self, room: Room, *, required: bool = False) -> None:
        """확정 순위를 저장하고 실패 시 재시도할 수 있도록 유지한다."""
        rows = room.ranking()
        if room.ended_at is None:
            room.result_id, room.ended_at = uuid4().hex, time.time()
        if self.results is None or room.result_saved:
            return
        try:
            self.results.save((room.result_id, room.code, room.market.game_started_at,
                               room.ended_at, room.market.game_end_reason), rows)
        except sqlite3.Error as error:
            if required:
                raise MarketError('RESULT_SAVE_FAILED', 'Game result could not be saved') from error
            logging.exception('Could not save game result for %s', room.code)
        else:
            room.result_saved = True

    def tick(self) -> None:
        """방별 Bot 실행, 결과 저장, 복구 기한 만료를 처리한다."""
        for room in (self.default_room, *self.rooms.values()):
            room.bots.tick()
            needs_save = room.ended_at is None or (self.results is not None and not room.result_saved)
            if room.market.game_status()['ended'] and needs_save:
                self.save_result(room)
            for key, deadline in list(room.reconnect_until.items()):
                if deadline <= time.monotonic():
                    self.leave_room(key)
            if room.result_saved and not room.connected and not room.reconnect_until:
                self.rooms.pop(room.code, None)

    def stop_bots(self) -> None:
        """서버 종료 전에 Bot을 멈추고 종료된 경기의 결과를 저장한다."""
        for room in (self.default_room, *self.rooms.values()):
            room.bots.stop_all()
            if room.market.game_status()['ended']:
                self.save_result(room)

    def dispatch(self, request: dict, account_id: str | None) -> tuple:
        """요청 형식과 세션 권한을 검증하고 해당 시장 기능의 결과와 계좌 ID를 반환한다."""
        kind, data = request.get("type"), request.get("data", {})
        if not isinstance(kind, str) or not isinstance(data, dict):
            raise MarketError("INVALID_REQUEST", "Expected type and data object")
        if "account_id" in data:
            raise MarketError("FORBIDDEN", "Account is selected by server session")
        if kind == 'LIST_RESULTS':
            return self.results.recent() if self.results else [], account_id
        if kind in ('CREATE_ROOM', 'JOIN_ROOM', 'REJOIN_ROOM'):
            if account_id is not None:
                raise MarketError('ALREADY_JOINED', 'Leave the current room first')
            return self.reconnect(data) if kind == 'REJOIN_ROOM' else self.enter_room(kind, data)
        room = self.session_rooms.get(account_id, self.default_room)
        market, bots = room.market, room.bots
        if kind == 'LEAVE_ROOM':
            self.leave_room(account_id)
            return {}, None
        if room is not self.default_room:
            controls = {'START_GAME', 'PAUSE_GAME', 'RESUME_GAME', 'END_GAME', 'NEW_GAME',
                        'ADD_BOT', 'SET_BOT_ACTIVE', 'STOP_ALL_BOTS'}
            if kind in controls and account_id != room.host:
                raise MarketError('NOT_HOST', 'Only the room host can manage the game')
            if kind == 'PLACE_ORDER' and not market.game_status()['started']:
                raise MarketError('GAME_NOT_STARTED', 'Wait for the host to start the game')
        game_requests = {'PLACE_ORDER', 'CANCEL_ORDER', 'START_GAME', 'PAUSE_GAME', 'RESUME_GAME',
                         'END_GAME', 'ADD_BOT', 'SET_BOT_ACTIVE', 'STOP_ALL_BOTS', 'GET_PARTICIPANT_TRADES'}
        if kind in game_requests and 'game_id' in request:
            game_id = request['game_id']
            if type(game_id) is not int or game_id != market.game_id:
                raise MarketError('GAME_CHANGED', 'A new game has started; refresh the current state first')
        if kind == "CREATE_ACCOUNT":
            if account_id:
                raise MarketError("ACCOUNT_EXISTS", "Session already has an account")
            result = market.create_account()
            room.connected.add(result['account_id'])
            room.members[result['account_id']] = result['account_id']
            return result, result["account_id"]
        if kind == "LIST_STOCKS":
            return [dict(s) for s in market.stocks.values()], account_id
        if kind == "GET_GAME_STATUS":
            return {**market.game_status(), **self.room_status(room, account_id)}, account_id
        if kind == "GET_MARKET_TRADES":
            return market.public_trades(data.get("limit", 500)), account_id
        if kind in ("GET_STOCK", "GET_BOOK"):
            code = data.get("stock_code")
            stock = market.require_stock(code)
            return (dict(stock) if kind == "GET_STOCK" else market.books[code].snapshot()), account_id
        if not account_id:
            raise MarketError("NO_ACCOUNT", "Create an account first")
        if kind == "GET_ACCOUNT":
            result = market.account_snapshot(account_id)
        elif kind == "START_GAME":
            result = market.start_game()
            if not result['ended']:
                bots.start_defaults()
        elif kind == "GET_SNAPSHOT":
            result = market.snapshot(account_id, data.get("stock_code"))
            if result['game_status']['ended']:
                bots.stop_all('게임 종료')
            result['bots'] = bots.list_bots()
            result['game_status'].update(self.room_status(room, account_id))
            result['ranking'] = room.ranking()
        elif kind == 'PAUSE_GAME':
            result = market.pause_game()
        elif kind == 'RESUME_GAME':
            result = market.resume_game()
        elif kind == 'END_GAME':
            result = market.end_game()
            bots.stop_all('게임 종료')
        elif kind == 'NEW_GAME':
            expected = data.get('game_id')
            if type(expected) is not int or expected != market.game_id:
                raise MarketError('GAME_CHANGED', 'Game has changed; refresh before starting a new game')
            if not market.game_status()['ended']:
                raise MarketError('GAME_NOT_ENDED', 'End the current game first')
            bots.stop_all('새 게임 초기화')
            self.save_result(room, required=True)
            continuing = room.connected | room.reconnect_until.keys()
            market.reset_game(continuing)
            room.members = {key: name for key, name in room.members.items() if key in continuing}
            room.final_ranking = None
            room.result_id = room.ended_at = None
            room.result_saved = False
            bots.reset()
            seed_liquidity(market)
            result = market.start_game()
            bots.start_defaults()
        elif kind == "LIST_BOTS":
            result = bots.list_bots()
        elif kind == "ADD_BOT":
            if market.game_status()['ended']:
                raise MarketError('GAME_FINISHED', 'Game time has ended')
            result = bots.add(data)
        elif kind == "SET_BOT_ACTIVE":
            result = bots.set_active(data.get('bot_id'), data.get('active'))
        elif kind == "STOP_ALL_BOTS":
            result = bots.stop_all('사용자 전체 중지')
        elif kind == "PLACE_ORDER":
            result = market.place_order(account_id, data)
        elif kind == "CANCEL_ORDER":
            result = market.cancel_order(account_id, data.get("order_id"))
        elif kind == "GET_ORDERS":
            result = [market.order_snapshot(o) for o in market.orders.values()
                      if o.account_id == account_id]
        elif kind == "GET_TRADES":
            result = [dict(t) for t in market.trades
                      if account_id in (t["buyer"], t["seller"])]
        elif kind == 'GET_PARTICIPANT_TRADES':
            participant_id = data.get('participant_id')
            if not isinstance(participant_id, str) or participant_id not in room.members:
                raise MarketError('PARTICIPANT_NOT_FOUND', 'Select a participant from this room')
            result = market.participant_trades(participant_id, data.get('cursor'))
        else:
            raise MarketError("UNKNOWN_REQUEST", "Unknown request type")
        if kind in ('START_GAME', 'PAUSE_GAME', 'RESUME_GAME', 'END_GAME', 'NEW_GAME'):
            result.update(self.room_status(room, account_id))
            if result['ended']:
                self.save_result(room)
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
                self.worker.call(self.disconnect, account_id)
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
            self.worker.call(self.stop_bots)
            self.worker.close()
