"""강의실 시연용 Windows 실행 파일의 시작점."""
import os
import socket
import sqlite3
import tkinter as tk
from pathlib import Path
from threading import Thread
from tkinter import messagebox, ttk

from client.gui import initialize_ui
from server.main import create_server, load_server_settings


def host_note(port: int, allow_lan: bool) -> str:
    note = f'같은 PC의 서버 주소  127.0.0.1  ·  포트 {port}'
    if allow_lan:
        try:
            ips = socket.gethostbyname_ex(socket.gethostname())[2]
        except OSError:
            ips = []
        addresses = ', '.join(sorted({ip for ip in ips if not ip.startswith('127.')}))
        note += f'\n다른 PC의 서버 주소  {addresses or "ipconfig에서 이 PC의 IPv4 주소 확인"}'
    return note


def select_connection(settings, results_path):
    """이 창이 서버를 열거나 기존 서버에 연결할 주소를 선택한다."""
    root = tk.Tk()
    root.title('모의 주식 투자 게임 연결 설정')
    root.resizable(False, False)
    panel = ttk.Frame(root, padding=20)
    panel.pack(fill='both', expand=True)
    address = tk.StringVar(root, '127.0.0.1')
    port = tk.StringVar(root, str(settings['port']))
    allow_lan = tk.BooleanVar(root)
    selection = None

    def connect(hosting):
        nonlocal selection
        try:
            port_number = int(port.get())
        except ValueError:
            port_number = 0
        if not 1 <= port_number <= 65535:
            messagebox.showerror('포트 확인', '포트를 1부터 65535 사이의 숫자로 입력하세요.', parent=root)
            return
        if hosting:
            listen_host = '0.0.0.0' if allow_lan.get() else '127.0.0.1'
            try:
                server = create_server(settings, listen_host, port_number, results_path)
            except (OSError, sqlite3.Error, ValueError) as error:
                messagebox.showerror('실행 오류', f'게임 서버를 열 수 없습니다.\n\n{error}', parent=root)
                return
            selection = ('127.0.0.1', port_number, server, host_note(port_number, allow_lan.get()))
        else:
            server_address = address.get().strip()
            if not server_address:
                messagebox.showerror('주소 확인', '서버 주소를 입력하세요.', parent=root)
                return
            selection = (server_address, port_number, None, '')
        root.destroy()

    ttk.Label(panel, text='서버를 한 창에서 열고 참가자는 같은 서버에 접속하세요.').grid(
        row=0, column=0, columnspan=2, sticky='w', pady=(0, 14))
    ttk.Label(panel, text='서버 주소').grid(row=1, column=0, sticky='w', padx=(0, 12), pady=4)
    ttk.Entry(panel, textvariable=address).grid(row=1, column=1, sticky='ew')
    ttk.Label(panel, text='포트').grid(row=2, column=0, sticky='w', pady=4)
    ttk.Entry(panel, textvariable=port).grid(row=2, column=1, sticky='ew')
    ttk.Checkbutton(panel, text='서버를 열 때 같은 네트워크의 다른 PC 접속 허용', variable=allow_lan).grid(
        row=3, column=0, columnspan=2, sticky='w', pady=(10, 12))
    ttk.Button(panel, text='서버 열기', command=lambda: connect(True)).grid(row=4, column=0, sticky='ew', padx=(0, 8))
    ttk.Button(panel, text='서버 접속', command=lambda: connect(False)).grid(row=4, column=1, sticky='ew')
    panel.columnconfigure(1, weight=1)
    root.mainloop()
    return selection


def main() -> None:
    results_dir = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
    selection = select_connection(load_server_settings(), results_dir / 'StockSimulator' / 'results.sqlite3')
    if selection is None:
        return
    host, port, server, note = selection
    if server is None:
        initialize_ui(host, port).mainloop()
        return

    listener = Thread(target=server.serve_forever, name='classroom-server')
    try:
        listener.start()
        initialize_ui(host, port, server_note=note).mainloop()
    finally:
        server.close()
        if listener.ident is not None:
            listener.join()


if __name__ == '__main__':
    main()
