import queue
from datetime import datetime
from threading import Thread
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog

import argparse
from client.gui_connection import MarketConnection
from client.tcp_client import TradingClient
from client.bot_panel import BotPanel
from common.game_settings import GAME_DURATION_SECONDS, CHART_INTERVAL_SECONDS

# ------------------------------------------------------------
# 실제 Market 서버 연동 GUI
# - 실제 체결 기록으로 5초봉 OHLC/거래량을 계산
# - 차트는 실제 체결이 없으면 캔들을 임의 생성하지 않음
# - GUI 네트워크 요청은 백그라운드 스레드에서 처리
# ------------------------------------------------------------

BG = "#F4F5F7"
WHITE = "#FFFFFF"
PANEL = "#ECEEF1"
LINE = "#D5D9DE"
TEXT = "#202124"
MUTED = "#737982"
GREEN = "#CDECCF"
GREEN_ACTIVE = "#B9E2BE"
BUY_BLUE = "#347FF0"
SELL_RED = "#ED4050"
UP_RED = "#E34B58"       # 국내 주식 화면 기준 상승
DOWN_BLUE = "#347FD6"    # 국내 주식 화면 기준 하락
GRID = "#E9EBEF"

GAME_DURATION = GAME_DURATION_SECONDS

root = None
state = {
    "screen": "lobby",
    "remaining": GAME_DURATION,
    "game_start_epoch": None,
    "game_status": None,
    "game_end_handled": False,
    "account": None,
    "stocks": [],
    "trades": [],
    "orders": [],
    "book": {"asks": [], "bids": []},
    "detail_tab": "chart",
    "selected_stock_code": None,
    "network": None,
    "connected": False,
    "bots": [],
    "pending_bots": [],
}
bot_panel = None
bot_summary_label = None
pause_button = None
end_button = None
game_status_label = None
control_timer = None
control_hint = None
game_control_pending = False
end_popup = None
new_game_button = None
start_room_button = None
room_code_row = None
room_code = None
room_label = None
ranking_label = None
participant_trades_button = None
participant_trades_window = None
connection_note = ''


def enter_room(join=False):
    """닉네임과 방 코드를 입력받아 독립 게임방에 연결한다."""
    if state['network'] is not None:
        return
    name = simpledialog.askstring('게임방', '닉네임을 입력하세요.', parent=root)
    if not name or not name.strip():
        return
    data = {'nickname': name.strip()}
    if join:
        code = simpledialog.askstring('방 참가', '방 코드를 입력하세요.', parent=root)
        if not code or not code.strip():
            return
        data['room_id'] = code.strip()
    begin_server_connection(('JOIN_ROOM' if join else 'CREATE_ROOM', data))


def leave_room():
    """현재 연결을 종료하고 참가 대기 화면으로 돌아간다."""
    if state['network'] is not None:
        if state['connected']:
            state['network'].leave()
        else:
            state['network'].close()
    global game_control_pending
    game_control_pending = False
    state.pop('recovery', None)
    clear_previous_game_view()
    state.update(network=None, connected=False, game_status=None, bots=[], ranking=[],
                 stocks=[], trades=[], orders=[], account=None, remaining=GAME_DURATION)
    show_lobby()
    update_game_controls()


def reconnect_room():
    """현재 앱 메모리에 보관한 토큰으로 이전 계좌에 복귀한다."""
    room_id, token = state['recovery']
    begin_server_connection(('REJOIN_ROOM', {'room_id': room_id, 'recovery_token': token}))


def copy_room_code():
    root.clipboard_clear()
    root.clipboard_append(room_code.get())


def show_recent_results():
    """별도 연결에서 최근 결과를 읽고 화면 스레드에서 순위표를 표시한다."""
    window = tk.Toplevel(root)
    window.title('최근 경기 결과')
    window.geometry('650x480')
    status = ttk.Label(window, text='결과를 불러오는 중…')
    status.pack(pady=10)
    selector = ttk.Combobox(window, state='readonly', width=60)
    selector.pack(pady=6)
    table = ttk.Treeview(window, columns=('rank', 'name', 'equity', 'return'), show='headings')
    for key, label in zip(table['columns'], ('순위', '닉네임', '최종 자산', '수익률')):
        table.heading(key, text=label)
        table.column(key, width=140, anchor='center')
    table.pack(fill='both', expand=True, padx=12, pady=12)
    results = queue.Queue()

    def fetch():
        """서버 응답을 화면과 분리된 스레드에서 받는다."""
        try:
            with TradingClient(server_host, server_port) as client:
                results.put(client.request('LIST_RESULTS'))
        except (OSError, EOFError, ValueError) as error:
            results.put({'success': False, 'error': {'message': str(error)}})

    def render():
        """결과가 도착하면 경기 선택 목록과 순위표를 채운다."""
        try:
            response = results.get_nowait()
        except queue.Empty:
            window.after(100, render)
            return
        if not response['success']:
            status.config(text=f"조회 실패: {response['error']['message']}")
            return
        games = response['data']
        status.config(text='저장된 경기 선택' if games else '저장된 경기가 없습니다.')
        selector['values'] = [f"{index}. 방 {game['room']} · {len(game['ranking'])}명 · {game['reason']}"
                              for index, game in enumerate(games, 1)]

        def select(_event=None):
            """선택한 경기의 확정 순위를 표시한다."""
            table.delete(*table.get_children())
            for row in games[selector.current()]['ranking']:
                table.insert('', 'end', values=(row['rank'], row['nickname'], won(row['equity']),
                                               f"{row['return_percent']:+.2f}%"))
        if games:
            selector.current(0)
            selector.bind('<<ComboboxSelected>>', select)
            select()

    Thread(target=fetch, daemon=True).start()
    window.after(100, render)


def show_ranking():
    """최신 순위 스냅샷을 별도 창에 표시하고 연결 중 계속 갱신한다."""
    if not state['connected']:
        return
    window = tk.Toplevel(root)
    window.title('투자 순위')
    window.geometry('560x440')
    title = ttk.Label(window)
    title.pack(pady=10)
    table = ttk.Treeview(window, columns=('rank', 'name', 'equity', 'return'), show='headings', height=16)
    for column, label, width in zip(table['columns'], ('순위', '닉네임', '평가 자산', '수익률'), (60, 145, 145, 90)):
        table.heading(column, text=label)
        table.column(column, width=width, anchor='center')
    table.pack(fill='both', expand=True, padx=12, pady=8)
    network = state['network']

    def refresh():
        """해당 방에 연결된 동안 순위표를 다시 그린다."""
        if state['network'] is not network:
            window.destroy()
            return
        title.config(text='최종 투자 순위' if (state.get('game_status') or {}).get('ended') else '실시간 투자 순위')
        table.delete(*table.get_children())
        for row in state.get('ranking', []):
            table.insert('', 'end', values=(row['rank'], row['nickname'], won(row['equity']),
                                           f"{row['return_percent']:+.2f}%"))
        window.after(500, refresh)
    refresh()


def show_participant_trades():
    """같은 경기의 참가자를 골라 체결 기록을 최신순으로 조회한다."""
    global participant_trades_window
    if not state['connected']:
        return
    if participant_trades_window is not None and participant_trades_window.winfo_exists():
        participant_trades_window.lift()
        return

    network = state['network']
    game_id = state['game_status']['game_id']
    own_id = state['account']['account_id']
    window = participant_trades_window = tk.Toplevel(root)
    window.title('참가자 거래 기록')
    window.geometry('720x460')
    window.minsize(570, 300)

    controls = ttk.Frame(window)
    controls.pack(fill='x', padx=14, pady=(14, 8))
    ttk.Label(controls, text='참가자').pack(side='left', padx=(0, 8))
    selector = ttk.Combobox(controls, state='readonly', width=26)
    selector.pack(side='left')
    latest = ttk.Button(controls, text='새로고침')
    latest.pack(side='left', padx=8)

    body = ttk.Frame(window)
    body.pack(fill='both', expand=True, padx=14)
    columns = ('time', 'stock', 'side', 'price', 'quantity', 'amount')
    table = ttk.Treeview(body, columns=columns, show='headings', style='Market.Treeview')
    for column, label, width, anchor in (
        ('time', '체결 시간', 85, 'center'), ('stock', '종목', 140, 'w'),
        ('side', '구분', 58, 'center'), ('price', '체결가', 90, 'e'),
        ('quantity', '수량', 65, 'e'), ('amount', '체결 금액', 105, 'e'),
    ):
        table.heading(column, text=label)
        table.column(column, width=width, anchor=anchor)
    scroll = ttk.Scrollbar(body, orient='vertical', command=table.yview)
    scroll.pack(side='right', fill='y')
    table.configure(yscrollcommand=scroll.set)
    table.pack(side='left', fill='both', expand=True)

    footer = ttk.Frame(window)
    footer.pack(fill='x', padx=14, pady=10)
    status = ttk.Label(footer)
    status.pack(side='left')
    older = ttk.Button(footer, text='이전 기록 더 보기', state='disabled')
    older.pack(side='right')
    next_cursor = None
    participants = {}

    def load(cursor=None):
        nonlocal next_cursor, participants
        if cursor is None:
            table.delete(*table.get_children())
            next_cursor = None
            names = sorted((row['nickname'], row['account_id']) for row in state.get('ranking', [])
                           if row['account_id'] != own_id)
            participants = dict(names)
            selector['values'] = tuple(participants)
            if selector.get() not in participants:
                selector.set(next(iter(participants), ''))

        participant_id = participants.get(selector.get())
        if participant_id is None:
            status.config(text='아직 다른 참가자가 없습니다.')
            older.config(state='disabled')
            return

        status.config(text='체결 기록을 불러오는 중…')
        selector.config(state='disabled')
        latest.config(state='disabled')
        older.config(state='disabled')
        response = network.fetch_participant_trades(participant_id, cursor, game_id)

        def render():
            nonlocal next_cursor
            if not window.winfo_exists():
                return
            try:
                result, error = response.get_nowait()
            except queue.Empty:
                root.after(80, render)
                return
            selector.config(state='readonly')
            latest.config(state='normal')
            if error:
                status.config(text=f'거래 기록 조회 실패 · {error}')
            else:
                stock_names = {stock['code']: stock['name'] for stock in state['stocks']}
                for trade in result['trades']:
                    code = trade['stock_code']
                    quantity, price = trade['quantity'], trade['price']
                    table.insert('', 'end', values=(datetime.fromtimestamp(trade['timestamp']).strftime('%H:%M:%S'),
                                                   stock_names.get(code, code),
                                                   '매수' if trade['side'] == 'BUY' else '매도',
                                                   won(price), f'{quantity:,}주', won(price * quantity)))
                next_cursor = result['next_cursor']
                count = len(table.get_children())
                status.config(text=f'체결 {count:,}건 표시 중' if count else '선택한 참가자의 체결 기록이 없습니다.')
            older.config(state='normal' if next_cursor is not None else 'disabled')

        root.after(80, render)

    selector.bind('<<ComboboxSelected>>', lambda _event: load())
    latest.config(command=load)
    older.config(command=lambda: load(next_cursor))
    load()


