"""Run All checklist and Tk-safe background work."""
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import ttk


def run_background(parent, operation):
    messages = Queue()
    ready = tk.BooleanVar(parent)
    outcome = []

    def worker():
        try:
            messages.put((operation(), None))
        except Exception as error:
            messages.put((None, error))

    def poll():
        try:
            outcome.extend(messages.get_nowait())
        except Empty:
            parent.after(100, poll)
        else:
            ready.set(True)

    Thread(target=worker, daemon=True).start()
    parent.after(100, poll)
    parent.wait_variable(ready)
    value, error = outcome
    if error is not None:
        raise error
    return value


class RunProgress:
    def __init__(self, parent):
        self.window = tk.Toplevel(parent)
        self.window.title('Tiến độ Chạy tất cả')
        self.window.transient(parent)
        self.window.protocol('WM_DELETE_WINDOW', lambda: None)
        self.window.resizable(False, False)
        body = ttk.Frame(self.window, padding=18)
        body.pack(fill='both', expand=True)
        self.rows = {}
        for key, title in (
            ('input', 'Cập nhật lịch INPUT'),
            ('ads', 'Cập nhật ADS'),
            ('scan', 'Quét EP'),
            ('files', 'Kiểm tra và chọn file'),
            ('episode', 'Tạo EP'),
            ('schedule', 'Xếp lịch và xuất M3U'),
            ('qc', 'Kiểm tra QC'),
        ):
            marker = ttk.Label(body, text='○', width=3)
            marker.grid(row=len(self.rows), column=0, sticky='nw', pady=5)
            label = ttk.Label(body, text=title, wraplength=450, width=58)
            label.grid(row=len(self.rows), column=1, sticky='w', pady=5)
            self.rows[key] = marker, label, title
        self.window.update_idletasks()
        self.resume()

    def resume(self):
        self.window.grab_set()

    def set(self, key, state, detail=''):
        marker, label, title = self.rows[key]
        symbol, color = {
            'waiting': ('○', '#565656'),
            'active': ('●', '#235f94'),
            'done': ('✓', '#176b46'),
            'warning': ('!', '#8b4513'),
        }[state]
        marker.configure(text=symbol, foreground=color)
        label.configure(text=f'{title} — {detail}' if detail else title)
        self.window.update_idletasks()

    def close(self, finished):
        if finished:
            self.window.after(650, self.window.destroy)
        else:
            self.window.destroy()
