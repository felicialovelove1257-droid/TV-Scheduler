"""Per-EP ADS cycle requests. Scheduling preferences never waive original QC."""
import copy
import json
import re
from pathlib import Path

BASE=Path(__file__).resolve().parent

def state_path(episode):return BASE/'configs'/f'EP_{int(episode)}_ads_adjust.json'

def read(episode):
    path=state_path(episode)
    if not path.exists():return {}
    data=json.loads(path.read_text('utf-8'))
    if data.get('version')!=1 or str(data.get('episode'))!=str(episode):raise ValueError('Adjust ADS: wrong EP / invalid settings')
    result=data.get('items',{})
    for item in result.values():
        if item.get('kind') not in ('rule','ad') or any(type(c)!=int or c not in range(1,7) for c in item.get('cycles',[])):
            raise ValueError('Adjust ADS: invalid cycle selection')
    return result

def rule_for(name,rules):
    n=name.casefold()
    for label in rules:
        low=label.casefold()
        if (('qy warn' in low and 'qy warn' in n) or ('abortion 07' in low and 'abortion 07' in n)
                or ('hygiene' in low and ('hygiene' in n or 'hyg notes' in n))):return label
    return None

def catalog(config):
    from schedule_assets import key
    rows=[];rules=config.get('cycle_rules',{})
    for label,value in rules.items():
        if label=='source_column':continue
        if not re.search(r'BMD|WOW|Abortion|Hygiene|QY Warn',label,re.I):continue
        cycles=sorted({int(n) for n in re.findall(r'\d+',str(value)) if 1<=int(n)<=6})
        matched=[ad for ad in config.get('ads',{}).get('items',[]) if rule_for(ad['name'],rules)==label]
        priority=next((p for p in ('DO_NOT_SKIP','PRIORITY') if any(ad.get('priority_class')==p for ad in matched)),None)
        rows.append(dict(id='rule:'+key(label),kind='rule',name=label,cycles=cycles,category='Fixed / Intro',priority_class=priority))
    latest={}
    result_path=BASE/'configs'/f"EP_{config['episode']}_schedule_draft.json"
    if result_path.exists():
        result=json.loads(result_path.read_text('utf-8'))
        if str(result.get('episode'))==str(config['episode']):
            latest={key(r.get('sheet_name',r['name'])):r['cycles'] for r in result.get('ads_usage',[])}
    for ad in config.get('ads',{}).get('items',[]):
        if rule_for(ad['name'],rules) or re.search(r'Daily\s+(News\s+)?Scroll',ad['name'],re.I):continue
        priority=ad.get('priority_class','OPTIONAL')
        defaults=list(range(1,7)) if priority in ('PRIORITY','DO_NOT_SKIP') else latest.get(key(ad['name']),[])
        rows.append(dict(id='ad:'+key(ad['name']),kind='ad',name=ad['name'],cycles=defaults,category=priority))
    return rows

def save(episode,items):
    from shared_ads_sync import atomic_write
    # Long and Short cannot both be selected for the same show in one cycle.
    for family in ('bmd','wow'):
        choices=[r for r in items.values() if r['kind']=='rule' and family in r['name'].casefold()]
        for c in range(1,7):
            if sum(c in r['cycles'] for r in choices)>1:raise ValueError(f'{family.upper()}: Long + Short, Cycle {c}')
    payload=dict(version=1,episode=int(episode),items=items)
    atomic_write(state_path(episode),json.dumps(payload,ensure_ascii=False,indent=2).encode())

def apply_config(config):
    config=copy.deepcopy(config)
    choices=read(config['episode'])
    valid={r['id'] for r in catalog(config)}
    choices={k:v for k,v in choices.items() if k in valid}
    config['_ads_adjust']=choices
    config['_ads_original_rules']=copy.deepcopy(config.get('cycle_rules',{}))
    for r in choices.values():
        if r['kind']=='rule':config['cycle_rules'][r['name']]=', '.join(map(str,r['cycles']))
    return config

def controlled_names(config):
    from schedule_assets import key
    return {key(r['name']) for r in config.get('_ads_adjust',{}).values() if r['kind']=='ad'}

