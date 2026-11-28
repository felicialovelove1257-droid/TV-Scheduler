"""Import a running playlist, freeze its prefix, and refit only the future tail."""
import copy
import json
import math
import re
from pathlib import Path


def live_media_records(base, episode):
    path=Path(base)/'configs'/f'EP_{int(episode)}_live_media.json'
    return json.loads(path.read_text('utf-8')) if path.exists() else []


def prepare_live_media(base, config, paths, mode):
    """Stage selected sources without replacing any media used by the frozen prefix."""
    if not paths:return []
    import hashlib
    import os
    import tempfile
    import time
    from create_episode import make_placeholder
    from episode_scanner import proposed_name
    from missing_media import atomic_json
    if not config or not config.get('episode') or not config.get('local_dir'):
        raise ValueError('Hãy Scan EP này trước để tạo temp cho file chọn thêm.')
    episode=int(config['episode']);local=Path(config['local_dir']).resolve()
    local.mkdir(parents=True,exist_ok=True)
    records=live_media_records(base,episode);files=[]
    sources=[Path(p).resolve() for p in paths]
    signatures={p:(p.stat().st_size,p.stat().st_mtime_ns) for p in sources}
    if any(p.parent!=local for p in sources):time.sleep(5)
    for source in sources:
        stat=source.stat();signature=(stat.st_size,stat.st_mtime_ns)
        if signature!=signatures[source]:raise RuntimeError('Source changed while building: '+source.name)
        if source.parent==local:
            files.append(dict(path=str(source),name=source.name,duration=measure(source)))
            continue
        name,rule=proposed_name(source.name,episode,config.get('program',{}))
        if mode=='TSER FN':name='TSER FN.mp4';rule='teaser-fn'
        old=next((r for r in records if r['source_path']==str(source) and
                  r.get('source_size')==signature[0] and r.get('source_mtime_ns')==signature[1]
                  and Path(r['target_path']).is_file()),None)
        if old:
            files.append(dict(path=old['target_path'],name=old['target_name'],duration=measure(old['target_path'])))
            continue
        target=local/name
        if target.exists():
            token=hashlib.sha256((str(source)+str(signature)).encode()).hexdigest()[:10]
            target=local/(Path(name).stem+' '+token+'.mp4')
        counter=1
        original=target
        while target.exists():
            target=original.with_name(original.stem+f' {counter}.mp4');counter+=1
        with tempfile.TemporaryDirectory(prefix='.live_build_',dir=local) as folder:
            staged=Path(folder)/target.name
            make_placeholder(source,staged)
            stat=source.stat()
            if signature!=(stat.st_size,stat.st_mtime_ns):
                raise RuntimeError('Source changed while building: '+source.name)
            duration=measure(staged)
            os.rename(staged,target)
        record=dict(source_path=str(source),source_name=source.name,target_path=str(target),
                    target_name=target.name,source_size=signature[0],source_mtime_ns=signature[1],rule=rule)
        records.append(record)
        atomic_json(Path(base)/'configs'/f'EP_{episode}_live_media.json',records)
        files.append(dict(path=str(target),name=target.name,duration=duration))
    return files


def include_live_media(rows, base, episode):
    """Prepare originals under exactly the names used by exported live playlists."""
    rows=list(rows)
    for record in live_media_records(base,episode):
        rows=[r for r in rows if r['target_name'].casefold()!=record['target_name'].casefold()]
        rows.append(dict(record))
    return rows


def clock(value):
    value=round(value)
    return f'{value//3600:02d}:{value//60%60:02d}:{value%60:02d}'


def seconds(text):
    m=re.fullmatch(r'([0-2]?\d):([0-5]\d):([0-5]\d)',text.strip())
    if not m or int(m[1])>23:raise ValueError('Nhập giờ hh:mm:ss (00:00:00–23:59:59).')
    return int(m[1])*3600+int(m[2])*60+int(m[3])


def initial_start(config):
    settings=(config or {}).get('schedule_settings',{})
    if settings.get('offset_seconds') is not None:
        offset=float(settings['offset_seconds'])
        if math.isfinite(offset):return clock((3600+offset)%86400)
    value=(config or {}).get('air_start_notice',{}).get('start_time','')
    if value:seconds(value)
    return value


def row_start(rows,index,first_clock):
    if not 0<=index<len(rows):raise ValueError('Chọn dòng bắt đầu xếp lại.')
    return (seconds(first_clock)+sum(float(r['duration']) for r in rows[:index]))%86400


