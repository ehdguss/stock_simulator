import argparse
import json
import logging
from pathlib import Path
from market.market import Market
from market.liquidity_provider import seed_liquidity
from providers.manual import ManualMarketDataProvider
from server.tcp_server import TradingServer

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    """설정과 실행 옵션을 읽고 초기 시장과 유동성을 구성한 뒤 서버를 실행·종료한다."""
    settings = json.loads((ROOT / "config/server.json").read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description="Mock stock TCP server")
    parser.add_argument("--host", default=settings["host"])
    parser.add_argument("--port", type=int, default=settings["port"])
    parser.add_argument("--no-bots", action="store_true", help="기본 Bot 자동 추가 비활성화")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    market = Market(ManualMarketDataProvider(ROOT / "config/stocks.json").load_stocks(),
                    settings["initial_cash"])
    seed_liquidity(market)
    bot_settings = json.loads((ROOT / "config/bots.json").read_text(encoding="utf-8"))
    if args.no_bots:
        bot_settings['defaults'] = []
    server = TradingServer(market, args.host, args.port, bot_settings,
                           results_path=ROOT / 'data' / 'results.sqlite3')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.close()


if __name__ == "__main__":
    main()