def request_new_game():
    """종료된 게임의 기록을 초기화하고 연결을 유지한 새 게임 시작을 요청한다."""
    request_game_control('NEW_GAME')


def clear_previous_game_view():
    """다른 참가자가 시작한 경우에도 이전 결과 팝업과 화면 선택 상태를 정리한다."""
    global end_popup, participant_trades_window
    if end_popup is not None and end_popup.winfo_exists():
        end_popup.destroy()
    end_popup = None
    if participant_trades_window is not None and participant_trades_window.winfo_exists():
        participant_trades_window.destroy()
    participant_trades_window = None
    # 이전 게임에서 열어 둔 주문 창으로 새 게임에 주문하지 않도록 닫는다.
    for window in root.winfo_children():
        if isinstance(window, tk.Toplevel) and hasattr(window, 'order_game_id'):
            window.destroy()
    state['game_end_handled'] = False
    state['selected_stock_code'] = None
    state['pending_bots'].clear()
    state['book'] = {'asks': [], 'bids': []}


def return_to_main():
    """연결과 결과를 유지한 채 종료 팝업을 닫고 메인화면으로 돌아간다."""
    global end_popup
    if end_popup is not None and end_popup.winfo_exists():
        end_popup.destroy()
    end_popup = None
    show_lobby()


def continue_game_screen():
    """연결된 계좌가 있으면 거래·결과 화면으로 이동하고 없으면 새로 접속한다."""
    if state['connected']:
        show_account_dashboard()
    else:
        begin_server_connection()


def show_end_popup():
    """최종 자산과 손익을 보여주고 메인 복귀 또는 결과 조회를 선택하게 한다."""
    global end_popup
    end_popup = tk.Toplevel(root)
    end_popup.title('게임 종료')
    end_popup.withdraw()
    end_popup.geometry('460x380')
    end_popup.resizable(False, False)
    end_popup.transient(root)
    end_popup.configure(bg=WHITE)
    account = state.get('account') or {}
    equity = account.get('total_equity', 0)
    reason = '20분 거래 시간이 종료되었습니다.' if state['game_status'].get('end_reason') == 'TIME_LIMIT' else '게임을 종료했습니다.'
    tk.Label(end_popup, text=reason, bg=WHITE, fg=TEXT,
             font=('맑은 고딕', 15, 'bold')).pack(pady=(24, 12))
    profit = account.get('total_profit', 0)
    color = profit_color(profit)
    tk.Label(end_popup, text=f'최종 평가 자산  {won(equity)}', bg=WHITE, fg=color,
             font=('맑은 고딕', 13)).pack(pady=5)
    tk.Label(end_popup, text=f"원금 대비  {profit:+,}원  ({account.get('return_percent', 0):+.2f}%)", bg=WHITE,
             fg=color, font=('맑은 고딕', 12)).pack(pady=5)
    tk.Label(end_popup, text='새 게임 시작 전까지 결과를 조회할 수 있습니다.', bg=WHITE, fg=MUTED).pack(pady=10)
    buttons = tk.Frame(end_popup, bg=WHITE)
    buttons.pack(pady=12)
    make_button(buttons, '메인화면으로', return_to_main, GREEN).pack(side='left', padx=6, ipadx=12, ipady=8)
    make_button(buttons, '결과 계속 보기', end_popup.destroy, '#E7F0FC').pack(side='left', padx=6, ipadx=12, ipady=8)
    make_button(end_popup, '↻ 새 게임 시작', request_new_game, GREEN).pack(pady=3, ipadx=12, ipady=5)
    make_button(buttons, '최종 순위', show_ranking, '#E7F0FC').pack(side='left', padx=4, ipady=8)
    center_popup(end_popup, root, 460, 380)
    end_popup.deiconify()


def profit_color(profit):
    """원금 대비 이익은 빨강, 손실은 파랑, 보합은 기본 글자색으로 구분한다."""
    return UP_RED if profit > 0 else DOWN_BLUE if profit < 0 else TEXT


def center_popup(window, parent, width, height):
    """팝업의 기본 위치를 부모 게임 창의 중앙에 배치한다."""
    parent.update_idletasks()
    x = parent.winfo_rootx() + (parent.winfo_width() - width) // 2
    y = parent.winfo_rooty() + (parent.winfo_height() - height) // 2
    window.geometry(f'{width}x{height}+{max(0, x)}+{max(0, y)}')


def update_game_controls():
    """모든 화면에 고정된 상태·남은 시간·일시정지·종료 버튼을 갱신한다."""
    status = state.get('game_status') or {}
    connected = state['connected']
    ended, paused = status.get('ended', False), status.get('paused', False)
    running = connected and status.get('started', False) and not ended
    if game_status_label is None:
        return
    label, color = (('연결 대기', MUTED) if not connected else ('게임 종료', SELL_RED) if ended
                    else ('일시정지', '#A56800') if paused else ('진행 중', '#208047') if running
                    else ('참가 대기', MUTED))
    game_status_label.config(text='● ' + label, fg=color)
    control_timer.config(text=clock_text(state['remaining']))
    host = status.get('is_host', True)
    can_control = host and not game_control_pending
    pause_button.config(text='▶ 게임 재개' if paused else 'Ⅱ 일시정지',
                        state='normal' if running and can_control else 'disabled')
    end_button.config(state='normal' if running and can_control else 'disabled')
    participant_trades_button.config(state='normal' if connected else 'disabled')
    if new_game_button is not None:
        new_game_button.config(state='normal' if connected and ended and can_control else 'disabled')
    if start_room_button is not None:
        start_room_button.config(state='normal' if connected and not status.get('started') and can_control else 'disabled')
        members = ', '.join(m['nickname'] + (' (방장)' if m['is_host'] else '')
                            + (' · 재접속 대기' if not m.get('connected', True) else '')
                            for m in status.get('members', []))
        code = status.get('room_id', '') if connected else ''
        if code == 'default':
            code = ''
        if room_code.get() != code:
            room_code.set(code)
            if code:
                room_code_row.pack(fill='x', before=game_status_label.master, pady=(0, 4))
            else:
                room_code_row.pack_forget()
        room_label.config(text=members)
        my_id = (state.get('account') or {}).get('account_id')
        row = next((r for r in state.get('ranking', []) if r['account_id'] == my_id), None)
        ranking_label.config(text=f"내 순위 {row['rank']}위" if connected and row else '')
    hint = ('결과를 확인하거나 새 게임을 시작하세요. 새 게임은 모든 참가자의 이전 기록을 초기화합니다.' if ended else
            '시간과 사용자·Bot 거래가 멈췄습니다. 주문 취소와 조회는 가능합니다.' if paused else
            '일시정지와 종료는 같은 시장의 모든 참가자에게 적용됩니다.' if connected else
            '게임 시작 후 일시정지·재개·종료를 사용할 수 있습니다.')
    control_hint.config(text=hint)
    if bot_summary_label is not None:
        active = sum(b['active'] for b in state['bots'])
        bot_summary_label.config(text=(f'Bot {active}개 대기' if paused else
                                      f"Bot {active} / {len(state['bots'])} 실행"))

    def update_trade_buttons(parent):
        """화면에 존재하는 매수·매도 버튼을 게임 상태와 동기화한다."""
        for child in parent.winfo_children():
            if isinstance(child, tk.Button) and child.cget('text') in ('매수하기', '매도하기'):
                child.config(state='normal' if running and not paused else 'disabled')
            update_trade_buttons(child)
    update_trade_buttons(main_area)


def request_game_control(kind):
    """게임 제어를 서버에 요청하며 전체 시장 종료는 사용자에게 한 번 확인한다."""
    global game_control_pending
    if not state['connected'] or state['network'] is None or game_control_pending:
        return
    if not (state.get('game_status') or {}).get('is_host', True):
        show_error('게임 제어', '방장만 게임을 제어할 수 있습니다.')
        return
    if kind == 'END_GAME' and not messagebox.askyesno(
            '게임 종료', '모든 참가자의 게임을 종료할까요?\n미체결 주문은 취소되고 최종 자산은 보존됩니다.\n종료 후에는 재개할 수 없습니다.', parent=root):
        return
    if kind == 'NEW_GAME' and not messagebox.askyesno(
            '새 게임 시작', '모든 참가자의 이전 자산·주문·거래·Bot 기록을 초기화하고\n새 20분 게임을 시작할까요?', parent=root):
        return
    game_control_pending = True
    update_game_controls()
    data = {'game_id': state['game_status']['game_id']} if kind == 'NEW_GAME' else {}
    state['network'].submit(kind, data, (state.get('game_status') or {}).get('game_id'))


def toggle_game_pause():
    """최신 서버 상태에 따라 일시정지 또는 재개를 요청한다."""
    request_game_control('RESUME_GAME' if (state.get('game_status') or {}).get('paused') else 'PAUSE_GAME')


