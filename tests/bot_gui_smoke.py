"""실제 GUI에서 Bot 예약·추가·시세 반영·중지·재개·전체 중지를 검증한다."""
import json
from pathlib import Path
import threading
import time
from client import gui
from common.bot_types import BOT_LABELS
from server.tcp_server import TradingServer
from tests.test_system import new_market


def main() -> None:
    """시장 조성 Bot만으로 유동성을 제공하고 실제 위젯 동작을 끝까지 확인한다."""
    settings = json.loads((Path(__file__).resolve().parents[1] / 'config/bots.json').read_text(encoding='utf-8'))
    for spec in settings['defaults']:
        spec['interval'] = 0.5
    market = new_market()
    server = TradingServer(market, port=0, bot_settings=settings)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    root = gui.initialize_ui(*server.address)
    errors = []
    root.report_callback_exception = lambda *args: errors.append(str(args))
    gui.messagebox.showinfo = lambda *args, **kwargs: None
    gui.messagebox.showerror = lambda *args, **kwargs: errors.append(str(args))

    def wait_for(predicate):
        """Tk 이벤트와 네트워크 결과를 처리하면서 상태 변화 또는 실패를 기다린다."""
        deadline = time.monotonic() + 10
        while not predicate():
            root.update()
            if errors:
                raise AssertionError(errors)
            if time.monotonic() > deadline:
                raise AssertionError('Bot GUI timeout')
            time.sleep(0.01)
        root.update()

    def find_bot(bot_id):
        """GUI가 받은 최신 서버 상태에서 Bot 한 개를 찾는다."""
        return next((b for b in gui.state['bots'] if b['bot_id'] == bot_id), None)

    try:
        gui.open_bot_panel()
        panel = gui.bot_panel
        panel.strategy.set(BOT_LABELS['RANDOM'])
        panel.add()
        assert len(gui.state['pending_bots']) == 1
        gui.begin_server_connection()
        wait_for(lambda: len(gui.state['bots']) == len(settings['defaults']) + 1)
        wait_for(lambda: len(gui.state['trades']) > 0)
        assert len(panel.tree.get_children()) == len(settings['defaults']) + 1
        code = gui.state['trades'][-1]['stock_code']
        gui.show_stock_detail(code)
        gui.show_detail_tab('chart')
        assert gui.build_trade_bars(code)
        gui.show_detail_tab('book')
        wait_for(lambda: bool(gui.state['book']['asks']))
        assert sum(s['volume'] for s in gui.state['stocks']) > 0
        panel.tree.selection_set('bot-1')
        panel.set_active(False)
        wait_for(lambda: not find_bot('bot-1')['active'])
        stopped_account = server.worker.call(market.account_snapshot, 'bot-1')
        assert stopped_account['reserved_cash'] == 0
        assert all(v == 0 for v in stopped_account['reserved_shares'].values())
        panel.tree.selection_set('bot-1')
        panel.set_active(True)
        wait_for(lambda: find_bot('bot-1')['active'])
        panel.strategy.set(BOT_LABELS['VALUE'])
        panel.add()
        wait_for(lambda: len(gui.state['bots']) == len(settings['defaults']) + 2)
        panel.stop_all()
        wait_for(lambda: all(not bot['active'] for bot in gui.state['bots']))
        panel.tree.selection_set('bot-1')
        panel.set_active(True)
        wait_for(lambda: find_bot('bot-1')['active'])
        gui.pause_button.invoke()
        wait_for(lambda: gui.state['game_status'].get('paused') and not gui.game_control_pending)
        remaining = gui.state['remaining']
        cycles = server.worker.call(lambda: server.bots.bots['bot-1'].cycles)
        until = time.monotonic() + 0.6
        while time.monotonic() < until:
            root.update()
            time.sleep(0.01)
        assert server.worker.call(lambda: server.bots.bots['bot-1'].cycles) == cycles
        assert gui.state['remaining'] == remaining
        assert gui.pause_button.cget('text') == '▶ 게임 재개'
        gui.pause_button.invoke()
        wait_for(lambda: not gui.state['game_status']['paused'] and not gui.game_control_pending)
        gui.state['network'].place_order({'stock_code': 'STK001', 'side': 'BUY',
            'order_type': 'LIMIT', 'price': 100, 'quantity': 1})
        wait_for(lambda: any(o['status'] == 'OPEN' for o in gui.state['orders']))
        gui.messagebox.askyesno = lambda *args, **kwargs: False
        gui.end_button.invoke()
        assert not gui.game_control_pending
        gui.messagebox.askyesno = lambda *args, **kwargs: True
        gui.end_button.invoke()
        wait_for(lambda: gui.state['game_end_handled'])
        assert gui.state['connected']
        assert gui.state['screen'] == 'dashboard'
        assert gui.state['account']['reserved_cash'] == 0
        assert gui.pause_button.cget('state') == 'disabled'
        assert gui.end_button.cget('state') == 'disabled'
        assert all(not b['active'] for b in gui.state['bots'])
        assert gui.end_popup is not None and gui.end_popup.winfo_exists()
        root.update_idletasks()
        popup = gui.end_popup
        assert abs((popup.winfo_x() + popup.winfo_width() / 2) -
                   (root.winfo_rootx() + root.winfo_width() / 2)) <= 3
        assert abs((popup.winfo_y() + popup.winfo_height() / 2) -
                   (root.winfo_rooty() + root.winfo_height() / 2)) <= 3
        gui.return_to_main()
        assert gui.state['screen'] == 'lobby'
        assert gui.state['connected']
        gui.continue_game_screen()
        assert gui.state['screen'] == 'dashboard'
        old_game_id = gui.state['game_status']['game_id']
        old_connection = gui.state['network']
        # 종료 이전에 열어 둔 주문 창도 새 게임의 스냅샷을 받으면 폐기되어야 한다.
        previous_dialog = gui.tk.Toplevel(root)
        previous_dialog.order_game_id = old_game_id
        gui.new_game_button.invoke()
        wait_for(lambda: gui.state['game_status']['game_id'] == old_game_id + 1)
        wait_for(lambda: gui.state['account']['cash'] == 10000000 and not gui.state['orders'])
        assert gui.state['network'] is old_connection
        assert not gui.state['game_end_handled']
        assert gui.state['game_status']['status'] == 'RUNNING'
        assert gui.state['remaining'] >= 1190
        assert gui.state['screen'] == 'dashboard'
        assert len(gui.state['bots']) == len(settings['defaults'])
        assert gui.end_popup is None or not gui.end_popup.winfo_exists()
        assert not previous_dialog.winfo_exists()
        assert not errors, errors
        print('PASS: GUI Bot reservation, default strategies, add, shared prices/chart/book, stop, resume, stop all')
        print('PASS: game pause freezes Bot/clock, resume, end confirmation, released reservations and final dashboard')
        print('PASS: end popup, return to main and reopen final results')
        print('PASS: new game without server restart, fresh player account and default Bots on same connection')
    finally:
        network = gui.state.get('network')
        gui.on_close()
        if network:
            network.thread.join(timeout=3)
        server.close()
        thread.join(timeout=3)


if __name__ == '__main__':
    main()