def measure(path):
    from create_episode import source_duration
    if not Path(path).is_file():raise ValueError('Không tìm thấy file: '+str(path))
    value=source_duration(Path(path))[0]
    if not math.isfinite(value) or value<=0:raise ValueError('Không đọc được thời lượng: '+str(path))
    return value


def fn_teaser(row):
    return bool(re.search(r'\b(?:TSER|TEASER)[ _].*\bFN\d*\b',row['name'],re.I))


def import_playlist(path, probe=measure, *, require_meditation=True, allow_missing=False):
    path=Path(path)
    raw=path.read_bytes();text=raw.decode('utf-8-sig')
    lines=text.splitlines(keepends=True);rows=[];cycle=1;cache={};begin=0;relative=False
    saved={};resume=path.with_suffix('.resume.json')
    display_name = ''
    reported_duration = 0
    missing_paths = set()
    explicit_path = False
    if resume.exists():
        import hashlib
        candidate=json.loads(resume.read_text('utf-8'))
        if candidate.get('tail_only') and candidate.get('sha256')==hashlib.sha256(raw).hexdigest():
            saved=candidate;cycle=int(saved.get('start_cycle',1))
    for i,line in enumerate(lines):
        value=line.strip()
        if value.startswith('#EXTINF:'):
            hint, _, display_name = value.partition(',')
            display_name = display_name.strip()
            try:
                reported_duration = float(hint.removeprefix('#EXTINF:'))
            except ValueError:
                reported_duration = 0
        elif value == '#PIP-PATH:manual':
            explicit_path = True
        if not value or value.startswith('#'):continue
        if '://' in value:raise ValueError('Chỉ hỗ trợ M3U dùng file trên máy hoặc ổ mạng.')
        media=Path(value)
        if not media.is_absolute():relative=True;media=path.parent/media
        media=media.resolve()
        if allow_missing and media not in missing_paths and str(media) not in cache and not media.is_file():
            missing_paths.add(media)
        missing = media in missing_paths
        if missing:
            duration = reported_duration if math.isfinite(reported_duration) and reported_duration > 0 else 0
        else:
            if str(media) not in cache:
                cache[str(media)] = probe(media)
            duration = cache[str(media)]
        name=media.name
        match=re.search(r'CYCLE\s+(\d+)',name,re.I)
        if match:cycle=int(match[1])
        kind=('marker' if name.startswith('--') else 'meditation' if re.search(r'MED TIME',name,re.I)
              else 'teaser' if re.search(r'\b(?:TSER|TEASER)\b',name,re.I)
              else 'program' if re.match(r'\d{4}\s',name) else 'protected')
        row = dict(path=str(media),name=name,duration=duration,cycle=cycle,block=0,kind=kind,
                   number=len(rows)+1,segment=''.join(lines[begin:i+1]),raw_line=i)
        if missing:
            row['missing_media'] = True
        if display_name:
            row['display_name'] = display_name
        if explicit_path:
            row['manual_playlist_paths'] = [str(media)]
        rows.append(row)
        display_name = ''
        reported_duration = 0
        explicit_path = False
        begin=i+1
    if not rows:raise ValueError('M3U không có mục phát.')
    count=sum(r['kind']=='meditation' for r in rows)
    if require_meditation and count!=1 and not (count==0 and saved.get('mt_passed')):raise ValueError('M3U cần có đúng một mục MED TIME để xác định MT.')
    result=dict(path=str(path.resolve()),rows=rows,text=text,relative=relative,bom=raw.startswith(b'\xef\xbb\xbf'),footer=''.join(lines[begin:]),
                newline='\r\n' if '\r\n' in text else '\n')
    if saved:result['resume']=saved
    return result


