"""실제 Tk 위젯과 로컬 TCP 서버를 연결해 주요 화면과 거래 흐름을 확인한다."""
import threading
import time
from client import gui
from client.tcp_client import TradingClient
from market.liquidity_provider import seed_liquidity
from server.tcp_server import TradingServer
from tests.test_system import new_market


def main():
    """대기실부터 상세 화면·매수·취소·차트·총자산까지 실행한다."""
    market = new_market()
    seed_liquidity(market)
    server = TradingServer(market, port=0)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    root = gui.initialize_ui(*server.address)
    errors = []
    root.report_callback_exception = lambda *args: errors.append(str(args))
    gui.messagebox.showinfo = lambda *args, **kwargs: None
    gui.messagebox.showerror = lambda *args, **kwargs: errors.append(str(args))
    guest = TradingClient(*server.address)

    def wait_for(predicate):
        """실제 화면 이벤트를 처리하면서 기대한 상태가 될 때까지 기다린다."""
        deadline = time.monotonic() + 8
        while not predicate():
            root.update()
            if errors:
                raise AssertionError(errors)
            if time.monotonic() > deadline:
                raise AssertionError('GUI update timeout')
            time.sleep(0.01)
        root.update()

    try:
        gui.begin_server_connection(('CREATE_ROOM', {'nickname': '시연 방장'}))
        wait_for(lambda: len(gui.state['stocks']) == 5)
        assert gui.state['screen'] == 'lobby'
        room_id = gui.state['game_status']['room_id']
        assert gui.room_code.get() == room_id
        assert '시연 방장 (방장)' in gui.room_label.cget('text')
        entry = next(w for w in gui.room_code_row.winfo_children() if isinstance(w, gui.ttk.Entry))
        assert entry.instate(['readonly'])
        entry.event_generate('<ButtonPress-1>', x=3, y=8)
        entry.event_generate('<B1-Motion>', x=entry.winfo_width() - 3, y=8)
        entry.event_generate('<ButtonRelease-1>', x=entry.winfo_width() - 3, y=8)
        gui.update_game_controls()
        assert entry.selection_present()
        entry.event_generate('<<Copy>>')
        assert root.clipboard_get() == room_id
        next(w for w in gui.room_code_row.winfo_children() if isinstance(w, gui.ttk.Button)).invoke()
        assert root.clipboard_get() == room_id
        gui.show_ranking()
        assert '1위' in gui.ranking_label.cget('text')
        joined = guest.request('JOIN_ROOM', {'room_id': room_id, 'nickname': '시연 참가자'})
        assert joined['success']
        gui.start_room_button.invoke()
        wait_for(lambda: gui.state['game_status']['status'] == 'RUNNING')
        assert gui.state['screen'] == 'dashboard'
        gui.show_stock_list()
        assert len(gui.stock_tree.get_children()) == 5
        gui.show_stock_detail('STK001')
        gui.show_detail_tab('book')
        wait_for(lambda: len(gui.state['book']['asks']) == 3)
        gui.open_order_dialog('STK001', 'BUY')
        dialog = next(w for w in root.winfo_children() if hasattr(w, 'order_game_id'))
        next(w for w in dialog.winfo_children()
             if isinstance(w, gui.tk.Button) and w.cget('text') == '주문 전송').invoke()
        wait_for(lambda: gui.state['account']['holdings'].get('STK001') == 1)
        gui.show_detail_tab('chart')
        assert gui.build_trade_bars('STK001')[0][1]['volume'] == 1
        gui.show_account_dashboard()
        assert gui.dashboard_total_label.cget('text') == gui.won(gui.state['account']['total_equity'])
        assert 'return' in gui.holdings_tree['columns']
        assert gui.holdings_tree.item('STK001', 'tags') == ('flat',)
        user = gui.state['account']['account_id']
        def mark_price(price):
            """테스트용 시세를 바꿔 평가 손익의 화면 색상을 확인한다."""
            room_market = server.rooms[room_id].market
            room_market.stocks['STK001']['last_price'] = price
            return room_market.account_snapshot(user)
        for price, tag, color in ((70200, 'gain', gui.UP_RED), (70000, 'loss', gui.DOWN_BLUE)):
            gui.state['account'] = server.worker.call(mark_price, price)
            gui.refresh_dashboard()
            assert gui.holdings_tree.item('STK001', 'tags') == (tag,)
            assert gui.dashboard_total_label.cget('fg') == color
            assert gui.dashboard_return_label.cget('fg') == color
        gui.state['account'] = server.worker.call(mark_price, 70100)
        gui.refresh_dashboard()
        gui.state['network'].place_order({'stock_code': 'STK001', 'side': 'BUY',
            'order_type': 'LIMIT', 'price': 69000, 'quantity': 1})
        wait_for(lambda: any(o['status'] == 'OPEN' for o in gui.state['orders']))
        order = next(o for o in gui.state['orders'] if o['status'] == 'OPEN')
        gui.orders_tree.selection_set(order['order_id'])
        gui.cancel_selected_order()
        wait_for(lambda: any(o['order_id'] == order['order_id'] and o['status'] == 'CANCELLED'
                             for o in gui.state['orders']))
        traded = guest.request('PLACE_ORDER', {'stock_code': 'STK002', 'side': 'BUY',
                                               'order_type': 'MARKET', 'quantity': 2})
        assert traded['data']['filled_quantity'] == 2
        gui.participant_trades_button.invoke()
        window = gui.participant_trades_window
        selector = next(w for w in window.winfo_children()[0].winfo_children() if isinstance(w, gui.ttk.Combobox))
        table = next(w for w in window.winfo_children()[1].winfo_children() if isinstance(w, gui.ttk.Treeview))
        wait_for(lambda: len(table.get_children()) == 1)
        assert selector.get() == '시연 참가자'
        values = table.item(table.get_children()[0], 'values')
        assert values[2] == '매수' and values[4] == '2주'
        assert not errors, errors
        print('PASS: Tk lobby, dashboard, stocks, book, buy, chart, cancel, equity and participant trades')
    finally:
        guest.close()
        network = gui.state.get('network')
        gui.on_close()
        if network:
            network.thread.join(timeout=3)
        server.close()
        thread.join(timeout=3)


if __name__ == '__main__':
    main()
