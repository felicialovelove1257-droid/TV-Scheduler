"""Resolve approved ADS paths and measure real files, never fuzzy-select for airing."""
import json
import csv
import re
import subprocess
import zipfile
from pathlib import Path
from import_sources import read_shared_strings, read_sheet, sheet_targets

from portable_paths import ADS_ROOT, local_path
BASE = Path(__file__).resolve().parent

def key(text):
    text = re.sub(r'\.mp4$', '', text, flags=re.I)
    text = re.sub(r'[\[(]\s*\d+:\d+(?::\d+)?\s*[\])]', '', text)
    return re.sub(r'[^\w]+', ' ', text.casefold()).strip()

def filename_key(text):
    """Formatting-only equivalence; keep content, numbers and edition labels."""
    text=key(text).replace('_',' ')
    text=re.sub(r'^(?:(?:new|ad|ads)\s+)+','',text)
    text=re.sub(r'\s+v\d+$','',text)
    return ' '.join(text.split())

def create_temps(config):
    return config.get('schedule_settings', {}).get('create_temps', True)


def media_file(path):
    try:
        return Path(path).is_file()
    except OSError:
        return False


def episode_media(config):
    """Keep the EP's standard names for scheduling and resolve them to playable files."""
    local = Path(config['local_dir'])
    files = {path: path for path in local.glob('*.mp4')}
    if create_temps(config):
        return files
    managed = set()
    manifest = local / 'pipeline_manifest.csv'
    if manifest.is_file():
        with manifest.open(encoding='utf-8-sig', newline='') as handle:
            for old in csv.DictReader(handle):
                target = local / old['target_name']
                source = old.get('source_path')
                if old['method'] == 'reported-duration' or (source and Path(source) != target):
                    files.pop(target, None)
                    managed.add(target)
    for item in config.get('rename_preview', {}).get('items', []):
        target = Path(item['target_path'])
        source = Path(item['source_path'])
        if item.get('draft_duration') or item.get('draft_out_variant'):
            files.pop(target, None)
        elif item['rule'] != 'review' and source not in managed and media_file(source):
            files.pop(source, None)
            files[target] = source
    return files