def prepare_options(document, config, probe=measure):
    """Only confirmed daily ordinary ADS are editable; unknown rows stay locked."""
    from schedule_assets import Assets
    assets=Assets(config);pool=[];protected=set();ordinary=set()
    import csv
    timeline=assets.cache_path.parent/'configs'/f"EP_{config['episode']}_schedule_timeline.csv"
    if timeline.exists():
        with timeline.open(encoding='utf-8-sig',newline='') as stream:
            metadata=list(csv.DictReader(stream))
        protected.update(str(Path(r['Path']).resolve()).casefold() for r in metadata if r['Kind'] in ('fixed','PRIORITY','DO_NOT_SKIP'))
        for entry in metadata:
            path=Path(entry['Path']).resolve()
            if entry['Kind']=='optional' and path.is_file() and not re.search('SMTV INTRO|M QY|M intro',path.name,re.I) and str(path) not in getattr(assets,'groups',{}):
                ordinary.add(str(path).casefold())
                pool.append(dict(path=str(path),name=path.name,duration=probe(path),kind='optional',cycle=0,block=0))
    for ad in config.get('ads',{}).get('items',[]):
        path=assets.resolve(ad['name'])
        if not path:continue
        path=Path(path).resolve()
        if ad.get('priority_class')!='OPTIONAL':protected.add(str(path).casefold());continue
        # Compound ADS and SMTV INTRO have additional placement rules: keep locked.
        if str(path) in getattr(assets,'groups',{}) or re.search('SMTV INTRO|Daily News Scroll|M QY|M intro',ad['name'],re.I):continue
        ordinary.add(str(path).casefold())
        pool.append(dict(path=str(path),name=path.name,duration=probe(path),kind='optional',cycle=0,block=0))
    ordinary-=protected;pool=list({p['path'].casefold():p for p in pool if p['path'].casefold() in ordinary and not p['name'].startswith('ADS GROUP ')}.values())
    for row in document['rows']:
        if row['path'].casefold() in ordinary:row['kind']='optional'
        if row['kind']!='program':continue
        path=Path(row['path'])
        if re.search(r'\(No Max\)',path.name,re.I):other=path.with_name(re.sub(r'\s*\(No Max\)','',path.name,flags=re.I))
        else:other=path.with_name(path.stem+' (No Max)'+path.suffix)
        if other.is_file():row['alternative']=dict(path=str(other),name=other.name,duration=probe(other))
    return pool


def insert_content(rows,start,files,mode):
    if not files:return copy.deepcopy(rows),[]
    rows=copy.deepcopy(rows);notes=[]
    if mode!='TSER FN':
        for f in reversed(files):rows.insert(start,dict(f,cycle=rows[start]['cycle'],block=0,kind='program' if mode=='SHOW' else 'teaser' if mode=='TSER' else 'protected',added=True))
        return rows,notes
    if len(files)!=1:raise ValueError('Chọn một file TSER FN; các part chương trình dùng loại SHOW.')
    for cycle in sorted({r['cycle'] for r in rows[start:]}):
        present=sum(fn_teaser(r) for r in rows if r['cycle']==cycle)
        available=[]
        for i in range(max(0,start-1),len(rows)-1):
            r=rows[i];nxt=rows[i+1]
            if r['cycle']!=cycle or nxt['cycle']!=cycle or r['kind']!='program' or nxt['kind']!='program':continue
            s2=bool(re.search(r'\bNWN S2\b',r['name'],re.I) and re.search(r'\bNWN S3\b',nxt['name'],re.I))
            s1=bool(re.search(r'\bNWN S1C\b',r['name'],re.I))
            boundary=bool(re.search(r'\bOUT\b|\bS3\b|Daily Scroll',r['name'],re.I))
            if s2 or s1 or boundary:available.append((0 if s2 else 1 if s1 else 2,i))
        chosen=sorted(available)[:max(0,2-present)]
        for rank,i in sorted(chosen,key=lambda x:x[1],reverse=True):
            rows.insert(i+1,dict(files[0],cycle=cycle,block=0,kind='teaser',added=True,fn_insert=True,fn_rank=rank))
        if present+len(chosen)<2:notes.append(f'Cycle {cycle}: TSER FN {present+len(chosen)}/2')
    # Keep at least one per cycle. Only the second future insertion may be dropped.
    for cycle in {r['cycle'] for r in rows}:
        matches=[i for i,r in enumerate(rows) if r['cycle']==cycle and (fn_teaser(r) or r.get('fn_insert'))]
        if len(matches)>1:
            candidates=[i for i in matches if i>=start and rows[i].get('fn_insert')]
            if candidates:
                i=max(candidates,key=lambda i:(rows[i].get('fn_rank',2),i))
                rows[i]['may_remove']=True
    return rows,notes