def send_bot_command(kind, data):
    """연결된 네트워크 스레드에 Bot 관리 명령을 제출한다."""
    if state['network'] is not None and state['connected']:
        if not (state.get('game_status') or {}).get('is_host', True):
            show_error('Bot 관리', '방장만 Bot을 관리할 수 있습니다.')
            return
        state['network'].manage_bot(kind, data, (state.get('game_status') or {}).get('game_id'))


def open_bot_panel():
    """대기실과 거래 화면에서 공통 Bot 관리 창을 연다."""
    global bot_panel
    if bot_panel is not None and bot_panel.window.winfo_exists():
        bot_panel.window.lift()
        return
    bot_panel = BotPanel(root, state, send_bot_command)


def refresh_bot_views():
    """서버의 Bot 상태를 관리 창과 상단 실행 수에 반영한다."""
    if bot_panel is not None and bot_panel.window.winfo_exists():
        bot_panel.refresh()
    if bot_summary_label is not None and bot_summary_label.winfo_exists():
        active = sum(b['active'] for b in state['bots'])
        bot_summary_label.config(text=f"Bot {active} / {len(state['bots'])} 실행")


def won(value):
    """정수 금액에 천 단위 구분과 원 단위를 붙인다."""
    return f"{int(value):,}원"


def clock_text(seconds):
    """남은 초를 음수 없이 분:초 형식으로 표시한다."""
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    return f"{minutes:02d}:{seconds:02d}"


def clear_main():
    """화면 전환 전에 본문 영역의 기존 위젯을 제거한다."""
    for child in main_area.winfo_children():
        child.destroy()


def make_button(parent, text, command, bg, fg=TEXT, font_size=10, **kwargs):
    """공통 색상과 글꼴이 적용된 버튼을 생성한다."""
    return tk.Button(
        parent, text=text, command=command, bg=bg, fg=fg,
        activebackground=kwargs.pop("activebackground", bg),
        activeforeground=fg, relief="flat", bd=0, cursor="hand2",
        font=("맑은 고딕", font_size, "bold"), **kwargs
    )


def show_error(title, message):
    """메인 스레드에서 오류 안내 대화상자를 표시한다."""
    messagebox.showerror(title, message)


# ---------------- 서버 기준 게임 타이머 ----------------
timer_label = None
detail_timer_label = None

def update_timer_labels():
    """현재 화면에 남아 있는 시간 표시를 서버의 남은 시간으로 갱신한다."""
    value = clock_text(state["remaining"])
    for label in (timer_label, detail_timer_label):
        if label is not None and label.winfo_exists():
            label.config(text=value)

