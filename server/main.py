import argparse
import json
import logging
from pathlib import Path
from market.market import Market
from market.liquidity_provider import seed_liquidity
from providers.manual import ManualMarketDataProvider
from server.tcp_server import TradingServer

ROOT = Path(__file__).resolve().parents[1]


def load_server_settings() -> dict:
    return json.loads((ROOT / "config/server.json").read_text(encoding="utf-8"))


def create_server(settings: dict, host: str, port: int, results_path: Path,
                  *, no_bots: bool = False) -> TradingServer:
    """공통 설정으로 초기 시장, 유동성, Bot을 구성한다."""
    market = Market(ManualMarketDataProvider(ROOT / "config/stocks.json").load_stocks(),
                    settings["initial_cash"])
    seed_liquidity(market)
    bot_settings = json.loads((ROOT / "config/bots.json").read_text(encoding="utf-8"))
    if no_bots:
        bot_settings['defaults'] = []
    return TradingServer(market, host, port, bot_settings, results_path=results_path)


def main() -> None:
    """설정과 실행 옵션을 읽고 서버를 실행·종료한다."""
    settings = load_server_settings()
    parser = argparse.ArgumentParser(description="Mock stock TCP server")
    parser.add_argument("--host", default=settings["host"])
    parser.add_argument("--port", type=int, default=settings["port"])
    parser.add_argument("--no-bots", action="store_true", help="기본 Bot 자동 추가 비활성화")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    server = create_server(settings, args.host, args.port, ROOT / 'data' / 'results.sqlite3',
                           no_bots=args.no_bots)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.close()


if __name__ == "__main__":
    main()