def fit_part(rows,target,pool,limit=3000):
    """Bounded search over actual ADS slots and Max variants; no program deletion."""
    expanded=[]
    for i,row in enumerate(rows):
        expanded.append(row)
        following=rows[i+1] if i+1<len(rows) else None
        if pool and row['kind']=='program' and re.search(r'\bOUT\b|\bNWN S3\b',row['name'],re.I) and (following is None or following['kind']=='program'):
            expanded.append(dict(path='',name='',duration=0,cycle=row['cycle'],block=row['block'],kind='optional',empty_slot=True))
    rows=expanded
    choices=[];base=sum(r['duration'] for r in rows)
    for i,row in enumerate(rows):
        variants=[]
        if row.get('alternative'):
            alt=dict(row,**row['alternative']);alt.pop('segment',None)
            variants.append(alt)
        if row['kind']=='optional' and not row.get('added'):
            previous=next((r for r in reversed(rows[:i]) if r['kind']=='program'),None)
            following=next((r for r in rows[i+1:] if r['kind']=='program'),None)
            family=lambda r:re.match(r'\d{4}\s+(\w+)',r['name']) if r else None
            a,b=family(previous),family(following)
            internal=bool(a and b and a[1]==b[1] and previous['cycle']==following['cycle'])
            if not internal or a[1]=='NWN':variants.append(None)
            variants.extend(dict(p,cycle=row['cycle'],block=row['block']) for p in pool if p['path']!=row['path'] and (not internal or p['duration']<120))
        variants.extend(dict(row,**p,segment=None) for p in row.get('fit_replacements',[]))
        if row.get('may_remove'):variants.append(None)
        if variants:choices.append((i,[row]+variants))
    # Bucket at 0.1s for bounded memory, but score with exact file durations.
    states={0:(0.0,[])};needed=target-base
    for i,variants in choices:
        next_states={}
        for delta,edits in states.values():
            for choice in variants:
                difference=(choice['duration'] if choice else 0)-rows[i]['duration']
                value=delta+difference;bucket=round(value*10)
                changed=choice is not rows[i]
                candidate=(value,edits+[(i,choice)] if changed else edits)
                prior=next_states.get(bucket)
                if prior is None or (len(candidate[1]),abs(needed-value))<(len(prior[1]),abs(needed-prior[0])):next_states[bucket]=candidate
        states=dict(sorted(next_states.items(),key=lambda p:(abs(needed-p[1][0]),len(p[1][1])))[:limit])
    delta,edits=min(states.values(),key=lambda p:(abs(needed-p[0]),len(p[1])))
    replacements=dict(edits)
    return [replacements.get(i,r) for i,r in enumerate(rows) if replacements.get(i,r) is not None and not replacements.get(i,r).get('empty_slot')]


def rebuild(document,start,files,mode,start_clock,mt_clock,end_clock,pool,start_exact=None):
    if not 0<=start<len(document['rows']):raise ValueError('Chọn dòng bắt đầu xếp lại.')
    start_time=seconds(start_clock) if start_exact is None else float(start_exact)
    if not math.isfinite(start_time) or not 0<=start_time<86400:raise ValueError('Giờ bắt đầu không hợp lệ.')
    mt_time=seconds(mt_clock);end_time=seconds(end_clock)
    original=document['rows'];original_med=next((i for i,r in enumerate(original) if r['kind']=='meditation'),-1)
    # A start just before 01:00 may be the beginning OR the end of the broadcast day.
    # The locked meditation entry distinguishes these cases.
    if original_med<start and start_time<3600:start_time+=86400
    if mt_time<3600:mt_time+=86400
    end_anchor=max(start_time,mt_time) if original_med>=start else start_time
    if end_time<=end_anchor:end_time+=86400
    if original_med>=start and mt_time<start_time:raise ValueError('Giờ MT trước dòng bắt đầu; kiểm tra lại giờ hoặc dòng đã chọn.')
    rows,notes=insert_content(original,start,files,mode)
    # At most one FN copy per cycle can be replaced; retain another FN and
    # preserve the segment gap with a real short daily ADS.
    for cycle in {r['cycle'] for r in rows[start:]}:
        fn=[i for i,r in enumerate(rows) if r['cycle']==cycle and fn_teaser(r)]
        candidates=[i for i in fn if i>=start]
        for i in candidates:rows[i].pop('may_remove',None)
        if len(fn)>1 and candidates:
            i=max(candidates,key=lambda i:(rows[i].get('fn_rank',0),i))
            rows[i]['fit_replacements']=[dict(p,cycle=cycle,block=rows[i]['block']) for p in pool if 0<p['duration']<120]
            rows[i].pop('may_remove',None)
    prefix=rows[:start];tail=rows[start:]
    med=next((i for i,r in enumerate(tail) if r['kind']=='meditation'),None)
    if med is not None:
        # Keep the WV marker together with meditation and fit before it.
        boundary=med-1 if med and tail[med-1]['kind']=='marker' and 'WV' in tail[med-1]['name'].upper() else med
        marker_seconds=sum(r['duration'] for r in tail[boundary:med])
        fitted=fit_part(tail[:boundary],mt_time-start_time,pool,limit=30000)
        through_med=fitted+tail[boundary:med+1]
        actual_mt=start_time+sum(r['duration'] for r in fitted)
        remaining=fit_part(tail[med+1:],end_time-start_time-sum(r['duration'] for r in through_med),pool)
        tail=through_med+remaining
    else:
        actual_mt=None;tail=fit_part(tail,end_time-start_time,pool)
    rows=prefix+tail
    assert rows[:start]==original[:start], 'Locked prefix changed'
    actual_end=start_time+sum(r['duration'] for r in tail)
    mt_gap=mt_time-actual_mt if actual_mt is not None else None
    end_gap=end_time-actual_end
    for p in pool:
        count=len({r['cycle'] for r in rows if r['path']==p['path']})
        if 0<count<3:notes.append('ADS dưới 3 cycle: '+p['name']+f' ({count}/3)')
    from difflib import SequenceMatcher
    key=lambda r:(r['path'],r['cycle'],round(r['duration'],6))
    changes=[]
    for op,i,j,a,b in SequenceMatcher(None,list(map(key,original[start:])),list(map(key,tail)),autojunk=False).get_opcodes():
        if op=='equal':continue
        changes.extend('− '+f"Cycle {r['cycle']}: {r['name']}" for r in original[start:][i:j])
        changes.extend('+ '+f"Cycle {r['cycle']}: {r['name']}" for r in tail[a:b])
    report=['Giữ nguyên các dòng trước: '+str(start+1), 'Giờ bắt đầu: '+start_clock,
            'WV: '+('Đã qua — giữ nguyên' if mt_gap is None else clock(actual_mt%86400)+f' / {mt_gap:+.3f}s'),
            'End: '+clock(actual_end%86400)+f' / {end_gap:+.3f}s',
            '(+) cần thêm, (-) cần giảm.',
            'ĐẠT MỐC GIỜ' if abs(end_gap)<=15 and (mt_gap is None or abs(mt_gap)<=15) else 'CHƯA KHỚP GIỜ — xem số giây còn lệch.',
            'Chỉ kiểm tra phần chỉnh sửa và mốc giờ; chạy Check schedule để QC đầy đủ.',
            *notes,'',*changes]
    return dict(rows=rows,report='\n'.join(report),mt_gap=mt_gap,end_gap=end_gap,start=start,
                start_clock=start_clock,start_seconds=start_time%86400,mt_clock=mt_clock,end_clock=end_clock)


