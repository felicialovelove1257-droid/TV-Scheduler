"""Explicit file selection and durable missing-media repairs for Run all."""
import json
import os
import re
from pathlib import Path
from portable_paths import ADS_ROOT, EXPORT_ROOT

BASE=Path(__file__).resolve().parent
_ONE_TIME_TEASER_SKIPS={}
_ONE_TIME_AD_SKIPS={}


def atomic_json(path, data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    stage=path.with_suffix('.saving.json')
    stage.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    os.replace(stage,path)


def choices_path(episode):
    return BASE/'configs'/f'EP_{episode}_source_choices.json'


def source_choices(episode):
    path=choices_path(episode)
    return json.loads(path.read_text('utf-8')) if path.exists() else {'items':[]}


def episode_name_issue(row, episode, program):
    """Only propose recognized current-day content; FN re-air and teasers have own rules."""
    from episode_scanner import normalize_episode_order, proposed_name
    if row.get('manual_kind') or row.get('draft_duration'):return None
    name=row.get('source_name','')
    normalized=normalize_episode_order(name.replace('_',' '),program)
    match=re.match(r'^(\d{4})\s+',normalized)
    if not match or int(match[1])==int(episode):return None
    if re.search(r'\b(?:TSER|TEASER)\b|\bNWN\s+(?:SEG\s*|S)1\s*B\b',normalized,re.I):return None
    corrected=str(episode)+normalized[match.end(1):]
    target,rule=proposed_name(corrected,int(episode),program)
    if rule in ('review','event-ad') or rule.startswith('teaser'):return None
    return dict(source_episode=int(match[1]),target_name=target,rule=rule)


def set_episode_acceptance(config, row, accepted):
    data=source_choices(config['episode'])
    path=row['source_path']
    data['items']=[r for r in data['items'] if not (r.get('manual_kind')=='episode-name' and r['source_path']==path)]
    if accepted:
        proposal=row.get('episode_name_issue')
        if not proposal:raise ValueError('No recognized EP correction is available.')
        signature=Path(path).stat()
        item=dict(row,rule=proposal['rule'],target_name=proposal['target_name'],
                  target_path=str(Path(config['local_dir'])/proposal['target_name']),
                  manual_kind='episode-name',accepted_signature=[signature.st_size,signature.st_mtime_ns])
        data['items'].append(item)
    atomic_json(choices_path(config['episode']),data)


def valid_episode_acceptance(row):
    if row.get('manual_kind')!='episode-name':return True
    try:
        stat=Path(row['source_path']).stat()
        return row.get('accepted_signature')==[stat.st_size,stat.st_mtime_ns]
    except OSError:return False


def skipped_ads(episode):
    return source_choices(episode).get('skipped_ads',[])


def set_ad_skip(episode,name,skip=True):
    from schedule_assets import filename_key
    data=source_choices(episode)
    data['skipped_ads']=[n for n in data.get('skipped_ads',[]) if filename_key(n)!=filename_key(name)]
    if skip:data['skipped_ads'].append(name)
    atomic_json(choices_path(episode),data)


def one_time_skipped_ads(episode):
    return list(_ONE_TIME_AD_SKIPS.get(int(episode),set()))


def set_one_time_ad_skip(episode,name,skip=True):
    from schedule_assets import filename_key
    episode=int(episode);slots=_ONE_TIME_AD_SKIPS.setdefault(episode,set())
    existing=next((value for value in slots if filename_key(value)==filename_key(name)),None)
    if existing:slots.discard(existing)
    if skip:slots.add(name)
    if not slots:_ONE_TIME_AD_SKIPS.pop(episode,None)


def skipped_teaser_slots(episode):
    return {str(name).upper() for name in source_choices(episode).get('skipped_teaser_slots',[])}


def set_teaser_skip(episode,name,skip=True):
    slot=str(name).upper()
    data=source_choices(episode)
    slots={str(value).upper() for value in data.get('skipped_teaser_slots',[])}
    if skip:slots.add(slot)
    else:slots.discard(slot)
    data['skipped_teaser_slots']=sorted(slots)
    atomic_json(choices_path(episode),data)


def one_time_teaser_slots(episode):
    return set(_ONE_TIME_TEASER_SKIPS.get(int(episode),set()))


def set_one_time_teaser_skip(episode,name,skip=True):
    episode=int(episode);slot=str(name).upper()
    slots=_ONE_TIME_TEASER_SKIPS.setdefault(episode,set())
    if skip:slots.add(slot)
    else:slots.discard(slot)
    if not slots:_ONE_TIME_TEASER_SKIPS.pop(episode,None)


def clear_one_time_skips(episode):
    if episode is not None:
        _ONE_TIME_TEASER_SKIPS.pop(int(episode),None)
        _ONE_TIME_AD_SKIPS.pop(int(episode),None)


def fn_set(selected):
    """Use event identity, not the entire folder, to avoid mixing FN sets."""
    selected=Path(selected)
    def identity(path):
        from fn_rules import identity as shared_identity
        return shared_identity(path.name)
    if selected.is_dir():
        starts=[p for p in selected.glob('*.mp4') if identity(p) and identity(p)[1] in ((1,'A'),(1,''))]
        if len(starts)!=1:raise ValueError('Choose the P1A file: this folder contains zero or multiple FN sets.')
        selected=starts[0]
    ident=identity(selected)
    if not ident:raise ValueError('Choose an NWN S1B part file (for example P1A).')
    groups={}
    for path in selected.parent.glob('*.mp4'):
        found=identity(path)
        if found and found[0]==ident[0]:groups.setdefault(found[1],[]).append(path)
    if not groups:raise ValueError('The selected FN file is no longer available.')
    for number in {part[0] for part in groups}:
        letters=sorted(part[1] for part in groups if part[0]==number and part[1])
        if letters:
            expected=[chr(c) for c in range(ord('A'),ord(letters[-1])+1)]
            if letters!=expected:raise ValueError('FN set has missing split parts for P'+str(number))
            groups.pop((number,''),None)
    chosen=[]
    for part,paths in sorted(groups.items()):
        def rank(p):
            versions=re.findall(r'(?:^|[ _])V(\d+)(?=[ _.]|$)',p.stem,re.I)
            return max(map(int,versions),default=0),p.stat().st_mtime_ns
        paths.sort(key=rank,reverse=True)
        if len(paths)>1 and rank(paths[0])==rank(paths[1]):raise ValueError('Ambiguous FN versions for part '+str(part))
        chosen.append(paths[0])
    numbers={part[0] for part in groups}
    if numbers!=set(range(1,max(numbers)+1)):raise ValueError('FN set has missing part numbers. Select a complete set.')
    if (1,'A') in groups and (1,'B') not in groups:raise ValueError('FN P1B is missing from the selected set.')
    return chosen,int(ident[0][0])


def select_fn(config, selected):
    from episode_scanner import proposed_name
    from create_episode import source_duration
    paths,episode=fn_set(selected)
    rows=[]
    for path in paths:
        source_duration(path)  # Validate every member before saving the selection.
        target,rule=proposed_name(path.name,config['episode'],config['program'])
        rows.append(dict(rule=rule,source_name=path.name,source_path=str(path),target_name=target,
                         target_path=str(Path(config['local_dir'])/target),manual_kind='fn'))
    data=source_choices(config['episode'])
    data['items']=[r for r in data['items'] if r.get('manual_kind')!='fn']+rows
    atomic_json(choices_path(config['episode']),data)
    return rows


def select_teaser(config, selected, name):
    from episode_scanner import proposed_name
    from create_episode import source_duration
    from teaser_selection import eligible_teaser
    from teaser_selection import is_fn_teaser
    if name=='FN' and not is_fn_teaser(Path(selected).name):
        raise ValueError('Select a TSER/TEASER FN file, not an NWN S1B program part.')
    path=Path(selected);source_duration(path)
    target,rule=proposed_name(path.name,config['episode'],config['program'])
    if name=='FN':target='TEASER FN.mp4';rule='teaser-fn'
    elif not rule.startswith('teaser') or not eligible_teaser(target,config['episode']):
        raise ValueError('Select the correct next-day teaser (or the valid AP campaign file).')
    if name=='WOW' and not re.search(r'\bWOW\b',target,re.I):raise ValueError('Select the WOW teaser.')
    if name=='AP' and not re.search(r'\bAP\b',target,re.I):raise ValueError('Select the AP teaser.')
    if name=='SHOW' and re.search(r'\b(?:FN\d*|WOW|AP)\b',target,re.I):raise ValueError('Select the next-day show teaser.')
    row=dict(rule=rule,source_name=path.name,source_path=str(path),target_name=target,
             target_path=str(Path(config['local_dir'])/target),manual_kind='teaser',manual_slot=name)
    data=source_choices(config['episode'])
    data['items']=[r for r in data['items'] if r.get('manual_slot')!=name]+[row]
    atomic_json(choices_path(config['episode']),data)
    return [row]


def select_ad(config, selected, name):
    from create_episode import make_placeholder,source_duration
    from schedule_assets import create_temps,key,filename_key
    source=Path(selected).resolve()
    if re.search(r'need.*fix|do[ _]*not[ _]*air|[\\/]not air[\\/]',str(source),re.I):
        raise ValueError('This file is marked as needing repair or not for airing.')
    try:relative=source.relative_to(ADS_ROOT.resolve())
    except ValueError:
        try:relative=source.relative_to((EXPORT_ROOT/'@ ADS').resolve())
        except ValueError:relative=Path('_SELECTED')/source.parent.name/source.name
    target=ADS_ROOT/relative if create_temps(config) else source
    before=(source.stat().st_size,source.stat().st_mtime_ns)
    if source!=target.resolve():
        stage=target.with_suffix('.selected.mp4')
        try:
            detail=make_placeholder(source,stage)
            if before!=(source.stat().st_size,source.stat().st_mtime_ns):raise ValueError('Source changed while reading. Retry after upload finishes.')
            os.replace(stage,target)
        finally:
            if stage.exists():stage.unlink()
    else:detail={'seconds':source_duration(source)[0]}
    path=BASE/'approved_ads.json'
    data=json.loads(path.read_text('utf-8')) if path.exists() else {'items':[]}
    data['items']=[r for r in data['items'] if key(r['name'])!=key(name)]
    data['items'].append(dict(name=name,path=str(target),source=str(source),seconds=detail['seconds'],
                              source_size=before[0],source_mtime_ns=before[1],user_selected=True))
    atomic_json(path,data)
    return [dict(target_name=target.name,source_path=str(source),target_path=str(target))]


def issues(config, result=None, include_ready=False):
    from schedule_assets import Assets,filename_key
    from teaser_selection import eligible_teaser
    from wow_rules import needs_next_wow_teaser
    from ap_rules import ap_campaign
    assets=Assets(config);items=config.get('rename_preview',{}).get('items',[])
    selected=source_choices(config['episode'])['items']
    items=items+selected
    available=[r['target_name'] for r in items if (
        r.get('draft_duration') or Path(r['source_path']).is_file() or Path(r['target_path']).is_file()
    )] if assets.create_temps else [p.name for p in assets.episode_media]
    settings=config.get('schedule_settings',{});out=[]
    for row in config.get('rename_preview',{}).get('items',[]):
        proposal=row.get('episode_name_issue')
        if not proposal:
            if row.get('rule')=='review' and not include_ready:
                out.append(dict(kind='qc',name=row.get('source_name',row.get('target_name','')),
                                detail='Chưa nhận diện được loại file. Kiểm tra tên hoặc chọn loại trong Nội dung EP trước khi tạo.'))
            continue
        accepted=row.get('manual_kind')=='episode-name' and valid_episode_acceptance(row)
        if accepted and not include_ready:continue
        out.append(dict(kind='episode-name',name=row['source_name'],row=row,ready=accepted,
                        detail=f"Sai EP: {proposal['source_episode']} → {config['episode']}\n"+proposal['target_name']))
    ads_info=config.get('ads',{})
    if ads_info.get('source_row') is None:
        out.append(dict(kind='qc',name=f"INPUT_3 has no ADS row for EP {config['episode']}.",detail='Update and save INPUT.xlsx, then stop Run all and Scan EP again. The daily ADS list is unavailable; MT fitting may fail.'))
    elif not ads_info.get('items'):
        out.append(dict(kind='qc',name=f"INPUT_3: the ADS row for EP {config['episode']} is empty.",detail='Check whether this day intentionally has no ADS. If not, update INPUT.xlsx and Scan EP again.'))
    if settings.get('fn'):
        found_fn=any(re.search(r'\bNWN S1B\b',n,re.I) for n in available)
        if include_ready or not found_fn:
            out.append(dict(kind='fn',name='FN S1B set',detail='Choose P1A to load its complete set.',ready=found_fn))
    teasers=[n for n in available if re.match(r'^(TSER|TEASER) ',n,re.I) and eligible_teaser(n,config['episode'])]
    required=[];skipped_slots=skipped_teaser_slots(config['episode']);one_time_slots=one_time_teaser_slots(config['episode'])
    if settings.get('fn') and settings.get('tser_fn',True):required.append('FN')
    if needs_next_wow_teaser(config):required.append('WOW')
    if ap_campaign(config['episode']):required.append('AP')
    required.append('SHOW')
    if include_ready:required=list(dict.fromkeys(required+sorted(skipped_slots|one_time_slots)))
    for slot in required:
        matching=list(dict.fromkeys(n for n in teasers if ((not re.search(r'\b(?:FN\d*|WOW|AP)\b',n,re.I)) if slot=='SHOW' else bool(re.search(r'\b'+slot+r'\d*\b',n,re.I)))))
        found=bool(matching)
        if include_ready or not found:
            mode='today' if slot in skipped_slots else 'once' if slot in one_time_slots else ''
            out.append(dict(kind='teaser',name=slot,detail='\n'.join(matching) if found else 'Missing teaser '+slot,ready=found,skipped=bool(mode),skipped_mode=mode))
    ads=list(config.get('ads',{}).get('items',[]))
    if include_ready:
        known={filename_key(a['name']) for a in ads}
        ads += [dict(name=n) for n in skipped_ads(config['episode'])+one_time_skipped_ads(config['episode']) if filename_key(n) not in known]
    for ad in ads:
        from ads_adjust import read as read_ads_adjust
        from schedule_assets import key as ad_key
        override=read_ads_adjust(config['episode']).get('ad:'+ad_key(ad['name']))
        if not include_ready and override is not None and not override['cycles']:continue
        # These INPUT labels are handled by the program/fixed-slot builder,
        # not by the ordinary ADS resolver (same exclusions as finish_schedule).
        if re.search(r'M QY Warn|Daily News Scroll|AD_SMTV INTRO',ad['name'],re.I):continue
        found_ad=assets._resolve_unfiltered(ad['name']) if include_ready else assets.resolve(ad['name'])
        if include_ready or not found_ad:
            detail=ad.get('priority_class','OPTIONAL')
            if found_ad:
                from ad_groups import identity
                group=getattr(assets,'groups',{}).get(identity(found_ad))
                if group:
                    seconds=sum(p['seconds'] for p in group['parts'])
                    detail+=f"\nGroup: {len(group['parts'])} files — {int(seconds)//60}:{int(seconds)%60:02}\n"+' → '.join(Path(p['path']).name for p in group['parts'])
                else:detail+='\n'+str(found_ad)
            out.append(dict(kind='ad',name=ad['name'],detail=detail,ready=bool(found_ad)))
    if result:
        for ad in result.get('unresolved_ads',[]):
            if not assets.resolve(ad['name']):out.append(dict(kind='ad',name=ad['name'],detail=ad.get('priority','OPTIONAL')))
        for message in result.get('missing',[]):
            prefixes=('Thiếu file: ', 'Missing file: ')
            file_name=next((message[len(p):] for p in prefixes if message.startswith(p)),None)
            if file_name and not assets.resolve(file_name):
                out.append(dict(kind='ad',name=file_name,detail='Missing rule / fixed insertion file'))
                continue
            # Known file issues already have selectable rows above. Other QC
            # problems (timing, segment gaps, placeholders) remain visible.
            out.append(dict(kind='qc',name=message,detail='Review QC / INPUT; Retry after corrections.'))
    # Keep the INPUT column heading as a search hint, not a guessed path.
    from schedule_assets import key
    folders={}
    for ad in config.get('ads',{}).get('items',[]):
        category=str(ad.get('category') or '').strip()
        if category:
            values=folders.setdefault(key(ad['name']),[])
            if category not in values:values.append(category)
    for issue in out:
        issue['folder']=' / '.join(folders.get(key(issue['name']),[])) if issue['kind']=='ad' else ''
    saved_ads={filename_key(name) for name in skipped_ads(config['episode'])}
    once_ads={filename_key(name) for name in one_time_skipped_ads(config['episode'])}
    for issue in out:
        if issue['kind']=='ad':
            item_key=filename_key(issue['name'])
            mode='today' if item_key in saved_ads else 'once' if item_key in once_ads else ''
            issue['skipped']=bool(mode);issue['skipped_mode']=mode
        elif issue['kind']!='teaser':issue['skipped']=False
    seen=set();return_rows=[]
    for r in out:
        k=(r['kind'],r['name'])
        if k not in seen:seen.add(k);return_rows.append(r)
    return [r for r in return_rows if (r['kind']!='qc' if include_ready else not r.get('skipped'))]


def resolve_dialog(parent, config, result=None, manage=False):
    """Returns cancel / continue / retry; individual successful repairs persist."""
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    import threading,queue
    pending=issues(config,result,include_ready=manage)
    if not pending and not manage:return 'continue',False
    window=tk.Toplevel(parent);window.title(('Files / Skip — EP '+str(config['episode'])) if manage else 'Run all - missing files and QC')
    width=min(1250,window.winfo_screenwidth()-32)
    height=max(400,window.winfo_screenheight()-110)
    window.geometry(f'{width}x{height}')
    window.minsize(min(900,width),min(500,height))
    window.transient(parent);window.grab_set()
    ttk.Label(window,text='Browse beside each item. FN: select P1A to load its set. Green check = file selection checked and saved.').pack(anchor='w',padx=12,pady=10)
    notebook=ttk.Notebook(window);notebook.pack(fill='both',expand=True,padx=12)
    frame=ttk.Frame(notebook);notebook.add(frame,text='Files / Skip')
    adjust_page=ttk.Frame(notebook);notebook.add(adjust_page,text='Adjust ADS')
    canvas=tk.Canvas(frame,highlightthickness=0)
    scroll=ttk.Scrollbar(frame,orient='vertical',command=canvas.yview);canvas.configure(yscrollcommand=scroll.set)
    scroll.pack(side='right',fill='y');canvas.pack(side='left',fill='both',expand=True)
    table=ttk.Frame(canvas);item=canvas.create_window((0,0),window=table,anchor='nw')
    table.bind('<Configure>',lambda e:canvas.configure(scrollregion=canvas.bbox('all')))
    canvas.bind('<Configure>',lambda e:canvas.itemconfigure(item,width=e.width))
    window.bind('<MouseWheel>',lambda e:canvas.yview_scroll(int(-e.delta/120),'units'))
    table.columnconfigure(2,weight=3);table.columnconfigure(3,weight=2)
    for col,label in enumerate(('Type','Folder','File / QC issue','Status','Select file')):
        ttk.Label(table,text=label,font=('Segoe UI',10,'bold')).grid(row=0,column=col,sticky='w',padx=8,pady=8)
    status=tk.StringVar();ttk.Label(window,textvariable=status,wraplength=1040).pack(fill='x',padx=12,pady=8)
    buttons=ttk.Frame(window);buttons.pack(fill='x',padx=12,pady=10)
    from pip_help import help_button
    help_button(buttons,'files')
    state={'answer':'cancel','changed':False,'busy':False};messages=queue.Queue();controls=[];labels={}
    from ads_adjust import add_tab
    def adjusted():
        state['changed']=True
        status.set('Adjust ADS saved for this EP. Rebuild to apply; QC still checks original INPUT.')
    adjust_canvas=add_tab(adjust_page,config,adjusted,lambda:state['busy'])
    window.bind('<MouseWheel>',lambda e:(adjust_canvas if notebook.select()==str(adjust_page) else canvas).yview_scroll(int(-e.delta/120),'units'))
    def row_status(idx,text,ok=False):
        labels[idx].configure(text=text,foreground='#168047' if ok else '#b3261e')
    def finish(answer):
        if state['busy']:return
        if answer!='cancel' and not manage and any(r['kind']=='episode-name' and not r.get('ready') for r in pending):
            status.set('Cần xác nhận file sai EP hoặc sửa tên rồi kiểm tra lại.')
            if answer!='retry':return
        state['answer']=answer;window.destroy()
    def accept_episode(idx,var):
        try:
            issue=pending[idx]
            set_episode_acceptance(config,issue['row'],var.get())
            issue['ready']=var.get();state['changed']=True
            row_status(idx,('Đã đồng ý dùng cho EP này' if var.get() else 'Chưa đồng ý dùng')+'\n'+issue['detail'],var.get())
        except Exception as exc:
            var.set(False);row_status(idx,str(exc))
    def toggle_skip(idx,mode='today'):
        if state['busy']:return
        issue=pending[idx]
        if issue['kind']=='teaser':
            set_teaser_skip(config['episode'],issue['name'],mode=='today')
            set_one_time_teaser_skip(config['episode'],issue['name'],mode=='once')
            skip=mode!='undo';issue['skipped_mode']=mode if skip else ''
        else:
            set_ad_skip(config['episode'],issue['name'],mode=='today')
            set_one_time_ad_skip(config['episode'],issue['name'],mode=='once')
            skip=mode!='undo';issue['skipped_mode']=mode if skip else ''
        issue['skipped']=skip;state['changed']=True
        skip_buttons[idx].configure(text=('Skipped today ▾' if mode=='today' else 'Skipped once ▾' if mode=='once' else 'Skip ▾'))
        message=('Skipped for this EP — will not be used.' if mode=='today' else
                 'Skipped once — next Run all only.' if mode=='once' else '✓ Found — can replace' if issue.get('ready') else 'Missing / not recognized')
        row_status(idx,message,skip or issue.get('ready',False))
        status.set('Saved for this EP. Run all to apply.' if manage else 'Saved. Click Recheck and continue to rebuild the schedule.')
    skip_buttons={}
    def choose(idx,folder=False,group=False):
        if state['busy']:return
        issue=pending[idx]
        if group:
            from ad_groups import choose_group
            selected=choose_group(window,issue['name'])
        else:
            selected=(filedialog.askdirectory(parent=window,title='Select the S1B folder') if folder else
                      filedialog.askopenfilename(parent=window,title='Select file for '+issue['name'],filetypes=[('Media files','*.mp4 *.mov *.mxf *.mkv *.avi *.wav *.mp3'),('All files','*.*')]))
        if not selected:return
        if issue['kind']=='fn':
            try:paths,_=fn_set(selected)
            except Exception as exc:
                row_status(idx,'✗ '+str(exc));return
            if not messagebox.askokcancel('Selected FN set','Use these parts?\n\n'+'\n'.join(p.name for p in paths),parent=window):return
        state['busy']=True;row_status(idx,'Checking duration / creating temp...')
        for child in controls:child.configure(state='disabled')
        def work():
            try:
                if group:
                    from ad_groups import save_group
                    rows=save_group(config,selected,issue['name'])
                elif issue['kind']=='fn':rows=select_fn(config,selected)
                elif issue['kind']=='teaser':rows=select_teaser(config,selected,issue['name'])
                else:rows=select_ad(config,selected,issue['name'])
                if group or issue['kind']=='ad':
                    try:
                        from recognition_sync import queue_choice
                        queue_choice(issue['name'],config['episode'])
                    except Exception as exc:
                        rows[0]['sync_warning']='ADS saved locally; shared recognition could not be queued: '+str(exc)
                messages.put((True,rows))
            except Exception as exc:messages.put((False,str(exc)))
        def poll():
            try:ok,value=messages.get_nowait()
            except queue.Empty:window.after(100,poll);return
            state['busy']=False
            for child in controls:child.configure(state='normal')
            if ok:
                state['changed']=True
                issue['ready']=True
                if issue['kind'] in ('ad','teaser'):
                    if issue['kind']=='teaser':
                        set_teaser_skip(config['episode'],issue['name'],False)
                        set_one_time_teaser_skip(config['episode'],issue['name'],False)
                    else:
                        set_ad_skip(config['episode'],issue['name'],False)
                        set_one_time_ad_skip(config['episode'],issue['name'],False)
                    issue['skipped']=False;issue['skipped_mode']=''
                    skip_buttons[idx].configure(text='Skip ▾')
                row_status(idx,'✓ Checked and saved\n'+('\n'.join(selected) if group else selected),True)
                if group:
                    from schedule_assets import Assets
                    from ad_groups import identity
                    refreshed=Assets(config);saved=refreshed.groups[identity(value[0]['target_path'])]
                    seconds=int(round(saved['seconds']))
                    row_status(idx,f"✓ Group: {len(saved['parts'])} files — {seconds//60}:{seconds%60:02}\n"+' → '.join(Path(p['path']).name for p in saved['parts']),True)
                status.set('Saved: '+', '.join(r['target_name'] for r in value))
                if value and value[0].get('sync_warning'):
                    messagebox.showwarning('ADS sync',value[0]['sync_warning'],parent=window)
            else:row_status(idx,'✗ '+value);status.set('Selection failed; choose another file or retry.')
        threading.Thread(target=work,daemon=True).start();window.after(100,poll)
    for i,r in enumerate(pending):
        row=i+1
        ttk.Label(table,text=r['kind'].upper()).grid(row=row,column=0,sticky='nw',padx=8,pady=9)
        ttk.Label(table,text=r.get('folder') or '—',wraplength=170).grid(row=row,column=1,sticky='nw',padx=8,pady=9)
        ttk.Label(table,text=r['name'],wraplength=380).grid(row=row,column=2,sticky='nw',padx=8,pady=9)
        ready=r.get('ready',False)
        label=ttk.Label(table,text=('✓ Found — can replace' if ready else '✗ '+('Needs review' if r['kind']=='qc' else 'Missing / not recognized'))+'\n'+r['detail'],wraplength=320,foreground='#168047' if ready else '#b3261e')
        label.grid(row=row,column=3,sticky='nw',padx=8,pady=9);labels[i]=label
        if r['kind']!='qc':
            actions=ttk.Frame(table);actions.grid(row=row,column=4,sticky='ne',padx=8,pady=9)
            if r['kind']=='episode-name':
                var=tk.BooleanVar(value=ready)
                button=ttk.Checkbutton(actions,text='Đồng ý dùng cho EP này',variable=var,command=lambda idx=i,v=var:accept_episode(idx,v))
                button.pack(side='left');button._accept_var=var;controls.append(button)
                continue
            button=ttk.Button(actions,text='Browse...',command=lambda idx=i:choose(idx));button.pack(side='left');controls.append(button)
            if r['kind']=='ad':
                from ui_language import get_language
                button=ttk.Button(actions,text='Chọn nhóm ADS' if get_language()=='vi' else 'ADS group...',command=lambda idx=i:choose(idx,group=True))
                button.pack(side='left',padx=3);controls.append(button)
            if r['kind'] in ('ad','teaser'):
                mode=r.get('skipped_mode','')
                text='Skipped today ▾' if mode=='today' else 'Skipped once ▾' if mode=='once' else 'Skip ▾'
                button=ttk.Menubutton(actions,text=text);menu=tk.Menu(button,tearoff=False);button.configure(menu=menu)
                menu.add_command(label='Skip today',command=lambda idx=i:toggle_skip(idx,'today'))
                menu.add_command(label='Skip 1 time',command=lambda idx=i:toggle_skip(idx,'once'))
                menu.add_separator();menu.add_command(label='Undo skip',command=lambda idx=i:toggle_skip(idx,'undo'))
                button.pack(side='left',padx=4);controls.append(button);skip_buttons[i]=button
                if mode=='today':row_status(i,'Skipped for this EP — will not be used.',True)
                elif mode=='once':row_status(i,'Skipped once — this Run all only.',True)
            if r['kind']=='fn':
                button=ttk.Button(actions,text='Folder...',command=lambda idx=i:choose(idx,True));button.pack(side='left',padx=4);controls.append(button)
    row_styles=ttk.Style(table);paint_rows={};highlight={'row':None}
    def paint_row(row,active=False):
        background,prefix,base=paint_rows[row]
        color='#FFF1B8' if active else base
        background.configure(background=color)
        for kind in ('TLabel','TFrame','TCheckbutton'):
            row_styles.configure(prefix+'.'+kind,background=color)
            row_styles.map(prefix+'.'+kind,background=[('active',color),('disabled',color)])
    def enter_row(row):
        previous=highlight['row']
        if previous is not None and previous!=row:paint_row(previous)
        highlight['row']=row;paint_row(row,True)
    def leave_row(row):
        def check():
            if not table.winfo_exists() or highlight['row']!=row:return
            background=paint_rows[row][0]
            x,y=table.winfo_pointerxy()
            if not (background.winfo_rootx()<=x<background.winfo_rootx()+background.winfo_width()
                    and background.winfo_rooty()<=y<background.winfo_rooty()+background.winfo_height()):
                paint_row(row);highlight['row']=None
        table.after_idle(check)
    def bind_row(widget,row,prefix):
        for cls,kind in ((ttk.Label,'TLabel'),(ttk.Frame,'TFrame'),(ttk.Checkbutton,'TCheckbutton')):
            if isinstance(widget,cls):widget.configure(style=prefix+'.'+kind);break
        widget.bind('<Enter>',lambda event,n=row:enter_row(n),add='+')
        widget.bind('<Leave>',lambda event,n=row:leave_row(n),add='+')
        for child in widget.winfo_children():
            if not isinstance(child,tk.Menu):bind_row(child,row,prefix)
    for row in range(1,len(pending)+1):
        cells=table.grid_slaves(row=row)
        base='#EDF4FB' if row%2 else '#FFFFFF';prefix=f'SkipRow{id(table)}_{row}'
        background=tk.Frame(table,background=base)
        background.grid(row=row,column=0,columnspan=5,sticky='nsew');background.lower()
        paint_rows[row]=(background,prefix,base);paint_row(row)
        for widget in [background,*cells]:bind_row(widget,row,prefix)
    choices=[('Close','continue')] if manage else [('Stop Run all','cancel'),('Continue / view QC','continue'),('Recheck and continue','retry')]
    for text,answer in choices:
        button=ttk.Button(buttons,text=text,command=lambda a=answer:finish(a));button.pack(side='right',padx=5);controls.append(button)
    window.protocol('WM_DELETE_WINDOW',lambda:finish('cancel'))
    parent.wait_window(window)
    return state['answer'],state['changed']