def setup_assets(config,assets):
    names=controlled_names(config);paths=set();resolved={}
    for r in config.get('_ads_adjust',{}).values():
        if r['kind']=='rule' and re.search(r'\b(BMD|WOW)\b',r['name'],re.I):continue
        p=assets.resolve(r['name'])
        if p:paths.add(str(p).casefold());resolved[r['name']]=p
    assets.adjust_paths=paths
    assets.adjust_resolved=resolved
    return names

def is_controlled(assets,path):return str(path).casefold() in getattr(assets,'adjust_paths',set())

def place_requests(config,rows,assets,make,missing):
    from schedule_timing import INSERT_KINDS,mark_insert_slots,segment_insert_allowed
    from smtv_intro import is_intro
    choices=config.get('_ads_adjust',{})
    rows=list(rows);expected=[]
    for choice in choices.values():
        path=getattr(assets,'adjust_resolved',{}).get(choice['name'])
        if choice['kind']=='rule':
            # Fixed ADS have already been placed by the adjusted cycle rules.
            for row in rows:
                matching=path and str(path).casefold()==row['path'].casefold()
                if re.search(r'\b(BMD|WOW)\b',choice['name'],re.I):
                    family=next(x for x in ('BMD','WOW') if x in choice['name'].upper())
                    variant='LONG' if 'LONG' in choice['name'].upper() else 'SHORT'
                    matching=family in row['name'].upper() and variant in row['name'].upper() and (' IN' in row['name'].upper() or 'INTRO' in row['name'].upper())
                if matching and row['cycle'] in choice['cycles']:row['user_cycle_choice']=True
            continue
        if not choice['cycles']:continue
        if not path:
            missing.append('Adjust ADS — missing file: '+choice['name']);continue
        for cycle in choice['cycles']:
            mark_insert_slots(rows)
            ad=make(path,cycle,0,'intro' if is_intro(path) else 'PRIORITY')
            ad.update(priority_name=choice['name'],user_cycle_choice=True)
            if is_intro(path):
                indices=[i for i,r in enumerate(rows) if r['cycle']==cycle]
                candidates=[indices[0]] if indices and rows[indices[0]]['kind'] not in INSERT_KINDS else []
            else:
                candidates=[i for i,r in enumerate(rows) if r['cycle']==cycle and r['kind']=='program'
                    and r.get('insert_slot') and (segment_insert_allowed(ad) or r['insert_slot']=='between_shows')
                    and (i+1==len(rows) or rows[i+1]['kind'] not in INSERT_KINDS)]
                candidates.sort(key=lambda i:rows[i].get('insert_slot')!='between_shows')
            if not candidates:
                missing.append(f"Adjust ADS — Cycle {cycle}: no free slot for {choice['name']}");continue
            index=candidates[0];anchor=rows[index];ad['block']=anchor['block']
            if not is_intro(path):
                ad['boundary']=anchor.pop('boundary','program');anchor.pop('free_slot',None)
            rows.insert(index if is_intro(path) else index+1,ad)
            expected.append(dict(name=choice['name'],cycle=cycle,block=ad['block']))
    return rows,expected

def original_qc(config,rows,assets):
    """Report deviations from original INPUT even when deliberately requested."""
    if not config.get('_ads_adjust'):return []
    original=config.get('_ads_original_rules',{});messages=[]
    cycles=sorted({r['cycle'] for r in rows if r['kind']=='program'})
    from schedule_engine import cycles_from_text
    for choice in config['_ads_adjust'].values():
        if choice['kind']!='rule':continue
        expected=cycles_from_text(str(original.get(choice['name'],'')))
        for c in cycles:
            if (c in expected)!=(c in choice['cycles']):
                messages.append(f"Cycle {c}: {choice['name']} — differs from INPUT ({'required' if c in expected else 'not required'}).")
    from schedule_assets import key
    controlled=controlled_names(config)
    for ad in config.get('ads',{}).get('items',[]):
        if key(ad['name']) not in controlled or ad.get('priority_class') not in ('PRIORITY','DO_NOT_SKIP'):continue
        path=assets.resolve(ad['name'])
        absent=[c for c in cycles if not path or not any(r['cycle']==c and r['path'].casefold()==str(path).casefold() for r in rows)]
        if absent:messages.append('INPUT priority ADS missing — Cycle '+', '.join(map(str,absent))+': '+ad['name'])
    return messages