class Assets:
    def __init__(self, config):
        self.config=config
        self.create_temps = create_temps(config)
        self.episode_media = episode_media(config)
        self.local = Path(config['local_dir'])
        self.files = [p for p in ADS_ROOT.rglob('*.mp4') if 'old' not in [s.lower() for s in p.parts]]
        self.files += list(self.episode_media)
        self.mapping = {}
        self.ad_profile = {}
        profile_path = BASE / 'configs' / f"EP_{config['episode']}_ads_rules.json"
        if profile_path.exists():
            self.ad_profile = json.loads(profile_path.read_text('utf-8'))
            if self.ad_profile.get('episode') != config['episode']:
                raise ValueError('ADS profile khác EP đang làm')
        self.cache_path = BASE / 'duration_cache.json'
        try:
            self.cache = json.loads(self.cache_path.read_text('utf-8'))
        except (OSError, ValueError):
            self.cache = {}
        catalog = BASE / 'ADS_CATALOG.xlsx'
        if catalog.exists():
            with zipfile.ZipFile(catalog) as z:
                rows = read_sheet(z, sheet_targets(z)['ADS Mapping'], read_shared_strings(z))
            for row in rows[4:]:
                row = list(row) + [''] * 8
                if str(row[7]).upper() not in ('YES', 'OK', 'X', 'Y'):
                    continue
                name, actual, folder, path = (str(x).strip() for x in row[:4])
                p = local_path(path) if path else ADS_ROOT / folder / actual
                # An edited filename takes precedence over a stale full path.
                if actual and p.name != actual:
                    p = p.parent / actual
                self.mapping.setdefault(key(name), set()).add(p)
        # Explicitly confirmed names supplement the editable catalog across episodes.
        approved_path = BASE / 'approved_ads.json'
        approved_records=[]
        if approved_path.exists():
            approved_records=json.loads(approved_path.read_text('utf-8')).get('items', [])
            for item in approved_records:
                if item.get('user_selected'):
                    self.mapping[key(item['name'])]={local_path(item['path'])}
                else:
                    self.mapping.setdefault(key(item['name']), {local_path(item['path'])})
        # The shared file contains the confirmed mappings from all PIP users.
        from recognition_sync import records
        shared_records=records()
        local_records={key(r['name']):r for r in approved_records}
        self.shared_records={key(r['name']):r for r in shared_records}
        for record in shared_records:
            previous=local_records.get(key(record['name']))
            if (not record.get('parts') and previous and record.get('source')
                    and record.get('source')==previous.get('source')
                    and record.get('source_size')==previous.get('source_size')
                    and record.get('source_mtime_ns')==previous.get('source_mtime_ns')
                    and Path(previous['path']).is_file()):
                record=previous
            if record.get('parts') and previous and previous.get('parts'):
                from ad_groups import valid
                if ([p.get('source',p['path']) for p in record['parts']]==
                    [p.get('source',p['path']) for p in previous['parts']] and
                    [p.get('seconds') for p in record['parts']]==[p.get('seconds') for p in previous['parts']] and valid(previous)):
                    record=previous
            local_records[key(record['name'])]=record
            self.mapping[key(record['name'])]={local_path(record['path'])}
        approved_records=list(local_records.values())
        if not self.create_temps:
            from ad_groups import signature
            direct_records = []
            for record in approved_records:
                source = record.get('source')
                if record.get('parts'):
                    parts = []
                    for part in record['parts']:
                        path = Path(part.get('source') or part['path'])
                        if not media_file(path):
                            path = Path(part['path'])
                        if not media_file(path):
                            break
                        from create_episode import source_duration
                        try:
                            stat = signature(path)
                            seconds = part['seconds'] if str(path) == part['path'] and stat == part['signature'] else source_duration(path)[0]
                        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                            break
                        parts.append(dict(part, path=str(path), signature=stat, seconds=seconds))
                    if len(parts) == len(record['parts']):
                        record = dict(record, parts=parts)
                elif source and media_file(source):
                    record = dict(record, path=source)
                    self.mapping[key(record['name'])] = {Path(source)}
                direct_records.append(record)
            approved_records = direct_records
        self.materialized=set()
        # User-approved catalog edits take precedence over learned episode aliases.
        for item in self.ad_profile.get('items', []):
            self.mapping.setdefault(key(item['name']), {local_path(item['path'])})
        for name,path in self.ad_profile.get('aliases',{}).items():
            self.mapping.setdefault(key(name),{local_path(path)})

        from ad_groups import attach
        attach(self,approved_records)
        from missing_media import skipped_ads,one_time_skipped_ads
        names=skipped_ads(config['episode'])+one_time_skipped_ads(config['episode'])
        self.skipped_names={filename_key(n) for n in names}
        for name in names:
            path=self._resolve_unfiltered(name)
            if path:self.skipped_names.add(filename_key(path.name))
        self.files=[p for p in self.files if not self.is_skipped(p.name)]

    def is_skipped(self,name):
        return filename_key(name) in self.skipped_names

    def resolve(self, name):
        if self.is_skipped(name):return None
        path=self._resolve_unfiltered(name)
        return None if path and self.is_skipped(path.name) else path

    def _resolve_unfiltered(self, name):
        aliases = {'m qy warning': 'M QY Warn', 'hygiene': 'Gen Hyg Notes',
                   'abortion 07': 'AD_Abortion 07 Crime'}
        k = key(name)
        paths = self.mapping.get(k)
        if k in self.shared_records and k not in self.materialized and paths and not all(self.available(p) for p in paths):
            self.materialized.add(k)
            from recognition_sync import materialize
            record=materialize(self.shared_records[k],self.config)
            if record:
                from ad_groups import attach
                existing=[r for r in self.groups.values() if key(r['name'])!=k]
                attach(self,existing+[record])
                paths={Path(record['path'])};self.mapping[k]=paths
        if paths is not None:
            return next(iter(paths)) if len(paths) == 1 and self.available(next(iter(paths))) else None
        k = key(aliases.get(k, name))
        hits = [p for p in self.files if key(p.name) == k]
        local_hits = [p for p in hits if p.parent == self.local]
        hits = local_hits or hits
        if hits:return hits[0] if len(hits) == 1 else None
        normalized=filename_key(aliases.get(k,name))
        # A confirmed alias also survives harmless prefix/spacing changes.
        mapped=[paths for alias,paths in self.mapping.items() if filename_key(alias)==normalized]
        if mapped:
            paths=set().union(*mapped)
            return next(iter(paths)) if len(paths)==1 and self.available(next(iter(paths))) else None
        hits=[p for p in self.files if filename_key(p.name)==normalized
              and not re.search(r'need[ _]*fix|do[ _]*not[ _]*air|not[ _]*air',str(p),re.I)]
        # Multiple versions or folders remain a user choice, never a guess.
        return hits[0] if len(hits)==1 else None

    def available(self,path):
        from ad_groups import identity,valid
        group=self.groups.get(identity(path))
        if not group and identity(path) in self.group_members:return False
        if group:
            return valid(group) and (group.get('virtual') or not self.create_temps or Path(path).is_file())
        return media_file(self.playback_path(path))

    def playback_path(self, path):
        path = Path(path)
        return self.episode_media.get(path, path)

    def duration(self, path):
        from ad_groups import identity,valid
        group=self.groups.get(identity(path))
        if group:
            if not valid(group):raise ValueError('ADS group missing/changed file: '+group['name'])
            return sum(p['seconds'] for p in group['parts'])
        path = self.playback_path(path)
        stat = path.stat()
        signature = [stat.st_size, stat.st_mtime_ns]
        old = self.cache.get(str(path), {})
        method = 'format' if self.create_temps else 'media'
        if old.get('signature') == signature and old.get('method', 'format') == method:
            return old['duration']
        if self.create_temps:
            flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0
            result = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                                     '-of', 'default=nw=1:nk=1', str(path)],
                                    capture_output=True, text=True, check=True, creationflags=flags)
            seconds = float(result.stdout.strip())
        else:
            from create_episode import source_duration
            seconds = source_duration(path)[0]
        if seconds <= 0:
            raise ValueError(f'Thời lượng không hợp lệ: {path}')
        self.cache[str(path)] = {'signature': signature, 'duration': seconds, 'method': method}
        return seconds

    def save(self):
        self.cache_path.write_text(json.dumps(self.cache), 'utf-8')