def export(document,result,destination):
    destination=Path(destination)
    if destination.resolve()==Path(document['path']).resolve():raise ValueError('Chọn tên mới; không ghi đè M3U đang chạy.')
    if destination.exists():raise ValueError('Tên file đã có; hãy chọn tên mới.')
    if document.get('relative') and destination.parent.resolve()!=Path(document['path']).parent.resolve():
        raise ValueError('M3U dùng đường dẫn tương đối; xuất cùng thư mục với file gốc.')
    if any(destination.with_suffix(s).exists() for s in ('.changes.txt','.resume.json')):
        raise ValueError('Tên file đã có; hãy chọn tên mới.')
    source=Path(document['path']).read_bytes()
    expected=(b'\xef\xbb\xbf' if document['bom'] else b'')+document['text'].encode('utf-8')
    if source!=expected:raise ValueError('M3U nguồn đã thay đổi; import lại trước khi xuất.')
    if result['rows'][:result['start']]!=document['rows'][:result['start']]:
        raise ValueError('Phần giữ nguyên không khớp; dừng xuất.')
    output='#EXTM3U'+document['newline']
    for row in result['rows'][result['start']:]:
        segment=row.get('segment')
        if segment is None:segment=str(row['path'])+document['newline']
        segment=''.join(line for line in segment.splitlines(keepends=True) if line.strip()!='#EXTM3U')
        if output and not output.endswith(('\r','\n')):output+=document['newline']
        output+=segment
    output+=document['footer']
    data=(b'\xef\xbb\xbf' if document['bom'] else b'')+output.encode('utf-8')
    with destination.open('xb') as stream:stream.write(data)
    destination.with_suffix('.changes.txt').write_text(result['report'],encoding='utf-8-sig')
    import hashlib
    destination.with_suffix('.resume.json').write_text(json.dumps(dict(source=document['path'],start_row=result['start']+1,
        tail_only=True,sha256=hashlib.sha256(data).hexdigest(),start_seconds=result.get('start_seconds',seconds(result['start_clock'])),
        start_cycle=result['rows'][result['start']]['cycle'],mt_passed=result['mt_gap'] is None,
        start_clock=result['start_clock'],mt_clock=result['mt_clock'],end_clock=result['end_clock']),indent=2),encoding='utf-8')
    return destination