# ---------------- 대기실 ----------------
def show_lobby():
    """서버 연결 안내와 게임 시작 버튼이 있는 대기 화면을 표시한다."""
    state["screen"] = "lobby"
    clear_main()

    left = tk.Frame(main_area, bg=WHITE, highlightbackground=LINE, highlightthickness=1)
    left.pack(side="left", fill="both", expand=True, padx=(0, 12))
    right = tk.Frame(main_area, bg=PANEL, width=300, highlightbackground=LINE, highlightthickness=1)
    right.pack(side="right", fill="y")
    right.pack_propagate(False)

    header = tk.Frame(left, bg="#E7E9ED", height=64)
    header.pack(fill="x", padx=10, pady=10)
    header.pack_propagate(False)
    tk.Label(header, text="주식 투자 게임 대기실", bg="#E7E9ED", fg=TEXT,
             font=("맑은 고딕", 17, "bold")).pack(side="left", padx=16, pady=15)
    tk.Label(header, text="기본 시장", bg="#E7E9ED", fg=MUTED,
             font=("맑은 고딕", 10, "bold")).pack(side="right", padx=16)

    tk.Label(left, text="거래 시작 가이드", bg=WHITE, fg=TEXT,
             font=("맑은 고딕", 11, "bold")).pack(anchor="w", padx=20, pady=(8, 4))
    slots = tk.Frame(left, bg=WHITE)
    slots.pack(fill="x", padx=14, pady=4)
    slots.columnconfigure(0, weight=1)
    slots.columnconfigure(1, weight=1)
    players = [
        ("STEP 01", "게임 시작", "20분 동안 1,000만 원으로 투자", True),
        ("STEP 02", "종목 선택", "현재가 · 5초봉 · 실제 호가 확인", True),
        ("STEP 03", "매수 / 매도", "지정가 또는 시장가로 주문", True),
        ("STEP 04", "손익 확인", "내 계좌에서 자산과 주문 관리", True),
    ]
    for index, (number, name, subtitle, occupied) in enumerate(players):
        card_bg = "#F8FAFC" if occupied else "#F0F1F3"
        card = tk.Frame(slots, bg=card_bg, highlightbackground=LINE,
                        highlightthickness=1, height=142)
        card.grid(row=index // 2, column=index % 2, padx=7, pady=7, sticky="nsew")
        card.grid_propagate(False)
        tk.Label(card, text=number, bg=card_bg, fg=MUTED,
                 font=("맑은 고딕", 9, "bold")).pack(anchor="w", padx=12, pady=(10, 0))
        tk.Label(card, text=f"{index + 1:02d}", bg=card_bg,
                 fg=TEXT if occupied else "#9AA0A6",
                 font=("맑은 고딕", 30, "bold")).pack()
        tk.Label(card, text=name, bg=card_bg, fg=TEXT if occupied else MUTED,
                 font=("맑은 고딕", 11, "bold")).pack()
        tk.Label(card, text=subtitle, bg=card_bg, fg=MUTED,
                 font=("맑은 고딕", 9)).pack(pady=(3, 0))

    info = tk.Frame(left, bg="#F0F1F3", highlightbackground=LINE, highlightthickness=1)
    info.pack(fill="both", expand=True, padx=14, pady=12)
    tk.Label(info, text="대기실 안내", bg="#E7E9ED", fg=TEXT,
             font=("맑은 고딕", 10, "bold"), anchor="w", padx=12, pady=8).pack(fill="x")
    tk.Label(info,
             text="[시스템] 모의 주식 투자 게임 대기실입니다.\n"
                  "[안내] 게임 시작 시 서버에 접속해 새 계좌를 생성합니다.\n"
                  "[안내] 차트는 최근 5,000건의 실제 체결을 표시합니다.\n"
                  "[안내] Bot 관리에서 추가를 예약하거나 실행 중인 Bot을 관리하세요.",
             bg="#F0F1F3", fg="#42464D", justify="left", anchor="nw",
             font=("맑은 고딕", 9), padx=14, pady=12).pack(fill="both", expand=True)

    if connection_note:
        tk.Label(info, text=connection_note, bg='#F0F1F3', fg=TEXT, anchor='w', justify='left',
                 wraplength=550, padx=14, pady=8).pack(fill='x')

    if state['connected'] and not (state.get('game_status') or {}).get('ended'):
        tk.Label(info, text='메인화면에서도 게임은 유지됩니다. 거래 화면으로 돌아가거나 상단에서 일시정지·종료하세요.',
                 bg='#F0F1F3', fg=BUY_BLUE, wraplength=600, font=('맑은 고딕', 9, 'bold')).pack(padx=14, pady=8)

    tk.Label(right, text="게임 설정", bg=PANEL, fg=TEXT,
             font=("맑은 고딕", 15, "bold")).pack(anchor="w", padx=16, pady=(20, 14))
    settings = tk.Frame(right, bg=WHITE, highlightbackground=LINE, highlightthickness=1)
    settings.pack(fill="x", padx=12)
    for label, value in [("게임 모드", "모의 주식 투자"), ("거래 상대", "사용자 + 자동 Bot"),
                         ("시작 자금", "10,000,000원"), ("게임 시간", "20분"), ("종목 수", "5개")]:
        row = tk.Frame(settings, bg=WHITE)
        row.pack(fill="x", padx=12, pady=9)
        tk.Label(row, text=label, bg=WHITE, fg=MUTED, font=("맑은 고딕", 9)).pack(side="left")
        tk.Label(row, text=value, bg=WHITE, fg=TEXT,
                 font=("맑은 고딕", 9, "bold")).pack(side="right")

    tk.Label(right, text="참가자 관리", bg=PANEL, fg=TEXT,
             font=("맑은 고딕", 11, "bold")).pack(anchor="w", padx=16, pady=(22, 8))
    make_button(right, "＋  Bot 추가 / 관리", open_bot_panel,
                "#E5E7EB", TEXT, 11).pack(fill="x", padx=14, ipady=9)
    ended = (state.get('game_status') or {}).get('ended', False)
    if ended:
        tk.Label(right, text='게임이 종료되었습니다.\n새 게임을 시작하거나 결과를 확인하세요.', bg=PANEL, fg=SELL_RED,
                 font=('맑은 고딕', 10), wraplength=260).pack(padx=14, pady=10)
        make_button(right, '↻ 새 게임 시작', request_new_game, GREEN, TEXT, 12).pack(fill='x', padx=14, ipady=8)
    button_text = '최종 결과 보기' if ended else '거래 화면으로 돌아가기' if state['connected'] else '▶  20분 게임 시작'
    if not state['connected']:
        if state.get('recovery'):
            make_button(right, '이전 방 다시 연결', reconnect_room, GREEN).pack(fill='x', padx=14, pady=4)
        make_button(right, '방 만들기', enter_room, GREEN).pack(fill='x', padx=14, pady=6, ipady=6)
        make_button(right, '방 코드로 참가', lambda: enter_room(True), '#E7F0FC').pack(fill='x', padx=14, ipady=6)
        button_text = '기본 시장 빠른 시작'
    make_button(right, button_text, continue_game_screen,
                GREEN, "#172017", 16, activebackground=GREEN_ACTIVE
                ).pack(side="bottom", fill="x", padx=14, pady=18, ipady=13)


def begin_server_connection(room_request=None):
    """중복 연결을 방지하고 사용자 요청으로 서버 연결을 시작한다."""
    if state["network"] is not None:
        return
    status_text.config(text="● 서버 연결 중...")
    connection = MarketConnection(server_host, server_port, room_request)
    state["network"] = connection
    connection.start()


def poll_network_events():
    """메인 스레드에서만 네트워크 결과를 읽고 Tkinter 화면을 갱신한다."""
    network = state.get("network")
    if network is not None:
        for _ in range(100):
            if state.get("network") is not network:
                break
            try:
                kind, payload = network.events.get_nowait()
            except queue.Empty:
                break
            if kind == "connected":
                on_connected(*payload)
            elif kind == 'recovery':
                state['recovery'] = payload
            elif kind == "update":
                state['bots'] = payload.get('bots', [])
                state['ranking'] = payload.get('ranking', [])
                if payload["stock_code"] != state.get("selected_stock_code"):
                    payload["book"] = {"asks": [], "bids": []}
                on_market_update(payload["stocks"], payload["trades"], payload["account"],
                                 payload["book"], payload["game_status"], payload["orders"])
                refresh_bot_views()
                update_game_controls()
            elif kind == "order":
                on_order_result(*payload)
            elif kind == 'bot':
                result, error = payload
                if error:
                    show_error('Bot 설정 실패', error)
                else:
                    status_text.config(text='● Bot 설정을 서버에 반영했습니다')
            elif kind == 'game':
                on_game_control_result(*payload)
            elif kind == "error":
                on_network_error(payload)
    if root.winfo_exists():
        root.after(50, poll_network_events)


def on_connected(account, game_status):
    """서버가 발급한 계좌와 게임 상태를 반영하고 계좌 화면으로 이동한다."""
    state["connected"] = True
    if game_status.get('room_id') == 'default':
        state.pop('recovery', None)
    state["account"] = account
    state["game_status"] = game_status
    state["remaining"] = game_status.get("remaining_seconds", GAME_DURATION)
    state["game_start_epoch"] = game_status.get("started_at")
    state["game_end_handled"] = False
    status_text.config(text=f'● 서버 연결 완료 · {account["account_id"]}')
    pending = [] if game_status.get('ended') or not game_status.get('is_host', True) else list(state['pending_bots'])
    state['pending_bots'].clear()
    for spec in pending:
        send_bot_command('ADD_BOT', spec)
    if game_status.get('started'):
        show_account_dashboard()
    else:
        show_lobby()
    update_timer_labels()
    update_game_controls()


def on_game_control_result(result, error):
    """서버의 제어 결과를 반영하고 종료 정산 표시는 이어지는 스냅샷에서 갱신한다."""
    global game_control_pending
    game_control_pending = False
    if error:
        show_error('게임 제어 실패', error)
    else:
        if result.get('game_id') != (state.get('game_status') or {}).get('game_id'):
            status_text.config(text='● 새 게임의 계좌와 시장 정보를 불러오는 중...')
            return
        started_now = result.get('started') and not (state.get('game_status') or {}).get('started')
        state['game_status'] = result
        state['remaining'] = result['remaining_seconds']
        if started_now and state['screen'] == 'lobby':
            show_account_dashboard()
        update_timer_labels()
    update_game_controls()


def on_network_error(error):
    """기존 연결을 정리하고 재시도할 수 있도록 대기 화면과 오류를 표시한다."""
    status_text.config(text="● 서버 연결 오류")
    network = state.get("network")
    if network is not None:
        network.close()
    state["network"] = None
    state["connected"] = False
    if error.startswith('RECOVERY_EXPIRED:'):
        state.pop('recovery', None)
    reservations = list(state['pending_bots'])
    clear_previous_game_view()
    state.update(game_status=None, account=None, stocks=[], trades=[], orders=[],
                 bots=[], ranking=[], remaining=GAME_DURATION, pending_bots=reservations)
    refresh_bot_views()
    global game_control_pending
    game_control_pending = False
    update_game_controls()
    show_lobby()
    show_error("서버 연결 실패", f"서버에 연결하거나 요청을 처리하지 못했습니다.\n\n{error}\n\n먼저 별도 터미널에서 python -m server.main 을 실행해 주세요.")


def finish_game_from_server():
    """종료 후 연결과 최종 기록을 유지하고 계좌 결과 화면으로 이동한다."""
    if state["game_end_handled"]:
        return
    state["game_end_handled"] = True
    state["remaining"] = 0
    status_text.config(text="● 서버가 게임 종료를 확정했습니다")
    show_account_dashboard()
    update_game_controls()
    show_end_popup()


def on_market_update(stocks_data, trades_data, account_data, book_data=None,
                     game_status=None, orders_data=None):
    """동일 시점의 서버 스냅샷을 저장하고 현재 화면 또는 게임 종료 상태를 갱신한다."""
    changed = (game_status is not None and (state.get('game_status') or {}).get('game_id') is not None
               and game_status.get('game_id') != state['game_status'].get('game_id'))
    if changed:
        clear_previous_game_view()
    state["stocks"] = stocks_data
    state["trades"] = trades_data
    state["account"] = account_data
    if orders_data is not None:
        state["orders"] = orders_data
    if isinstance(book_data, dict):
        state["book"] = book_data
    if isinstance(game_status, dict):
        started_now = game_status.get('started') and not (state.get('game_status') or {}).get('started')
        state["game_status"] = game_status
        state["remaining"] = game_status.get("remaining_seconds", state["remaining"])
        state["game_start_epoch"] = game_status.get("started_at")
        update_timer_labels()
        update_game_controls()
        if game_status.get("ended") and not state["game_end_handled"]:
            finish_game_from_server()
            return
        if started_now and state['screen'] == 'lobby':
            show_account_dashboard()
    if changed:
        show_account_dashboard()
        update_game_controls()
        status_text.config(text=f"● 새 게임 #{game_status['game_id']} · 초기 자금으로 다시 시작합니다")
        return
    if state["screen"] == "dashboard":
        refresh_dashboard()
    elif state["screen"] == "list":
        refresh_stock_tree()
        if cash_summary_label is not None and cash_summary_label.winfo_exists():
            available = account_data.get("available_cash", account_data.get("cash", 0))
            cash_summary_label.config(text=f"주문 가능 현금  {won(available)}")
    elif state["screen"] == "detail":
        refresh_detail()


def on_order_result(result, error):
    """주문 또는 취소 응답의 체결량과 상태를 사용자에게 알린다."""
    if error:
        show_error("주문 실패", error)
        return
    filled = result.get("filled_quantity", 0)
    requested = result.get("quantity", 0)
    status = result.get("status", "")
    messagebox.showinfo("주문 결과",
                        f"주문 수량: {requested:,}주\n체결 수량: {filled:,}주\n상태: {status}\n\n실제 서버의 주문 처리 결과입니다.")


# ---------------- 내 계좌 대시보드 ----------------
dashboard_total_label = None
dashboard_cash_label = None
dashboard_return_label = None
holdings_tree = None
orders_tree = None


def refresh_dashboard():
    """서버 계좌 스냅샷과 내 주문 내역으로 대시보드를 갱신한다."""
    if state["screen"] != "dashboard":
        return

    account = state.get("account") or {}
    stocks_by_code = {item["code"]: item for item in state.get("stocks", [])}

    if dashboard_total_label is not None and dashboard_total_label.winfo_exists():
        dashboard_total_label.config(
            text=won(account.get("total_equity", 0)), fg=profit_color(account.get('total_profit', 0))
        )
    if dashboard_return_label is not None and dashboard_return_label.winfo_exists():
        profit = account.get('total_profit', 0)
        dashboard_return_label.config(text=f"원금 대비 {profit:+,}원  ({account.get('return_percent', 0):+.2f}%)",
                                      fg=profit_color(profit))

    if dashboard_cash_label is not None and dashboard_cash_label.winfo_exists():
        dashboard_cash_label.config(text=f"보유 현금 {won(account.get('cash', 0))}  ·  주문 가능 {won(account.get('available_cash', 0))}")

    if holdings_tree is not None and holdings_tree.winfo_exists():
        for item in holdings_tree.get_children():
            holdings_tree.delete(item)
        holdings = account.get("holdings", {})
        for code, quantity in holdings.items():
            quantity = int(quantity or 0)
            if quantity <= 0:
                continue
            stock = stocks_by_code.get(code, {})
            name = stock.get("name", code)
            price = int(stock.get("last_price", 0))
            value = price * quantity
            position = account.get('positions', {}).get(code, {})
            profit = position.get('profit', 0)
            tag = 'gain' if profit > 0 else 'loss' if profit < 0 else 'flat'
            holdings_tree.insert(
                "", "end", iid=code,
                values=(name, f"{quantity:,}주", f"{position.get('average_price', 0):,.2f}원",
                        won(price), won(value), f"{profit:+,.2f}원", f"{position.get('return_percent', 0):+.2f}%"),
                tags=(tag,)
            )

    if orders_tree is not None and orders_tree.winfo_exists():
        selection = orders_tree.selection()
        scroll_position = orders_tree.yview()[0]
        for item in orders_tree.get_children():
            orders_tree.delete(item)
        # 최근 주문이 위에 오도록 역순으로 표시한다.
        for order in reversed(state.get("orders", [])):
            code = order.get("stock_code", "")
            stock = stocks_by_code.get(code, {})
            name = stock.get("name", code)
            side = "매수" if order.get("side") == "BUY" else "매도"
            order_type = "시장가" if order.get("order_type") == "MARKET" else "지정가"
            quantity = int(order.get("quantity", 0))
            filled = int(order.get("filled_quantity", quantity - int(order.get("remaining_quantity", 0))))
            price = order.get("price")
            price_text = "시장가" if price is None else won(price)
            status_map = {
                "OPEN": "대기 중", "PARTIAL": "일부 체결",
                "FILLED": "체결 완료", "CANCELLED": "취소",
            }
            status = status_map.get(order.get("status"), order.get("status", ""))
            iid = order["order_id"]
            orders_tree.insert(
                "", "end", iid=iid,
                values=(side, name, order_type, f"{quantity:,}주",
                        f"{filled:,}주", price_text, status)
            )
        orders_tree.selection_set([item for item in selection if orders_tree.exists(item)])
        orders_tree.yview_moveto(scroll_position)


def cancel_selected_order():
    """계좌 화면에서 선택한 미체결 주문을 서버에 취소 요청한다."""
    if state["network"] is None or not state["connected"]:
        show_error("취소 불가", "서버에 연결해 주세요.")
        return
    selected = orders_tree.selection()
    if not selected:
        messagebox.showinfo("주문 선택", "취소할 주문을 선택해 주세요.")
        return
    order = next((o for o in state["orders"] if o["order_id"] == selected[0]), None)
    if not order or order["status"] not in ("OPEN", "PARTIAL"):
        show_error("취소 불가", "미체결 또는 부분 체결 주문만 취소할 수 있습니다.")
        return
    state['network'].cancel_order(selected[0], (state.get('game_status') or {}).get('game_id'))


def show_account_dashboard():
    """게임 중 첫 화면: 총자산, 보유 주식, 주문 내역을 보여준다."""
    global timer_label, detail_timer_label
    global dashboard_total_label, dashboard_cash_label
    global dashboard_return_label
    global holdings_tree, orders_tree

    state["screen"] = "dashboard"
    clear_main()
    detail_timer_label = None
    dashboard_total_label = None
    dashboard_cash_label = None
    holdings_tree = None
    orders_tree = None

    panel = tk.Frame(main_area, bg=WHITE, highlightbackground=LINE, highlightthickness=1)
    panel.pack(fill="both", expand=True)

    timer_panel = tk.Frame(panel, bg="#F7F8FA")
    timer_panel.pack(fill="x", padx=14, pady=(12, 8))
    tk.Label(timer_panel, text="남은 게임 시간", bg="#F7F8FA", fg=MUTED,
             font=("맑은 고딕", 9)).pack(side="left", padx=(12, 8), pady=8)
    timer_label = tk.Label(timer_panel, text=clock_text(state["remaining"]),
                           bg="#F7F8FA", fg=TEXT, font=("맑은 고딕", 16, "bold"))
    timer_label.pack(side="left", pady=4)

    account = state.get("account") or {}
    summary = tk.Frame(panel, bg=WHITE)
    summary.pack(fill="x", padx=18, pady=(8, 12))
    tk.Label(summary, text="총 평가 자산", bg=WHITE, fg=MUTED,
             font=("맑은 고딕", 11, "bold")).pack(anchor="w")
    dashboard_total_label = tk.Label(
        summary, text=won(account.get("total_equity", 0)),
        bg=WHITE, fg=TEXT, font=("맑은 고딕", 27, "bold")
    )
    dashboard_total_label.pack(anchor="w", pady=(3, 0))
    dashboard_return_label = tk.Label(summary, bg=WHITE, font=('맑은 고딕', 12, 'bold'))
    dashboard_return_label.pack(anchor='w', pady=2)
    dashboard_cash_label = tk.Label(summary, bg=WHITE, fg=MUTED, font=("맑은 고딕", 10))
    dashboard_cash_label.pack(anchor="w", pady=4)

    holdings_header = tk.Frame(panel, bg=WHITE)
    holdings_header.pack(fill="x", padx=18, pady=(4, 5))
    tk.Label(holdings_header, text="내가 보유한 주식", bg=WHITE, fg=TEXT,
             font=("맑은 고딕", 14, "bold")).pack(side="left")
    make_button(holdings_header, "주식 종목 목록 보기  →", show_stock_list,
                "#E7F0FC", BUY_BLUE, 9).pack(side="right", ipady=5, ipadx=9)

    holdings_frame = tk.Frame(panel, bg=WHITE)
    holdings_frame.pack(fill="both", expand=True, padx=14, pady=(0, 8))
    holdings_columns = ("name", "quantity", "average", "price", "value", "profit", "return")
    holdings_tree = ttk.Treeview(
        holdings_frame, columns=holdings_columns, show="headings",
        style="Market.Treeview", selectmode="browse", height=4
    )
    for col, title, width, anchor in [
        ("name", "종목명", 130, "w"), ("quantity", "보유 수량", 80, "e"),
        ("average", "평균 매입가", 125, "e"), ("price", "현재가", 110, "e"),
        ("value", "평가 금액", 135, "e"), ("profit", "평가 손익", 140, "e"),
        ("return", "수익률", 90, "e")
    ]:
        holdings_tree.heading(col, text=title)
        holdings_tree.column(col, width=width, anchor=anchor)
    holdings_tree.tag_configure('gain', foreground=UP_RED)
    holdings_tree.tag_configure('loss', foreground=DOWN_BLUE)
    holdings_tree.tag_configure('flat', foreground=TEXT)
    holdings_scroll = ttk.Scrollbar(holdings_frame, orient="vertical", command=holdings_tree.yview)
    holdings_scroll.pack(side="right", fill="y")
    holdings_tree.configure(yscrollcommand=holdings_scroll.set)
    holdings_tree.pack(side="left", fill="both", expand=True)

    orders_header = tk.Frame(panel, bg=WHITE)
    orders_header.pack(fill="x", padx=18, pady=(8, 5))
    tk.Label(orders_header, text="주문 내역", bg=WHITE, fg=TEXT,
             font=("맑은 고딕", 14, "bold")).pack(side="left")
    tk.Label(orders_header, text="최근 주문부터 표시", bg=WHITE, fg=MUTED,
             font=("맑은 고딕", 8)).pack(side="right")

    orders_frame = tk.Frame(panel, bg=WHITE)
    orders_frame.pack(fill="both", expand=True, padx=14, pady=(0, 10))
    order_columns = ("side", "name", "type", "quantity", "filled", "price", "status")
    orders_tree = ttk.Treeview(
        orders_frame, columns=order_columns, show="headings",
        style="Market.Treeview", selectmode="browse", height=5
    )
    for col, title, width, anchor in [
        ("side", "구분", 70, "center"), ("name", "종목", 150, "w"),
        ("type", "주문", 85, "center"), ("quantity", "주문 수량", 105, "e"),
        ("filled", "체결 수량", 105, "e"), ("price", "주문 가격", 130, "e"),
        ("status", "상태", 100, "center")
    ]:
        orders_tree.heading(col, text=title)
        orders_tree.column(col, width=width, anchor=anchor)
    orders_scroll = ttk.Scrollbar(orders_frame, orient="vertical", command=orders_tree.yview)
    orders_scroll.pack(side="right", fill="y")
    orders_tree.configure(yscrollcommand=orders_scroll.set)
    orders_tree.pack(side="left", fill="both", expand=True)
    make_button(panel, "선택한 미체결 주문 취소", cancel_selected_order,
                "#E7F0FC", BUY_BLUE, 10).pack(anchor="e", padx=18, pady=(0, 10))

    refresh_dashboard()


# ---------------- 주식 목록 ----------------
stock_tree = None
cash_summary_label = None


def refresh_stock_tree():
    """종목별 현재가, 초기 가격 대비 등락률, 거래량을 목록에 반영한다."""
    if stock_tree is None or not stock_tree.winfo_exists():
        return
    for stock in state["stocks"]:
        code = stock["code"]
        values = (stock["name"], code, won(stock["last_price"]),
                  f'{(stock["last_price"] / stock["initial_price"] - 1) * 100:+.2f}%',
                  f'{stock["volume"]:,}주')
        if stock_tree.exists(code):
            stock_tree.item(code, values=values)
        else:
            stock_tree.insert("", "end", iid=code, values=values)


def show_stock_list():
    """거래 가능한 종목 목록과 상세 화면 이동 버튼을 표시한다."""
    global timer_label, detail_timer_label, stock_tree, cash_summary_label
    state["screen"] = "list"
    clear_main()
    detail_timer_label = None

    panel = tk.Frame(main_area, bg=WHITE, highlightbackground=LINE, highlightthickness=1)
    panel.pack(fill="both", expand=True)

    timer_panel = tk.Frame(panel, bg="#F7F8FA")
    timer_panel.pack(fill="x", padx=14, pady=14)
    tk.Label(timer_panel, text="남은 게임 시간", bg="#F7F8FA", fg=MUTED,
             font=("맑은 고딕", 10)).pack(side="left", padx=(14, 10), pady=10)
    timer_label = tk.Label(timer_panel, text=clock_text(state["remaining"]),
                           bg="#F7F8FA", fg=TEXT, font=("맑은 고딕", 20, "bold"))
    timer_label.pack(side="left", pady=5)

    tk.Label(panel, text="주식 목록", bg=WHITE, fg=TEXT,
             font=("맑은 고딕", 17, "bold")).pack(anchor="w", padx=18, pady=(2, 12))

    summary = tk.Frame(panel, bg=WHITE)
    summary.pack(fill="x", padx=18, pady=(0, 8))
    account = state["account"] or {}
    cash = account.get("available_cash", account.get("cash", 0))
    cash_summary_label = tk.Label(summary, text=f"주문 가능 현금  {won(cash)}",
                                  bg=WHITE, fg=MUTED, font=("맑은 고딕", 9))
    cash_summary_label.pack(side="left")

    table_frame = tk.Frame(panel, bg=WHITE)
    table_frame.pack(fill="both", expand=True, padx=14, pady=(0, 12))
    columns = ("name", "code", "price", "change", "volume")
    stock_tree = ttk.Treeview(table_frame, columns=columns, show="headings",
                              style="Market.Treeview", selectmode="browse", height=8)
    for col, title, width, anchor in [
        ("name", "종목명", 220, "w"), ("code", "종목 코드", 140, "center"),
        ("price", "현재가", 190, "e"), ("change", "등락률", 130, "e"),
        ("volume", "누적 거래량", 130, "e")]:
        stock_tree.heading(col, text=title)
        stock_tree.column(col, width=width, anchor=anchor)
    stock_tree.pack(fill="both", expand=True)
    refresh_stock_tree()

    tk.Label(panel, text="종목을 선택한 뒤 상세 보기 버튼을 누르거나 더블클릭하세요.",
             bg=WHITE, fg=MUTED, font=("맑은 고딕", 9)).pack(anchor="w", padx=18, pady=(0, 8))
    buttons = tk.Frame(panel, bg=WHITE)
    buttons.pack(fill="x", padx=14, pady=(0, 14))

    def open_selected(event=None):
        """선택한 종목의 상세 화면을 열고 미선택 시 안내한다."""
        selection = stock_tree.selection() if stock_tree and stock_tree.winfo_exists() else ()
        if not selection:
            messagebox.showwarning("종목 선택", "먼저 종목을 선택해 주세요.")
            return
        stock = next((item for item in state["stocks"] if item["code"] == selection[0]), None)
        if stock:
            show_stock_detail(stock["code"])

    stock_tree.bind("<Double-1>", open_selected)
    make_button(buttons, "← 내 계좌로 돌아가기", show_account_dashboard,
                "#E5E7EB", TEXT, 9).pack(side="left", ipady=7, ipadx=10)
    make_button(buttons, "종목 상세 보기  →", open_selected,
                "#E7E9ED", TEXT, 10).pack(side="right", ipady=8, ipadx=18)


# ---------------- 실제 체결로 5초봉 생성 ----------------
def build_trade_bars(stock_code, interval_seconds=CHART_INTERVAL_SECONDS):
    """실제 체결을 지정한 초 간격으로 집계하며 거래가 없는 봉은 생성하지 않는다."""
    start = state["game_start_epoch"]
    if start is None:
        return []
    grouped = {}
    for trade in sorted(state["trades"], key=lambda t: t.get("timestamp", 0)):
        if trade.get("stock_code") != stock_code:
            continue
        timestamp = trade.get("timestamp")
        if timestamp is None or timestamp < start:
            continue
        elapsed = trade.get('game_elapsed_seconds')
        minute_index = int((timestamp - start if elapsed is None else elapsed) // interval_seconds)
        if not 0 <= minute_index < GAME_DURATION // interval_seconds:
            continue
        bucket = grouped.setdefault(minute_index, {
            "open": trade["price"], "high": trade["price"],
            "low": trade["price"], "close": trade["price"],
            "volume": 0, "trades": 0,
        })
        bucket["high"] = max(bucket["high"], trade["price"])
        bucket["low"] = min(bucket["low"], trade["price"])
        bucket["close"] = trade["price"]
        bucket["volume"] += trade["quantity"]
        bucket["trades"] += 1
    return sorted(grouped.items())


def draw_trade_chart(canvas, stock_code):
    """실제 체결의 5초봉과 거래량을 최근 5분 범위에 그린다."""
    canvas.delete("all")
    width = max(canvas.winfo_width(), 620)
    height = max(canvas.winfo_height(), 300)
    bars = build_trade_bars(stock_code)
    elapsed = (state.get('game_status') or {}).get('elapsed_seconds', 0)
    latest = max(int(elapsed // CHART_INTERVAL_SECONDS), bars[-1][0] if bars else 0)
    latest = min(latest, GAME_DURATION // CHART_INTERVAL_SECONDS - 1)
    first = max(0, latest - 59)
    bars = [(index, bar) for index, bar in bars if first <= index < first + 60]

    left, right, top, bottom = 22, 86, 24, 68
    plot_w = width - left - right
    plot_h = height - top - bottom

    if not bars:
        canvas.create_text(width / 2, height / 2 - 12,
                           text="아직 체결된 거래가 없습니다.",
                           fill=TEXT, font=("맑은 고딕", 14, "bold"))
        canvas.create_text(width / 2, height / 2 + 18,
                           text="실제 주문이 체결되면 5초 단위 캔들이 표시됩니다. Bot 실행 상태를 확인하세요.",
                           fill=MUTED, font=("맑은 고딕", 9))
        return

    prices = [bar[key] for _, bar in bars for key in ("high", "low")]
    low, high = min(prices), max(prices)
    padding = (high - low) * 0.12 if high > low else max(1, high * 0.01)
    low -= padding
    high += padding

    def y(value):
        """가격을 차트 영역의 세로 좌표로 변환한다."""
        return top + (high - value) / (high - low) * plot_h

    # 가격 격자
    for i in range(5):
        yy = top + plot_h * i / 4
        canvas.create_line(left, yy, left + plot_w, yy, fill=GRID)
        value = high - (high - low) * i / 4
        canvas.create_text(left + plot_w + 8, yy, text=f"{int(value):,}",
                           anchor="w", fill=MUTED, font=("맑은 고딕", 8))

    # 게임 경과 시간의 5초 구간을 x축으로 사용하며 무체결 구간은 비워 둔다.
    slot_w = plot_w / 60
    body_w = max(4, slot_w * 0.55)
    for minute_index, bar in bars:
        x = left + slot_w * (minute_index - first + 0.5)
        color = UP_RED if bar["close"] >= bar["open"] else DOWN_BLUE
        canvas.create_line(x, y(bar["high"]), x, y(bar["low"]), fill=color, width=2)
        y_open, y_close = y(bar["open"]), y(bar["close"])
        if abs(y_close - y_open) < 2:
            y_close = y_open + 2
        canvas.create_rectangle(x - body_w / 2, min(y_open, y_close),
                                x + body_w / 2, max(y_open, y_close),
                                fill=color, outline=color)

    # 각 막대는 해당 5초 구간에서 실제 체결된 주식 수이다.
    volume_top = top + plot_h + 15
    volume_height = 28
    max_volume = max(bar["volume"] for _, bar in bars) or 1
    canvas.create_line(left, volume_top, left + plot_w, volume_top, fill=GRID)
    canvas.create_text(left, volume_top + volume_height + 7,
                       text="거래량", anchor="w", fill=MUTED,
                       font=("맑은 고딕", 8))
    for minute_index, bar in bars:
        x = left + slot_w * (minute_index - first + 0.5)
        bar_h = volume_height * bar["volume"] / max_volume
        color = UP_RED if bar["close"] >= bar["open"] else DOWN_BLUE
        canvas.create_rectangle(x - body_w / 2, volume_top + volume_height - bar_h,
                                x + body_w / 2, volume_top + volume_height,
                                fill=color, outline=color)

    for slot in (0, 10, 20, 30, 40, 50, 59):
        x = left + slot_w * (slot + 0.5)
        label = clock_text((first + slot) * CHART_INTERVAL_SECONDS)
        canvas.create_text(x, height - 10, text=label,
                           fill=MUTED, font=("맑은 고딕", 8))

    canvas.create_text(left, 8, text="실제 체결 5초봉 · 최근 5분 · 게임 경과 시간 / 거래량",
                       anchor="nw", fill=MUTED, font=("맑은 고딕", 9))


# ---------------- 종목 상세 화면 및 주문 ----------------
detail_labels = {}
chart_canvas = None
book_frame = None
detail_content = None


def refresh_detail():
    """선택 종목의 시세, 거래 가능 자산, 차트 또는 호가를 갱신한다."""
    code = state["selected_stock_code"]
    stock = next((s for s in state["stocks"] if s["code"] == code), None)
    if stock is None:
        return
    price = stock["last_price"]
    change = (price / stock["initial_price"] - 1) * 100
    detail_labels["price"].config(text=won(price))
    detail_labels["change"].config(text=f"초기 가격 대비 {change:+.2f}%",
                                    fg=UP_RED if change >= 0 else DOWN_BLUE)
    detail_labels["volume"].config(text=f'누적 거래량 {stock["volume"]:,}주')
    if "assets" in detail_labels and detail_labels["assets"].winfo_exists():
        account = state.get("account") or {}
        detail_labels["assets"].config(text=f"주문 가능 현금 {won(account.get('available_cash', 0))}  ·  매도 가능 {account.get('available_shares', {}).get(code, 0):,}주")
    if chart_canvas is not None and chart_canvas.winfo_exists():
        draw_trade_chart(chart_canvas, code)
    if book_frame is not None and book_frame.winfo_exists():
        render_order_book()


def render_order_book():
    """서버가 반환한 실제 최우선 매수·매도 호가를 각 3단계 표시한다."""
    if book_frame is None or not book_frame.winfo_exists():
        return
    for child in book_frame.winfo_children():
        child.destroy()

    code = state["selected_stock_code"]
    stock = next((item for item in state["stocks"] if item["code"] == code), None)
    if stock is None:
        return
    current = int(stock["last_price"])
    book = state.get("book") or {}
    ask_levels = [(int(row["price"]), int(row["quantity"]))
                  for row in reversed(book.get("asks", [])[:3])]
    bid_levels = [(int(row["price"]), int(row["quantity"]))
                  for row in book.get("bids", [])[:3]]
    max_ask = max([qty for _, qty in ask_levels] or [0]) or 1
    max_bid = max([qty for _, qty in bid_levels] or [0]) or 1

    header = tk.Frame(book_frame, bg="#EAF3FC")
    header.pack(fill="x", padx=12, pady=(12, 6))
    tk.Label(header, text="매도 잔량", bg="#EAF3FC", fg=DOWN_BLUE,
             font=("맑은 고딕", 10, "bold"), width=18).pack(side="left", padx=8, pady=8)
    tk.Label(header, text="호가", bg="#EAF3FC", fg=TEXT,
             font=("맑은 고딕", 10, "bold"), width=18).pack(side="left", expand=True)
    tk.Label(header, text="매수 잔량", bg="#EAF3FC", fg=UP_RED,
             font=("맑은 고딕", 10, "bold"), width=18).pack(side="right", padx=8, pady=8)

    def add_level(price, quantity, side):
        """매수·매도 호가 또는 현재가 한 행을 화면에 추가한다."""
        row = tk.Frame(book_frame, bg=WHITE, height=43)
        row.pack(fill="x", padx=12)
        row.pack_propagate(False)
        if side == "ASK":
            qty_label = tk.Label(row, text=f"{quantity:,}주" if quantity else "—",
                                 bg=WHITE, fg=DOWN_BLUE, width=18,
                                 font=("맑은 고딕", 10, "bold"))
            qty_label.pack(side="left", padx=8)
            bar_area = tk.Frame(row, bg=WHITE, width=90)
            bar_area.pack(side="left", fill="y")
            bar_area.pack_propagate(False)
            if quantity:
                tk.Frame(bar_area, bg="#DCEBFA", width=max(3, int(84 * quantity / max_ask)), height=15).place(relx=1, rely=0.5, anchor="e")
            tk.Label(row, text=f"{price:,}원", bg="#F7F9FC", fg=DOWN_BLUE,
                     width=18, font=("맑은 고딕", 11, "bold")).pack(side="right", fill="y")
        elif side == "BID":
            tk.Label(row, text=f"{price:,}원", bg="#F7F9FC", fg=UP_RED,
                     width=18, font=("맑은 고딕", 11, "bold")).pack(side="left", fill="y")
            bar_area = tk.Frame(row, bg=WHITE, width=90)
            bar_area.pack(side="left", fill="y")
            bar_area.pack_propagate(False)
            if quantity:
                tk.Frame(bar_area, bg="#FBE0E3", width=max(3, int(84 * quantity / max_bid)), height=15).place(relx=0, rely=0.5, anchor="w")
            tk.Label(row, text=f"{quantity:,}주" if quantity else "—",
                     bg=WHITE, fg=UP_RED, width=18,
                     font=("맑은 고딕", 10, "bold")).pack(side="right", padx=8)
        else:
            tk.Label(row, text="현재가", bg=WHITE, fg=MUTED, width=18,
                     font=("맑은 고딕", 9)).pack(side="left", padx=8)
            tk.Label(row, text=f"{price:,}원", bg="#EAF5EC", fg=TEXT,
                     width=18, font=("맑은 고딕", 13, "bold")).pack(side="left", expand=True, fill="y")
            tk.Label(row, text="기준 가격", bg=WHITE, fg=MUTED, width=18,
                     font=("맑은 고딕", 9)).pack(side="right", padx=8)
        tk.Frame(book_frame, bg=GRID, height=1).pack(fill="x", padx=12)

    for price, quantity in ask_levels:
        add_level(price, quantity, "ASK")
    add_level(current, 0, "CURRENT")
    for price, quantity in bid_levels:
        add_level(price, quantity, "BID")

    footer = tk.Frame(book_frame, bg=WHITE)
    footer.pack(fill="x", padx=20, pady=12)
    tk.Label(footer, text=f"매도 대기 잔량  {sum(q for _, q in ask_levels):,}주",
             bg=WHITE, fg=DOWN_BLUE, font=("맑은 고딕", 10, "bold")).pack(side="left")
    tk.Label(footer, text=f"매수 대기 잔량  {sum(q for _, q in bid_levels):,}주",
             bg=WHITE, fg=UP_RED, font=("맑은 고딕", 10, "bold")).pack(side="right")
    tk.Label(book_frame, text="실제 최우선 매수·매도 각 3호가를 표시합니다. 주문이 없으면 해당 방향은 비어 있습니다.",
             bg=WHITE, fg=MUTED, font=("맑은 고딕", 8)).pack(anchor="w", padx=20, pady=(0, 10))


def show_detail_tab(tab_name):
    """종목 상세 영역을 차트 또는 실제 호가 화면으로 전환한다."""
    global chart_canvas, book_frame
    state["detail_tab"] = tab_name
    if detail_content is None or not detail_content.winfo_exists():
        return
    for child in detail_content.winfo_children():
        child.destroy()
    chart_canvas = None
    book_frame = None
    if tab_name == "chart":
        chart_frame = tk.Frame(detail_content, bg=WHITE)
        chart_frame.pack(fill="both", expand=True)
        chart_head = tk.Frame(chart_frame, bg=WHITE)
        chart_head.pack(fill="x", padx=14, pady=9)
        tk.Label(chart_head, text="● 실제 체결 차트", bg=WHITE, fg=BUY_BLUE,
                 font=("맑은 고딕", 10, "bold")).pack(side="left")
        tk.Label(chart_head, text="5초봉 · 최근 5분", bg=WHITE, fg=MUTED,
                 font=("맑은 고딕", 9)).pack(side="right")
        chart_canvas = tk.Canvas(chart_frame, bg=WHITE, height=300, highlightthickness=0)
        chart_canvas.pack(fill="both", expand=True, padx=5, pady=(0, 5))
        code = state["selected_stock_code"]
        chart_canvas.bind("<Configure>", lambda event: draw_trade_chart(chart_canvas, code))
        draw_trade_chart(chart_canvas, code)
    else:
        book_frame = tk.Frame(detail_content, bg=WHITE)
        book_frame.pack(fill="both", expand=True)
        render_order_book()


def show_stock_detail(stock_code):
    """종목의 시세와 주문 버튼을 표시하고 해당 종목의 호가 조회를 요청한다."""
    global timer_label, detail_timer_label, chart_canvas, book_frame, detail_content
    state["screen"] = "detail"
    state["selected_stock_code"] = stock_code
    state["book"] = {"asks": [], "bids": []}
    if state["network"] is not None:
        state["network"].commands.put(("SELECT_STOCK", stock_code))
    clear_main()
    timer_label = None
    detail_labels.clear()

    stock = next((s for s in state["stocks"] if s["code"] == stock_code), None)
    if stock is None:
        return

    nav = tk.Frame(main_area, bg=BG)
    nav.pack(fill="x", pady=(0, 8))
    make_button(nav, "← 내 계좌", show_account_dashboard, "#E5E7EB", TEXT, 9
                ).pack(side="left", ipady=6, ipadx=10)
    tk.Label(nav, text="게임 종료까지", bg=BG, fg=MUTED,
             font=("맑은 고딕", 9)).pack(side="right", padx=(0, 7))
    detail_timer_label = tk.Label(nav, text=clock_text(state["remaining"]),
                                  bg=BG, fg=TEXT, font=("맑은 고딕", 12, "bold"))
    detail_timer_label.pack(side="right")

    quote = tk.Frame(main_area, bg=WHITE)
    quote.pack(fill="x", pady=(0, 8))
    tk.Label(quote, text=f'{stock["name"]}  ({stock["code"]})', bg=WHITE,
             fg=TEXT, font=("맑은 고딕", 19, "bold")).pack(anchor="w", padx=16, pady=(12, 2))
    price_label = tk.Label(quote, text=won(stock["last_price"]), bg=WHITE,
                           fg=TEXT, font=("맑은 고딕", 27, "bold"))
    price_label.pack(anchor="w", padx=16)
    detail_labels["price"] = price_label
    change_label = tk.Label(quote, text="", bg=WHITE, fg=MUTED,
                            font=("맑은 고딕", 12, "bold"))
    change_label.pack(anchor="w", padx=16)
    detail_labels["change"] = change_label
    volume_label = tk.Label(quote, text="", bg=WHITE, fg=MUTED,
                            font=("맑은 고딕", 9))
    volume_label.pack(anchor="w", padx=16, pady=(2, 12))
    detail_labels["volume"] = volume_label

    tabs = tk.Frame(main_area, bg=WHITE, highlightbackground=LINE, highlightthickness=1)
    tabs.pack(fill="x", pady=(0, 8))
    make_button(tabs, "차트", lambda: show_detail_tab("chart"), "#E7F0FC", BUY_BLUE, 10
                ).pack(side="left", padx=3, pady=3, ipadx=14, ipady=5)
    make_button(tabs, "호가", lambda: show_detail_tab("book"), "#E7F0FC", BUY_BLUE, 10
                ).pack(side="left", padx=3, pady=3, ipadx=14, ipady=5)

    detail_content = tk.Frame(main_area, bg=WHITE,
                              highlightbackground=LINE, highlightthickness=1)
    detail_content.pack(fill="both", expand=True, pady=(0, 10))
    show_detail_tab("chart")

    order_bar = tk.Frame(main_area, bg=BG)
    order_bar.pack(fill="x")
    assets_label = tk.Label(order_bar, bg=BG, fg=MUTED, font=("맑은 고딕", 9))
    assets_label.pack(side="left", padx=8)
    detail_labels["assets"] = assets_label
    buttons = tk.Frame(order_bar, bg=BG)
    buttons.pack(side="right")
    make_button(buttons, "매도하기", lambda: open_order_dialog(stock_code, "SELL"),
                BUY_BLUE, WHITE, 13).pack(side="left", padx=5, ipady=11, ipadx=22)
    make_button(buttons, "매수하기", lambda: open_order_dialog(stock_code, "BUY"),
                SELL_RED, WHITE, 13).pack(side="left", padx=5, ipady=11, ipadx=22)
    refresh_detail()
    update_game_controls()


def open_order_dialog(stock_code, side):
    """매수·매도 종류, 수량, 지정가를 입력할 주문 대화상자를 연다."""
    status = state.get('game_status') or {}
    if status.get('paused') or status.get('ended'):
        show_error('주문 불가', '일시정지 또는 종료 상태에서는 신규 주문을 할 수 없습니다.')
        return
    stock = next((s for s in state["stocks"] if s["code"] == stock_code), None)
    if stock is None or state["network"] is None:
        show_error("주문 불가", "서버 연결이 끊겼습니다.")
        return

    dialog = tk.Toplevel(root)
    dialog.order_game_id = (state.get('game_status') or {}).get('game_id')
    dialog.title("매수 주문" if side == "BUY" else "매도 주문")
    dialog.geometry("380x380")
    dialog.resizable(False, False)
    dialog.configure(bg=WHITE)
    dialog.transient(root)
    dialog.grab_set()

    tk.Label(dialog, text=f'{stock["name"]} ({stock_code})', bg=WHITE,
             fg=TEXT, font=("맑은 고딕", 14, "bold")).pack(anchor="w", padx=20, pady=(18, 4))
    tk.Label(dialog, text=f'현재가: {won(stock["last_price"])}', bg=WHITE,
             fg=MUTED, font=("맑은 고딕", 10)).pack(anchor="w", padx=20)

    form = tk.Frame(dialog, bg=WHITE)
    form.pack(fill="x", padx=20, pady=14)
    tk.Label(form, text="주문 종류", bg=WHITE, fg=TEXT).grid(row=0, column=0, sticky="w", pady=7)
    # 화면에는 한국어로 표시하고 서버에는 기존 MARKET/LIMIT 값을 전송한다.
    kind_var = tk.StringVar(value="시장가")
    kind_box = ttk.Combobox(form, textvariable=kind_var, values=("시장가", "지정가"),
                            state="readonly", width=16)
    kind_box.grid(row=0, column=1, sticky="ew", pady=7)
    tk.Label(form, text="수량", bg=WHITE, fg=TEXT).grid(row=1, column=0, sticky="w", pady=7)
    quantity_entry = ttk.Entry(form, width=19)
    quantity_entry.insert(0, "1")
    quantity_entry.grid(row=1, column=1, sticky="ew", pady=7)
    tk.Label(form, text="지정 가격", bg=WHITE, fg=TEXT).grid(row=2, column=0, sticky="w", pady=7)
    price_entry = ttk.Entry(form, width=19)
    price_entry.insert(0, str(stock["last_price"]))
    price_entry.grid(row=2, column=1, sticky="ew", pady=7)
    form.columnconfigure(1, weight=1)

    def update_price_state(*_):
        """지정가 주문일 때만 가격 입력란을 활성화한다."""
        price_entry.configure(state="normal" if kind_var.get() == "지정가" else "disabled")
    kind_var.trace_add("write", update_price_state)
    update_price_state()

    tk.Label(dialog, text="시장가: 현재 주문장 가격으로 즉시 체결을 시도합니다.\n"
                         "지정가: 입력한 가격 조건에 맞을 때 체결됩니다.",
             bg=WHITE, fg=MUTED, justify="left",
             font=("맑은 고딕", 8)).pack(anchor="w", padx=20)

    def submit():
        """주문 입력을 검증하고 통신 큐에 제출한 뒤 대화상자를 닫는다."""
        status = state.get('game_status') or {}
        if status.get('paused') or status.get('ended'):
            show_error('주문 불가', '게임 상태가 변경되었습니다. 재개 후 주문해 주세요.')
            dialog.destroy()
            return
        if state["network"] is None or not state["connected"]:
            show_error("주문 불가", "서버 연결이 끊겼습니다. 다시 접속해 주세요.")
            dialog.destroy()
            return
        try:
            quantity = int(quantity_entry.get())
            if quantity <= 0:
                raise ValueError
            selected_type = kind_var.get()
            order_type = "MARKET" if selected_type == "시장가" else "LIMIT"
            if order_type == "LIMIT":
                price = int(price_entry.get().replace(",", ""))
                if price <= 0:
                    raise ValueError
            else:
                price = None
        except ValueError:
            messagebox.showerror("입력 오류", "수량과 지정 가격은 1 이상의 정수여야 합니다.", parent=dialog)
            return

        data = {"stock_code": stock_code, "side": side,
                "order_type": order_type, "quantity": quantity, "price": price}
        state["network"].place_order(data, dialog.order_game_id)
        dialog.destroy()

    make_button(dialog, "주문 전송", submit, GREEN, TEXT, 11,
                activebackground=GREEN_ACTIVE).pack(fill="x", padx=20, pady=16, ipady=8)


def on_close():
    """화면 종료 전에 네트워크 종료를 요청하고 Tkinter 창을 제거한다."""
    network = state.get("network")
    if network is not None:
        network.close()
    root.destroy()




def initialize_ui(host="127.0.0.1", port=5000, *, server_note=''):
    """화면과 공통 위젯을 초기화하며 import만 할 때는 창을 생성하지 않는다."""
    global root, style, topbar, main_area, statusbar, status_text, server_host, server_port
    global bot_summary_label
    global pause_button, end_button, game_status_label, control_timer, control_hint
    global new_game_button
    global start_room_button, room_code_row, room_code, room_label, ranking_label, connection_note
    global participant_trades_button
    server_host, server_port = host, port
    connection_note = server_note
    root = tk.Tk()
    root.title("모의 주식 투자 게임")
    root.geometry("1180x840")
    root.minsize(1000, 740)
    root.configure(bg=BG)

    style = ttk.Style()
    style.theme_use("clam")
    style.configure(
        "Market.Treeview", background=WHITE, fieldbackground=WHITE,
        foreground=TEXT, rowheight=30, borderwidth=0,
        font=("맑은 고딕", 10),
    )
    style.configure(
        "Market.Treeview.Heading", background="#ECEEF1", foreground=TEXT,
        font=("맑은 고딕", 9, "bold"), relief="flat", padding=8,
    )
    style.map("Market.Treeview", background=[("selected", "#E6EEF9")],
              foreground=[("selected", TEXT)])

    # ---------------- 공통 프레임 ----------------
    topbar = tk.Frame(root, bg=WHITE, height=58)
    topbar.pack(fill="x")
    topbar.pack_propagate(False)
    tk.Label(topbar, text="STOCK ARENA", bg=WHITE, fg=TEXT,
             font=("맑은 고딕", 16, "bold")).pack(side="left", padx=22)
    tk.Label(topbar, text="모의 주식 투자 게임", bg=WHITE, fg=MUTED,
             font=("맑은 고딕", 10)).pack(side="left", padx=12)
    make_button(topbar, 'Bot 관리', open_bot_panel, GREEN, TEXT, 10).pack(side='right', padx=16, pady=10)
    bot_summary_label = tk.Label(topbar, text='Bot 0 / 0 실행', bg=WHITE, fg=MUTED,
                                font=('맑은 고딕', 10))
    bot_summary_label.pack(side='right', padx=8)
    make_button(topbar, '메인화면', return_to_main, '#E7F0FC', TEXT, 10).pack(side='right', padx=8, pady=10)
    make_button(topbar, '최근 경기 결과', show_recent_results, '#E7F0FC', TEXT, 10).pack(side='right', padx=8, pady=10)

    controls = tk.Frame(root, bg='#E8EEF5', padx=20, pady=8)
    controls.pack(fill='x')
    room_code_row = tk.Frame(controls, bg='#E8EEF5')
    room_code = tk.StringVar(master=root)
    tk.Label(room_code_row, text='방 코드', bg='#E8EEF5').pack(side='left', padx=(0, 6))
    ttk.Entry(room_code_row, textvariable=room_code, state='readonly', width=11,
              justify='center').pack(side='left')
    ttk.Button(room_code_row, text='복사', command=copy_room_code, width=5).pack(side='left', padx=6)
    room_label = tk.Label(room_code_row, bg='#E8EEF5', anchor='w', justify='left', wraplength=720)
    room_label.pack(side='left', fill='x', expand=True)
    row = tk.Frame(controls, bg='#E8EEF5')
    row.pack(fill='x')
    ranking_label = tk.Label(row, bg='#E8EEF5')
    ranking_label.pack(side='left')
    make_button(row, '순위 보기', show_ranking, '#E7F0FC').pack(side='right', padx=4)
    participant_trades_button = make_button(row, '참가자 거래 기록', show_participant_trades, '#E7F0FC')
    participant_trades_button.pack(side='right', padx=4)
    make_button(row, '방 나가기', leave_room, '#E7F0FC').pack(side='right', padx=4)
    start_room_button = make_button(row, '게임 시작', lambda: request_game_control('START_GAME'), GREEN)
    start_room_button.pack(side='right', padx=4)
    game_status_label = tk.Label(row, bg='#E8EEF5', font=('맑은 고딕', 12, 'bold'))
    game_status_label.pack(side='left')
    control_timer = tk.Label(row, bg='#E8EEF5', font=('맑은 고딕', 18, 'bold'), fg=TEXT)
    control_timer.pack(side='left', padx=20)
    end_button = make_button(row, '■ 게임 종료', lambda: request_game_control('END_GAME'), SELL_RED, WHITE)
    end_button.pack(side='right', padx=(8, 0), ipadx=12, ipady=6)
    new_game_button = make_button(row, '↻ 새 게임', request_new_game, GREEN)
    new_game_button.pack(side='right', padx=8, ipadx=8, ipady=6)
    pause_button = make_button(row, 'Ⅱ 일시정지', toggle_game_pause, '#F4D798')
    pause_button.pack(side='right', ipadx=12, ipady=6)
    control_hint = tk.Label(controls, bg='#E8EEF5', fg=MUTED, anchor='w', font=('맑은 고딕', 9))
    control_hint.pack(fill='x', pady=(5, 0))

    main_area = tk.Frame(root, bg=BG)
    main_area.pack(fill="both", expand=True, padx=20, pady=16)

    statusbar = tk.Frame(root, bg="#ECEEF1", height=28)
    statusbar.pack(fill="x", side="bottom")
    statusbar.pack_propagate(False)
    status_text = tk.Label(statusbar, text="● 서버 연결 전", bg="#ECEEF1",
                           fg=MUTED, font=("맑은 고딕", 8))
    status_text.pack(side="left", padx=14, pady=4)
    tk.Label(statusbar, text="5초봉 · 최근 5분 · 1초 갱신 · 실제 체결 기준", bg="#ECEEF1",
             fg=MUTED, font=("맑은 고딕", 8)).pack(side="right", padx=14, pady=4)


    root.protocol("WM_DELETE_WINDOW", on_close)
    show_lobby()
    update_game_controls()
    root.after(50, poll_network_events)
    return root


def main():
    """서버 주소 옵션을 읽고 Tkinter 메인 이벤트 루프를 실행한다."""
    parser = argparse.ArgumentParser(description="모의 주식 거래 GUI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    args = parser.parse_args()
    initialize_ui(args.host, args.port).mainloop()


if __name__ == "__main__":
    main()
