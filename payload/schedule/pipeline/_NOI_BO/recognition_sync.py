"""Shared, portable ADS recognition; pending choices survive an offline share."""
import copy
import json
import re
import threading
from pathlib import Path
from datetime import datetime
from shared_ads_sync import atomic_write

GUARD=threading.RLock()

def paths():
    from portable_paths import EXPORT_ROOT
    base=Path(__file__).resolve().parent
    return base/'ADS_RECOGNITION.json',base/'configs'/'ads_recognition_pending.json',EXPORT_ROOT/'@ ADS'/'ADS_RECOGNITION.json'

def read(path, *, missing_ok=True):
    try:
        data=json.loads(path.read_text('utf-8-sig'))
    except FileNotFoundError:
        if not missing_ok:raise
        return {'version':1,'items':[]}
    if data.get('version')!=1 or not isinstance(data.get('items'),list):raise ValueError('Invalid ADS_RECOGNITION.json')
    for r in data['items']:
        if not isinstance(r.get('name'),str) or not isinstance(r.get('path'),str):raise ValueError('Invalid ADS recognition record')
    return data

def encode(record):
    from portable_paths import ADS_ROOT,EXPORT_ROOT,local_path
    result=copy.deepcopy(record)
    def convert(value):
        p=local_path(value)
        for root,tag in ((ADS_ROOT,'@LOCAL_ADS/'),(EXPORT_ROOT,'@EXPORT/')):
            try:return tag+p.relative_to(root).as_posix()
            except ValueError:pass
        return str(p)
    for r in [result]+result.get('parts',[]):
        for field in ('path','source'):
            if r.get(field):r[field]=convert(r[field])
    return result

def decode(record):
    from portable_paths import ADS_ROOT,EXPORT_ROOT,local_path
    result=copy.deepcopy(record)
    for r in [result]+result.get('parts',[]):
        for field in ('path','source'):
            value=r.get(field,'')
            for tag,root in (('@LOCAL_ADS/',ADS_ROOT),('@EXPORT/',EXPORT_ROOT)):
                if value.startswith(tag):
                    tail=Path(value[len(tag):])
                    if tail.is_absolute() or '..' in tail.parts:raise ValueError('Invalid shared ADS path')
                    value=str(root/tail);break
            if value:r[field]=str(local_path(value))
    return result

def merged(*collections):
    from schedule_assets import key
    result={}
    for records in collections:
        for r in records:
            # Move updated names to the end so later confirmed choices win.
            result.pop(key(r['name']),None)
            result[key(r['name'])]=r
    unique={}
    for r in result.values():
        if r.get('parts'):
            identity=('group',tuple(str(p.get('source',p['path'])).replace('\\','/').casefold() for p in r['parts']))
        else:identity=('file',r['path'].replace('\\','/').casefold())
        unique.pop(identity,None);unique[identity]=r
    return list(unique.values())

def queue_choice(name,episode):
    from schedule_assets import key
    base=Path(__file__).resolve().parent
    records=json.loads((base/'approved_ads.json').read_text('utf-8'))['items']
    record=next(r for r in records if key(r['name'])==key(name))
    record=encode(record);record['updated_ep']=str(episode)
    record['updated_at']=datetime.now().isoformat(timespec='seconds')
    local,pending,_=paths()
    with GUARD:
        data=read(pending);data['items']=merged(data['items'],[record])
        atomic_write(pending,json.dumps(data,ensure_ascii=False,indent=2).encode())

def sync(episode):
    from portable_paths import LOCAL_ROOT
    from shared_ads_sync import share_lock
    local,pending,remote=paths()
    if not remote.parent.is_dir():raise FileNotFoundError(str(remote.parent))
    ep = re.sub(r'\D', '', str(episode)) or 'unknown'
    archive = LOCAL_ROOT / 'old INPUT'

    def backup(path, origin):
        archive.mkdir(parents=True, exist_ok=True)
        target = archive / f'ADS_RECOGNITION_{datetime.now():%Y%m%d_%H%M%S_%f}_{origin}_EP{ep}.json'
        target.write_bytes(path.read_bytes())

    def save_local(data):
        if not local.exists() or local.read_bytes() != data:
            if local.exists():
                backup(local, 'local')
            atomic_write(local, data)

    def shared_data(changes):
        shared = read(remote, missing_ok=False)
        data = {'version': 1, 'items': merged(shared['items'], changes)}
        return json.dumps(data, ensure_ascii=False, indent=2).encode()

    with GUARD:
        changes = read(pending)['items']
        # The shared JSON is replaced atomically, so readers skip the write lock.
        if not changes:
            save_local(shared_data([]))
            return False
        try:
            with share_lock(remote):
                encoded = shared_data(changes)
                backup(remote, 'shared')
                atomic_write(remote, encoded)
        except PermissionError:
            # Keep local selections pending, while still downloading what W has.
            save_local(shared_data([]))
            raise
        save_local(encoded)
        atomic_write(pending, b'{"version":1,"items":[]}')
        return True

def records():
    local,pending,_=paths()
    with GUARD:return [decode(r) for r in merged(read(local)['items'],read(pending)['items'])]

def materialize(record,config):
    """Create local temps only for a requested, explicitly recognized ADS."""
    from missing_media import select_ad
    from schedule_assets import media_file
    if record.get('parts'):
        from ad_groups import save_group
        sources=[p.get('source') if p.get('source') and media_file(p['source']) else p['path'] for p in record['parts']]
        if not all(p and media_file(p) for p in sources):return None
        save_group(config,sources,record['name'])
    else:
        source=record.get('source','')
        if not source or not media_file(source):return None
        select_ad(config,source,record['name'])
    from schedule_assets import key
    base=Path(__file__).resolve().parent
    return next(r for r in json.loads((base/'approved_ads.json').read_text('utf-8'))['items'] if key(r['name'])==key(record['name']))