def add_tab(parent,config,on_save,is_busy=lambda:False):
    import tkinter as tk
    from tkinter import ttk,messagebox
    from ui_language import get_language
    vi=get_language()=='vi'
    def t(vn,en):return vn if vi else en
    definitions=catalog(config);saved=read(config['episode']);variables={};dirty=set();reset=set()
    ttk.Label(parent,text=t('Tick cycle muốn dùng → Xác nhận → chạy lại lịch. QC vẫn kiểm tra theo INPUT gốc và báo đỏ nếu khác.',
        'Select cycles → Confirm → rebuild the schedule. QC still checks original INPUT and reports differences in red.'),wraplength=1100).pack(anchor='w',padx=10,pady=8)
    ttk.Label(parent,text=t('Ưu tiên: ADS quan trọng. DO NOT SKIP: lịch yêu cầu không bỏ. Cân nhắc trước khi bỏ tick.',
        'Priority: important ADS. DO NOT SKIP: the schedule requires this ADS. Review before unchecking.'),wraplength=1100).pack(anchor='w',padx=10,pady=(0,6))
    area=ttk.Frame(parent);area.pack(fill='both',expand=True,padx=10)
    canvas=tk.Canvas(area,highlightthickness=0);scroll=ttk.Scrollbar(area,orient='vertical',command=canvas.yview)
    scroll.pack(side='right',fill='y');canvas.pack(side='left',fill='both',expand=True);canvas.configure(yscrollcommand=scroll.set)
    table=ttk.Frame(canvas);item=canvas.create_window((0,0),window=table,anchor='nw')
    table.bind('<Configure>',lambda e:canvas.configure(scrollregion=canvas.bbox('all')))
    canvas.bind('<Configure>',lambda e:canvas.itemconfigure(item,width=e.width))
    table.columnconfigure(0,weight=1)
    for i,label in enumerate(['ADS / Intro',t('Loại / Mức ưu tiên','Type / Priority'),'1','2','3','4','5','6','']):ttk.Label(table,text=label).grid(row=0,column=i,padx=7,pady=6)
    note=tk.StringVar();ttk.Label(parent,textvariable=note,wraplength=1100).pack(fill='x',padx=10,pady=5)
    def changed(entry,cycle):
        dirty.add(entry['id']);reset.discard(entry['id'])
        if entry['kind']=='rule' and re.search(r'BMD|WOW',entry['name'],re.I) and variables[entry['id']][cycle-1].get():
            family=next(x for x in ('BMD','WOW') if x in entry['name'].upper())
            for other in definitions:
                if other['id']!=entry['id'] and other['kind']=='rule' and family in other['name'].upper():
                    variables[other['id']][cycle-1].set(False);dirty.add(other['id']);reset.discard(other['id'])
        note.set(t('Chưa lưu — bấm Xác nhận.','Unsaved — click Confirm.'))
    def restore(entry):
        for c,v in enumerate(variables[entry['id']],1):v.set(c in entry['cycles'])
        reset.add(entry['id']);dirty.add(entry['id']);note.set(t('Bấm Xác nhận để về quy tắc gốc.','Click Confirm to restore defaults.'))
    row_styles=ttk.Style(table);highlight={'row':None};paint_rows={}
    def paint(n,active=False):
        background,style_prefix,base=paint_rows[n]
        color='#FFF1B8' if active else base
        background.configure(background=color)
        for kind in ('TLabel','TCheckbutton'):
            row_styles.configure(style_prefix+'.'+kind,background=color)
            row_styles.map(style_prefix+'.'+kind,background=[('active',color),('disabled',color)])
    def highlight_row(n):
        previous=highlight['row']
        if previous is not None and previous!=n:paint(previous)
        highlight['row']=n;paint(n,True)
    def leave_row(n):
        def check():
            if not table.winfo_exists() or highlight['row']!=n:return
            background=paint_rows[n][0]
            x,y=table.winfo_pointerxy()
            if not (background.winfo_rootx()<=x<background.winfo_rootx()+background.winfo_width()
                    and background.winfo_rooty()<=y<background.winfo_rooty()+background.winfo_height()):
                paint(n);highlight['row']=None
        table.after_idle(check)
    for n,entry in enumerate(definitions,1):
        base='#EDF4FB' if n%2 else '#FFFFFF'
        style_prefix=f'AdjustRow{id(table)}_{n}'
        background=tk.Frame(table,background=base)
        background.grid(row=n,column=0,columnspan=9,sticky='nsew')
        paint_rows[n]=(background,style_prefix,base);paint(n)
        selected=saved.get(entry['id'],entry)['cycles']
        ttk.Label(table,text=entry['name'],wraplength=620,style=style_prefix+'.TLabel').grid(row=n,column=0,sticky='w',padx=7,pady=6)
        priority=entry.get('priority_class') or entry['category']
        badge={'PRIORITY':t('★ Ưu tiên','★ Priority'),'DO_NOT_SKIP':'⚠ DO NOT SKIP',
               'OPTIONAL':t('ADS thường','Regular ADS'),'Fixed / Intro':t('Cố định / Intro','Fixed / Intro')}.get(priority,priority)
        if entry['kind']=='rule' and priority in ('PRIORITY','DO_NOT_SKIP'):badge=t('Cố định / Intro','Fixed / Intro')+'\n'+badge
        ttk.Label(table,text=badge,foreground='#B3261E' if priority=='DO_NOT_SKIP' else '#9A5700' if priority=='PRIORITY' else '#334155',
                  font=('Segoe UI',9,'bold') if priority in ('PRIORITY','DO_NOT_SKIP') else ('Segoe UI',9),
                  style=style_prefix+'.TLabel').grid(row=n,column=1,padx=7)
        variables[entry['id']]=[tk.BooleanVar(value=c in selected) for c in range(1,7)]
        for c,v in enumerate(variables[entry['id']],1):
            ttk.Checkbutton(table,variable=v,style=style_prefix+'.TCheckbutton',command=lambda e=entry,c=c:changed(e,c)).grid(row=n,column=c+1,padx=12)
        ttk.Button(table,text='↺',width=3,command=lambda e=entry:restore(e)).grid(row=n,column=8,padx=5)
        background.lower()
        for widget in table.grid_slaves(row=n):
            widget.bind('<Enter>',lambda event,n=n:highlight_row(n),add='+')
            widget.bind('<Leave>',lambda event,n=n:leave_row(n),add='+')
    buttons=ttk.Frame(parent);buttons.pack(fill='x',padx=10,pady=8)
    def confirm():
        if is_busy():return
        current=read(config['episode'])
        for e in definitions:
            if e['id'] not in dirty:continue
            if e['id'] in reset:current.pop(e['id'],None)
            else:current[e['id']]=dict(kind=e['kind'],name=e['name'],cycles=[c for c,v in enumerate(variables[e['id']],1) if v.get()])
        # Validate effective Long/Short choices, including untouched defaults.
        effective={e['id']:current.get(e['id'],e) for e in definitions}
        for family in ('BMD','WOW'):
            for c in range(1,7):
                if sum(r['kind']=='rule' and family in r['name'].upper() and c in r['cycles'] for r in effective.values())>1:
                    messagebox.showerror('Adjust ADS',f'{family}: Long + Short, Cycle {c}',parent=parent);return
        try:save(config['episode'],current)
        except Exception as exc:messagebox.showerror('Adjust ADS',str(exc),parent=parent);return
        from missing_media import set_ad_skip,set_one_time_ad_skip
        for e in definitions:
            if e['id'] in dirty and e['id'] not in reset and e['kind']=='ad' and current[e['id']]['cycles']:
                set_ad_skip(config['episode'],e['name'],False)
                set_one_time_ad_skip(config['episode'],e['name'],False)
        dirty.clear();reset.clear();on_save()
        note.set(t('Đã lưu cho EP này. Chạy tất cả để áp dụng; QC vẫn theo quy tắc gốc.',
                   'Saved for this EP. Run all to apply; QC still follows original rules.'))
    ttk.Button(buttons,text=t('Xác nhận','Confirm'),command=confirm).pack(side='right')
    ttk.Button(buttons,text=t('Về quy tắc gốc','Restore defaults'),command=lambda:[restore(e) for e in definitions]).pack(side='left')
    ttk.Label(buttons,text=t('Bỏ cả Long và Short → intro thường.','Uncheck both Long and Short → normal intro.')).pack(side='left',padx=15)
    from pip_help import help_button
    help_button(buttons,'ads_adjust')
    return canvas
