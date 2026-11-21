"""메인 스레드에서 사용하는 Bot 추가·상태·중지 관리 창."""
import tkinter as tk
import math
from tkinter import ttk
from common.bot_types import BOT_LABELS


class BotPanel:
    def __init__(self, root, state: dict, send):
        """공유 화면 상태와 명령 제출 함수를 받아 Bot 관리 창을 구성한다."""
        self.state, self.send = state, send
        self.window = tk.Toplevel(root)
        self.window.title('Bot 관리 — 기본 시장 공용')
        self.window.geometry('940x480')
        self.window.minsize(780, 400)
        self.window.transient(root)
        ttk.Label(self.window, text='접속 후에는 같은 시장의 모든 사용자에게 Bot 설정이 공유됩니다.').pack(
            anchor='w', padx=16, pady=(12, 5))
        form = ttk.Frame(self.window)
        form.pack(fill='x', padx=16, pady=8)
        ttk.Label(form, text='전략').pack(side='left')
        self.strategy = ttk.Combobox(form, values=list(BOT_LABELS.values()), state='readonly', width=14)
        self.strategy.set(BOT_LABELS['RANDOM'])
        self.strategy.pack(side='left', padx=8)
        ttk.Label(form, text='간격(초)').pack(side='left')
        self.interval = ttk.Entry(form, width=6)
        self.interval.insert(0, '2')
        self.interval.pack(side='left', padx=8)
        ttk.Label(form, text='최대 주문량').pack(side='left')
        self.quantity = ttk.Entry(form, width=6)
        self.quantity.insert(0, '5')
        self.quantity.pack(side='left', padx=8)
        ttk.Button(form, text='Bot 추가', command=self.add).pack(side='left', padx=8)
        area = ttk.Frame(self.window)
        area.pack(fill='both', expand=True, padx=16, pady=8)
        columns = ('name', 'status', 'interval', 'quantity', 'orders', 'filled', 'equity')
        self.tree = ttk.Treeview(area, columns=columns, show='tree headings', selectmode='browse')
        self.tree.heading('#0', text='Bot ID')
        self.tree.column('#0', width=100)
        for key, title, width in zip(columns, ('전략', '상태', '간격', '주문량', '제출 주문', '체결 수량', '총평가액'),
                                     (100, 140, 60, 60, 80, 80, 150)):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor='center')
        scroll = ttk.Scrollbar(area, orient='vertical', command=self.tree.yview)
        scroll.pack(side='right', fill='y')
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(fill='both', expand=True)
        self.tree.bind('<<TreeviewSelect>>', self.show_detail)
        controls = ttk.Frame(self.window)
        controls.pack(fill='x', padx=16, pady=8)
        ttk.Button(controls, text='선택 중지 / 예약 취소', command=lambda: self.set_active(False)).pack(side='left')
        ttk.Button(controls, text='선택 재개', command=lambda: self.set_active(True)).pack(side='left', padx=8)
        ttk.Button(controls, text='전체 중지', command=self.stop_all).pack(side='left')
        self.message = ttk.Label(self.window, wraplength=860)
        self.message.pack(fill='x', padx=16, pady=(0, 12))
        self.refresh()

    def connected(self) -> bool:
        """현재 서버 연결에서 즉시 관리 명령을 보낼 수 있는지 확인한다."""
        return self.state.get('connected', False) and self.state.get('network') is not None

    def add(self) -> None:
        """입력한 Bot 설정을 즉시 제출하거나 게임 시작 전 예약 목록에 추가한다."""
        try:
            strategy = next(code for code, name in BOT_LABELS.items() if name == self.strategy.get())
            data = {'strategy': strategy, 'interval': float(self.interval.get()), 'quantity': int(self.quantity.get())}
            if not math.isfinite(data['interval']) or not 0.5 <= data['interval'] <= 60:
                raise ValueError('간격은 0.5~60초로 입력해 주세요.')
            if not 1 <= data['quantity'] <= 100:
                raise ValueError('주문량은 1~100주로 입력해 주세요.')
            if self.connected():
                self.send('ADD_BOT', data)
                self.message.config(text='서버에 Bot 추가를 요청했습니다.')
            else:
                if len(self.state['pending_bots']) >= 20:
                    raise ValueError('시작 전 예약은 최대 20개입니다.')
                self.state['pending_bots'].append(data)
                self.message.config(text='게임 시작 후 서버에 추가됩니다. 서버 한도를 초과하면 거절될 수 있습니다.')
                self.refresh()
        except (ValueError, StopIteration) as error:
            self.message.config(text=f'입력 오류: {error}')

    def refresh(self) -> None:
        """서버 상태로 표를 갱신하되 사용자의 선택과 스크롤 위치를 보존한다."""
        if not self.window.winfo_exists():
            return
        selection = self.tree.selection()
        position = self.tree.yview()[0]
        self.tree.delete(*self.tree.get_children())
        for bot in self.state.get('bots', []):
            paused = (self.state.get('game_status') or {}).get('paused', False)
            status = ('게임 일시정지' if paused else '실행 중') if bot['active'] else bot.get('stop_reason') or '중지'
            self.tree.insert('', 'end', iid=bot['bot_id'], text=bot['bot_id'], values=(
                bot['name'], status, bot['interval'], bot['quantity'], bot['order_count'],
                bot['filled_quantity'], f"{bot['total_equity']:,}원"))
        for index, spec in enumerate(self.state['pending_bots']):
            self.tree.insert('', 'end', iid=f'pending-{index}', text='시작 전 예약', values=(
                BOT_LABELS[spec['strategy']], '예약', spec['interval'], spec['quantity'], 0, 0, '—'))
        self.tree.selection_set([item for item in selection if self.tree.exists(item)])
        self.tree.yview_moveto(position)

    def set_active(self, active: bool) -> None:
        """선택 Bot의 실행 상태를 바꾸거나 아직 제출하지 않은 추가 예약을 취소한다."""
        selection = self.tree.selection()
        if not selection:
            self.message.config(text='먼저 Bot을 선택해 주세요.')
            return
        bot_id = selection[0]
        if bot_id.startswith('pending-'):
            if not active:
                self.state['pending_bots'].pop(int(bot_id.split('-')[1]))
                self.refresh()
            return
        if not self.connected():
            self.message.config(text='서버에 다시 연결한 후 관리할 수 있습니다.')
            return
        self.send('SET_BOT_ACTIVE', {'bot_id': bot_id, 'active': active})

    def stop_all(self) -> None:
        """추가 예약을 비우고 현재 서버에 등록된 모든 Bot의 중지를 요청한다."""
        self.state['pending_bots'].clear()
        if self.connected():
            self.send('STOP_ALL_BOTS', {})
        self.refresh()

    def show_detail(self, event=None) -> None:
        """선택한 Bot의 최근 오류와 실행 주기 수를 표시한다."""
        selection = self.tree.selection()
        if not selection:
            return
        bot = next((b for b in self.state['bots'] if b['bot_id'] == selection[0]), None)
        if bot:
            self.message.config(text=f"{bot['bot_id']} · 실행 {bot['cycles']}회 · "
                                f"최근 오류: {bot['last_error'] or '없음'}")
