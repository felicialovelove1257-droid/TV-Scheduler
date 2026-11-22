"""Tk interface for safely editing the unplayed part of an imported M3U."""
import copy
import json
import queue
import threading
from pathlib import Path


def show(parent,base,initial_path=None):
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    from tkinter.scrolledtext import ScrolledText
    from live_schedule import import_playlist,prepare_options,measure,rebuild,export,clock,initial_start,row_start
    window=tk.Toplevel(parent);window.title('Sửa phần lịch còn lại')
    window.geometry('1140x780');window.minsize(900,620);window.transient(parent)
    base=Path(base);state={'document':None,'pool':[],'result':None,'files':[],'busy':False}
    events=queue.Queue();path_var=tk.StringVar();status=tk.StringVar(value='Import M3U rồi chọn dòng bắt đầu xếp lại.')
    start_var=tk.StringVar(value='');time_var=tk.StringVar();mt_var=tk.StringVar(value='20:59:30');end_var=tk.StringVar(value='01:00:00')
    mode=tk.StringVar(value='TSER FN')
    first_var=tk.StringVar();manual_var=tk.BooleanVar(value=False)
    top=ttk.Frame(window,padding=8);top.pack(fill='x')
    ttk.Label(top,textvariable=path_var).pack(side='left',fill='x',expand=True)
    controls=[]
    from pip_help import help_button
    help_button(top,'live_schedule',side='right')
    def fail(exc):messagebox.showerror('Sửa phần lịch còn lại',str(exc),parent=window)
    def invalidate(*_):
        state['result']=None
        if not state['busy']:export_button.configure(state='disabled')
    def busy(value):
        state['busy']=value
        for control in controls:control.configure(state='disabled' if value else 'normal')
        kind.configure(state='disabled' if value else 'readonly')
        time_entry.configure(state='disabled' if value else 'normal' if manual_var.get() else 'readonly')
        export_button.configure(state='normal' if not value and state['result'] else 'disabled')
    def worker(task,done):
        if state['busy']:return
        busy(True)
        def run():
            try:events.put((done,task(),None))
            except Exception as exc:events.put((done,None,exc))
        threading.Thread(target=run,daemon=True).start()
    def poll():
        try:
            done,value,error=events.get_nowait()
        except queue.Empty:pass
        else:
            busy(False)
            if error:status.set('Chưa hoàn tất.');fail(error)
            else:
                try:done(value)
                except Exception as exc:fail(exc)
        if window.winfo_exists():window.after(100,poll)
    def select_import():
        from portable_paths import LOCAL_ROOT
        value=filedialog.askopenfilename(parent=window,title='Import M3U',initialdir=str(LOCAL_ROOT/'_playlist'),filetypes=[('M3U','*.m3u *.m3u8')])
        if value:load(value)
    def load(value):
        def task():
            import re
            doc=import_playlist(value)
            match=re.search(r'\bEP[ _]*(\d+)',Path(value).stem,re.I)
            if not match:raise ValueError('Tên M3U cần có số EP, ví dụ EP 3334 fix.m3u.')
            config_path=base/'configs'/f'EP_{match[1]}_scan.json'
            config=json.loads(config_path.read_text('utf-8')) if config_path.exists() else None
            pool=prepare_options(doc,config) if config else []
            return doc,pool,config
        def done(value):
            doc,pool,config=value
            state.update(document=doc,pool=pool,result=None,config=config)
            path_var.set(doc['path']);start_var.set('');time_var.set('')
            saved=doc.get('resume',{})
            manual_var.set(False)
            first_var.set(clock(saved['start_seconds']) if saved else initial_start(config) if doc['rows'][0]['cycle']==1 else '')
            if saved:
                mt_var.set(saved['mt_clock']);end_var.set(saved['end_clock'])
            table.delete(*table.get_children());elapsed=0
            for i,r in enumerate(doc['rows']):
                table.insert('','end',iid=str(i),values=(i+1,r['cycle'],r['name'],clock(r['duration']),clock(elapsed)),tags=())
                elapsed+=r['duration']
            report.delete('1.0','end')
            status.set('Chọn dòng bắt đầu. Phần phía trước được giữ nguyên.' if config else 'Chưa có config EP: nhập giờ đầu lịch; giữ khóa ADS chưa nhận diện.')
        status.set('Đang đọc M3U và thời lượng file…');worker(task,done)
    load_button=ttk.Button(top,text='Import M3U',command=select_import);load_button.pack(side='right');controls.append(load_button)
    pane=ttk.Panedwindow(window,orient='vertical');pane.pack(fill='both',expand=True,padx=8)
    table_frame=ttk.Frame(pane);pane.add(table_frame,weight=3)
    table=ttk.Treeview(table_frame,columns=('number','cycle','name','duration','elapsed'),show='headings',selectmode='browse')
    for col,title,width in [('number','STT',55),('cycle','Cycle',55),('name','File',660),('duration','Thời lượng',90),('elapsed','Từ đầu M3U',100)]:
        table.heading(col,text=title);table.column(col,width=width,stretch=col=='name')
    table.tag_configure('locked',foreground='#888888',background='#eeeeee')
    table.tag_configure('start',background='#fff0a8')
    scroll=ttk.Scrollbar(table_frame,orient='vertical',command=table.yview);table.configure(yscrollcommand=scroll.set)
    scroll.pack(side='right',fill='y');table.pack(fill='both',expand=True)
    def select_row(*_):
        if state['busy'] or not table.selection():return
        start_var.set(str(int(table.selection()[0])+1))
    table.bind('<<TreeviewSelect>>',select_row)
    def mark(*_):
        invalidate()
        manual_var.set(False)
        try:index=int(start_var.get())-1
        except ValueError:index=-1
        for i in table.get_children():table.item(i,tags=('locked',) if int(i)<index else ('start',) if int(i)==index else ())
        auto_time()
    start_var.trace_add('write',mark)
    first_form=ttk.Frame(window,padding=(8,4));first_form.pack(fill='x')
    ttk.Label(first_form,text='Giờ đầu toàn lịch').pack(side='left',padx=(5,3))
    first_entry=ttk.Entry(first_form,textvariable=first_var,width=11);first_entry.pack(side='left');controls.append(first_entry)
    ttk.Label(first_form,text='Lấy từ thông tin EP. Tự cộng thời lượng các dòng giữ nguyên.').pack(side='left',padx=8)
    form=ttk.Frame(window,padding=8);form.pack(fill='x')
    for label,var,width in [('Từ dòng (bao gồm dòng này)',start_var,7),('Giờ bắt đầu thực tế',time_var,11),('WV / MT',mt_var,11),('End',end_var,11)]:
        ttk.Label(form,text=label).pack(side='left',padx=(5,3));entry=ttk.Entry(form,textvariable=var,width=width)
        entry.pack(side='left');controls.append(entry)
        if var is time_var:time_entry=entry
    def exact_row_time(index):
        value=row_start(state['document']['rows'],index,first_var.get())
        saved=state['document'].get('resume',{})
        if saved and first_var.get()==clock(saved['start_seconds']):
            value=(value+saved['start_seconds']-round(saved['start_seconds']))%86400
        return value
    def auto_time(*_):
        invalidate()
        time_entry.configure(state='disabled' if state['busy'] else 'normal' if manual_var.get() else 'readonly')
        if manual_var.get():return
        try:
            value=exact_row_time(int(start_var.get())-1)
        except (ValueError,TypeError,KeyError):time_var.set('');return
        time_var.set(clock(round(value)%86400))
    manual_button=ttk.Checkbutton(form,text='Sửa giờ thực tế',variable=manual_var,command=auto_time)
    manual_button.pack(side='left',padx=6);controls.append(manual_button)
    first_var.trace_add('write',auto_time)
    time_entry.configure(state='readonly')
    for var in (time_var,mt_var,end_var,mode):var.trace_add('write',invalidate)
    media_frame=ttk.Frame(window,padding=8);media_frame.pack(fill='x')
    ttk.Label(media_frame,text='Nội dung thêm').pack(side='left')
    kind=ttk.Combobox(media_frame,textvariable=mode,values=('TSER FN','SHOW','TSER','ADS'),state='readonly',width=12);kind.pack(side='left',padx=6)
    files_box=tk.Listbox(media_frame,height=3,width=65,exportselection=False);files_box.pack(side='left',fill='x',expand=True)
    def update_files():
        files_box.delete(0,'end')
        for f in state['files']:files_box.insert('end',f)
        invalidate()
    def add_files():
        values=filedialog.askopenfilenames(parent=window,title='Chọn file theo thứ tự phát',filetypes=[('Media','*.mp4 *.mov *.mxf *.avi *.mp3 *.wav'),('All','*.*')])
        for value in values:
            if value not in state['files']:state['files'].append(value)
        update_files()
    def remove_file():
        if files_box.curselection():state['files'].pop(files_box.curselection()[0]);update_files()
    def move(delta):
        selected=files_box.curselection()
        if not selected:return
        i=selected[0];j=i+delta
        if 0<=j<len(state['files']):
            state['files'][i],state['files'][j]=state['files'][j],state['files'][i]
            update_files();files_box.selection_set(j)
    for label,command in [('Chọn file',add_files),('Bỏ',remove_file),('↑',lambda:move(-1)),('↓',lambda:move(1))]:
        button=ttk.Button(media_frame,text=label,command=command,width=9);button.pack(side='left',padx=2);controls.append(button)
    ttk.Label(window,text='TSER FN: ưu tiên sau NWN S2, tối đa 2 lần/cycle. SHOW/TSER/ADS: chèn một lần ngay trước dòng đã chọn.',wraplength=1080).pack(anchor='w',padx=12)
    report=ScrolledText(pane,height=10,wrap='word');pane.add(report,weight=2)
    footer=ttk.Frame(window,padding=8);footer.pack(fill='x')
    def compute():
        try:
            if not state['document']:raise ValueError('Import M3U trước.')
            index=int(start_var.get())-1
            exact=None if manual_var.get() else exact_row_time(index)
            args=(copy.deepcopy(state['document']),index,list(state['files']),mode.get(),time_var.get(),mt_var.get(),end_var.get(),copy.deepcopy(state['pool']),exact,copy.deepcopy(state.get('config')))
        except Exception as exc:fail(exc);return
        def task():
            doc,index,paths,mode,start,mt,end,pool,exact,config=args
            from live_schedule import prepare_live_media
            files=prepare_live_media(base,config,paths,mode)
            return rebuild(doc,index,files,mode,start,mt,end,pool,start_exact=exact)
        def done(result):
            state['result']=result;report.delete('1.0','end');report.insert('1.0',result['report'])
            export_button.configure(state='normal');status.set('Đã tính xong. Xem thay đổi rồi xuất M3U mới.')
        status.set('Đang xếp lại phần còn lại…');worker(task,done)
    def save():
        if not state['result']:return
        source=Path(state['document']['path'])
        target=filedialog.asksaveasfilename(parent=window,title='Xuất M3U mới',initialdir=str(source.parent),initialfile=source.stem+' FROM ROW '+str(state['result']['start']+1)+'.m3u',defaultextension='.m3u',filetypes=[('M3U','*.m3u')])
        if target:
            try:
                export(state['document'],state['result'],target)
                status.set('Đã xuất: '+target)
                from external_qc import show_dialog,episode_from_m3u_name
                def qc_notice(ep):
                    saved=base/'configs'/f'EP_{ep}_bulk_input.txt'
                    return (state.get('config') or {}).get('start_notice') or (saved.read_text('utf-8-sig') if saved.exists() else '')
                qc_rows=copy.deepcopy(state['result']['rows'])
                def qc_with_context(path,number,notice):
                    from external_qc import audit
                    import tempfile
                    if Path(path).resolve()!=Path(target).resolve():return audit(path,number,notice)
                    with tempfile.TemporaryDirectory(prefix='pip_live_qc_') as folder:
                        snapshot=Path(folder)/f'EP {number}.m3u'
                        snapshot.write_text('#EXTM3U\n'+'\n'.join(r['path'] for r in qc_rows)+'\n',encoding='utf-8-sig')
                        result=audit(snapshot,number,notice)
                    result['scope']+='\nQC gồm phần đầu giữ nguyên; M3U chỉ xuất từ dòng chọn.'
                    return result
                show_dialog(parent,default_ep=episode_from_m3u_name(source),notice_provider=qc_notice,initial_path=target,auto_check=True,audit_runner=qc_with_context)
            except Exception as exc:fail(exc)
    compute_button=ttk.Button(footer,text='Xếp lại phần còn lại',command=compute);compute_button.pack(side='left');controls.append(compute_button)
    export_button=ttk.Button(footer,text='Xuất M3U mới',command=save,state='disabled');export_button.pack(side='left',padx=8)
    ttk.Label(footer,text='Chỉ xuất từ dòng chọn; không kèm phần đầu.').pack(side='left',padx=8)
    ttk.Label(window,textvariable=status,wraplength=1080).pack(fill='x',padx=12,pady=(0,8))
    window.after(100,poll)
    if initial_path:window.after_idle(lambda:load(initial_path))
    return window
