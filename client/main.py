"""콘솔 화면을 제공하며, 계좌 잔액의 확정과 변경은 서버에서만 수행한다."""
import argparse
import json
from client.tcp_client import TradingClient


def show(value: dict) -> None:
    """서버 응답을 들여쓰기한 JSON 형식으로 화면에 출력한다."""
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main() -> None:
    """접속 옵션을 읽고 자동 시연 또는 대화형 콘솔 클라이언트를 실행한다."""
    parser = argparse.ArgumentParser(description="Mock stock console client")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--demo", action="store_true", help="Run a buy/sell communication smoke test")
    args = parser.parse_args()
    try:
        with TradingClient(args.host, args.port) as client:
            show(client.request("CREATE_ACCOUNT"))
            if args.demo:
                requests = [("LIST_STOCKS", {}), ("GET_BOOK", {"stock_code": "STK001"}),
                            ("PLACE_ORDER", {"stock_code": "STK001", "side": "BUY",
                             "order_type": "MARKET", "quantity": 2}),
                            ("PLACE_ORDER", {"stock_code": "STK001", "side": "SELL",
                             "order_type": "MARKET", "quantity": 1}),
                            ("GET_ACCOUNT", {}), ("GET_TRADES", {})]
                for kind, data in requests:
                    response = client.request(kind, data)
                    show(response)
                    if not response["success"]:
                        raise RuntimeError("Demo request failed")
                return
            print("Commands: stocks, quote CODE, book CODE, account, orders, trades,")
            print("buy/sell CODE QUANTITY [LIMIT_PRICE], cancel ORDER_ID, quit")
            print("start, pause, resume, end, newgame, bots, botadd STRATEGY [INTERVAL] [QUANTITY], botstop ID, botresume ID, botstopall")
            while True:
                print("=====")
                parts = input("stock> ").split()
                if not parts:
                    continue
                command = parts[0].lower()
                if command in ("quit", "exit"):
                    break
                try:
                    simple = {"stocks": "LIST_STOCKS", "account": "GET_ACCOUNT",
                              "orders": "GET_ORDERS", "trades": "GET_TRADES",
                              "start": "START_GAME", "pause": "PAUSE_GAME", "resume": "RESUME_GAME",
                              "end": "END_GAME", "bots": "LIST_BOTS", "botstopall": "STOP_ALL_BOTS"}
                    if command in simple:
                        if len(parts) != 1:
                            raise ValueError('Unexpected arguments')
                        kind, data = simple[command], {}
                    elif command in ("quote", "book"):
                        if len(parts) != 2:
                            raise ValueError('Expected stock code')
                        kind = "GET_STOCK" if command == "quote" else "GET_BOOK"
                        data = {"stock_code": parts[1].upper()}
                    elif command in ("buy", "sell"):
                        if len(parts) not in (3, 4):
                            raise ValueError('Expected stock, quantity and optional price')
                        kind = "PLACE_ORDER"
                        data = {"stock_code": parts[1].upper(), "side": command.upper(),
                                "quantity": int(parts[2]),
                                "order_type": "LIMIT" if len(parts) == 4 else "MARKET",
                                "price": int(parts[3]) if len(parts) == 4 else None}
                    elif command == "cancel":
                        if len(parts) != 2:
                            raise ValueError('Expected order id')
                        kind, data = "CANCEL_ORDER", {"order_id": parts[1]}
                    elif command == 'botadd':
                        if not 2 <= len(parts) <= 4:
                            raise ValueError('Expected strategy and optional interval/quantity')
                        kind, data = 'ADD_BOT', {'strategy': parts[1].upper()}
                        if len(parts) > 2:
                            data['interval'] = float(parts[2])
                        if len(parts) > 3:
                            data['quantity'] = int(parts[3])
                    elif command == 'newgame':
                        if len(parts) != 1:
                            raise ValueError('Unexpected arguments')
                        status = client.request('GET_GAME_STATUS')
                        if not status['success']:
                            show(status)
                            continue
                        kind, data = 'NEW_GAME', {'game_id': status['data']['game_id']}
                    elif command in ('botstop', 'botresume'):
                        if len(parts) != 2:
                            raise ValueError('Expected Bot id')
                        kind = 'SET_BOT_ACTIVE'
                        data = {'bot_id': parts[1], 'active': command == 'botresume'}
                    else:
                        print("Unknown command")
                        continue
                    show(client.request(kind, data))
                except (IndexError, ValueError):
                    print("Invalid command arguments")
    except (OSError, EOFError, KeyboardInterrupt) as error:
        print(f"Connection ended: {error}")


if __name__ == "__main__":
    main()
