"""ADS recognition synchronization UI and atomic file utilities. INPUT is local."""
import os
import tempfile
import time
from pathlib import Path
from contextlib import contextmanager

def atomic_write(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix='.pip_ads_',suffix='.tmp',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f:f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name):os.unlink(name)

def signature(path):
    try:
        s=Path(path).stat();return s.st_size,s.st_mtime_ns
    except FileNotFoundError:return None

@contextmanager
def share_lock(remote):
    import msvcrt
    lock=remote.parent/'.pip-ads-recognition.lock'
    # SMB byte locks are released by Windows even when a PIP process exits abruptly.
    with lock.open('a+b') as handle:
        if handle.seek(0,2)==0:handle.write(b'0');handle.flush()
        handle.seek(0)
        try:msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:raise OSError('ADS recognition is being updated by another PIP; retry shortly.')
        try:yield
        finally:
            handle.seek(0);msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)

def attach(parent,episode_provider,before=None):
    import queue
    import threading
    import tkinter as tk
    from tkinter import ttk
    from ui_language import get_language
    from recognition_sync import sync,paths
    vi=get_language()=='vi'
    def t(vn,en):return vn if vi else en
    text=tk.StringVar(value=t('Đang đồng bộ nhận diện ADS…','Syncing ADS recognition…'))
    bar=ttk.Frame(parent)
    placement={'before':before} if before is not None else {}
    bar.pack(side='top',fill='x',padx=14,pady=3,**placement)
    ttk.Label(bar,textvariable=text,wraplength=1000).pack(side='left',fill='x',expand=True)
    events=queue.Queue();state={'busy':False,'ready':False,'synced':None,'retry':0,'failed':False}
    def start():
        if state['busy']:return
        state['busy']=True;text.set(t('Đang đồng bộ nhận diện ADS…','Syncing ADS recognition…'))
        episode=episode_provider()
        def work():
            try:events.put((sync(episode),None))
            except Exception as exc:events.put((False,exc))
        threading.Thread(target=work,daemon=True).start()
    def poll():
        try:uploaded,error=events.get_nowait()
        except queue.Empty:pass
        else:
            state['busy']=False;state['ready']=True;state['failed']=bool(error)
            if error:
                text.set(t('Chưa đồng bộ ADS; đang dùng nhận diện trên máy. Tự thử lại: ',
                           'ADS not synced; using local recognition. Will retry: ')+str(error))
                state['retry']=time.monotonic()+30
            else:
                state['synced']=signature(paths()[1]);state['retry']=0
                text.set(t('Đã cập nhật nhận diện ADS lên W.','Uploaded ADS recognition to W.') if uploaded else
                         t('Nhận diện ADS đã đồng bộ với W.','ADS recognition is synced with W.'))
        if (not state['busy'] and time.monotonic()>=state['retry'] and
                (state['failed'] or signature(paths()[1])!=state['synced'])):start()
        if parent.winfo_exists():parent.after(1000,poll)
    from pip_help import help_button
    help_button(bar,'ads_sync',side='right')
    ttk.Button(bar,text=t('Đồng bộ ADS','Sync ADS'),command=start).pack(side='right')
    # Startup download finishes before the first scan; offline use remains available.
    def ready():return state['ready']
    parent.after_idle(start);parent.after(1000,poll)
    return ready
