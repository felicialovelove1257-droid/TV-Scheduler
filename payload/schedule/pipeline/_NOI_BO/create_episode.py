from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import time
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from tempfile import TemporaryDirectory


from portable_paths import EXPORT_ROOT
SPECIAL_ADS_ROOT = EXPORT_ROOT / '@ ADS' / 'zzz SPECIALS'


def normalize_ad_name(text: str) -> str:
    value = Path(str(text or "")).stem.casefold()
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    value = value.replace('_', ' ')
    # Ignore explicit calendar-date notes, not words in the subject's name.
    month=r'(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)'
    value=re.sub(r'[([]\s*'+month+r'\.?\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?\s*[)\]]',' ',value)
    value=re.sub(r'[([]\s*\d{1,2}\s+'+month+r'\.?(?:\s+\d{4})?\s*[)\]]',' ',value)
    value = re.sub(r"\b(?:19|20)\d{6}\b", " ", value)
    value = re.sub(r"\b(?:19|20)\d{2}\b", " ", value)
    value = re.sub(r"\b\d{1,2}[:.]\d{2}\b", " ", value)
    value = re.sub(r"\b\d+\s*(?:sec|seconds?|mins?|minutes?)\b", " ", value)
    value = re.sub(r"\b(?:ad|bday|birthday|holiday|masters?|saint|lord|prophet|bodhisattva|vegetarian|vegan|today)\b", " ", value)
    value = re.sub(r"\b\d+\b", " ", value)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def split_required_ads(name: str) -> list[str]:
    parts = re.split(r"\s*(?:\+{2,}|\+AND\+|\bAND\b)\s*", name, flags=re.I)
    return [part.strip() for part in parts if normalize_ad_name(part)] or [name]


def resolve_do_not_skip(config: dict, catalog=None) -> tuple[list[dict], list[str]]:
    requested = [item["name"] for item in config.get("ads", {}).get("items", [])
                 if item.get("priority_class") == "DO_NOT_SKIP"]
    if not requested:
        return [], []
    from schedule_assets import Assets
    catalog = catalog if catalog is not None else Assets(config)
    if not SPECIAL_ADS_ROOT.exists():
        return [], requested
    sources = sorted((p for p in SPECIAL_ADS_ROOT.rglob("*.mp4") if not any(part.casefold()=="old" for part in p.relative_to(SPECIAL_ADS_ROOT).parts[:-1])), key=lambda path: path.name.casefold())
    normalized = [(path, normalize_ad_name(path.name)) for path in sources]
    matched = []
    missing = []
    used = set()
    for original in requested:
        manual = catalog.resolve(original)
        if manual:
            from ad_groups import identity
            if identity(manual) not in catalog.groups:
                matched.append({'requested': original, 'part': original, 'source': catalog.playback_path(manual), 'score': 1.0})
            continue
        found_for_original = False
        for part in split_required_ads(original):
            key = normalize_ad_name(part)
            key_tokens = set(key.split())
            best_path = None
            best_score = 0.0
            for path, candidate in normalized:
                if path in used or not candidate:
                    continue
                candidate_tokens = set(candidate.split())
                coverage = len(key_tokens & candidate_tokens) / max(1, len(key_tokens))
                precision = len(key_tokens & candidate_tokens) / max(1, len(candidate_tokens))
                ratio = SequenceMatcher(None, key, candidate).ratio()
                score = 0.55 * coverage + 0.20 * precision + 0.25 * ratio
                if score > best_score:
                    best_score, best_path = score, path
            exact_candidates = [path for path, candidate in normalized
                                if key and set(key.split()) == set(candidate.split())]
            best_path = exact_candidates[0] if len(exact_candidates) == 1 else None
            best_score = 1.0 if best_path else 0.0
            if best_path is not None:
                used.add(best_path)
                matched.append({"requested": original, "part": part, "source": best_path, "score": round(best_score, 3)})
                found_for_original = True
            else:
                missing.append(part)
        if not found_for_original and original not in missing:
            missing.append(original)
    return matched, missing


def run(command: list[str]) -> subprocess.CompletedProcess:
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    return subprocess.run(command, check=True, text=True, capture_output=True, creationflags=flags)


def source_duration(path: Path) -> tuple[float, int, float, str]:
    probe = json.loads(run([
        "ffprobe", "-v", "error",
        "-show_entries", "stream=codec_type,nb_frames,avg_frame_rate,r_frame_rate,duration",
        "-show_entries", "format=duration", "-of", "json", str(path),
    ]).stdout)
    streams=probe.get('streams',[])
    stream=next((s for s in streams if s.get('codec_type')=='video'),None)
    if stream is None:
        audio=next((s for s in streams if s.get('codec_type')=='audio'),None)
        if audio is None:raise RuntimeError(f'No audio/video stream: {path}')
        value=audio.get('duration')
        if value in (None,'N/A',''):value=probe.get('format',{}).get('duration')
        seconds=float(value or 0)
        if seconds<=0:raise RuntimeError(f'Invalid media duration: {path}')
        return seconds,0,0.0,'audio-duration'


    def rational(text: str) -> float:
        if "/" in text:
            top, bottom = text.split("/", 1)
            return float(top) / float(bottom) if float(bottom) else 0.0
        return float(text or 0)

    fps = rational(stream.get("avg_frame_rate", "0")) or rational(stream.get("r_frame_rate", "0"))
    frames = int(stream.get("nb_frames") or 0) if str(stream.get("nb_frames") or "0").isdigit() else 0
    if frames and fps:
        return frames / fps, frames, fps, "frames/fps"
    seconds = float(stream.get("duration") or probe.get("format", {}).get("duration") or 0)
    if seconds <= 0:
        raise RuntimeError(f"Không đọc được thời lượng: {path}")
    return seconds, frames, fps, "duration"


def make_placeholder(source: Path, destination: Path) -> dict:
    seconds, frames, fps, method = source_duration(source)
    run(["ffmpeg", "-v", "error", "-sseof", "-2", "-i", str(source), "-map", "0:a:0" if method == "audio-duration" else "0:v:0", "-f", "null", "NUL"])
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = destination.with_suffix(".building.mp4")
    if stage.exists():
        stage.unlink()
    run([
        "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
        "-t", f"{seconds:.9f}", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(stage),
    ])
    os.replace(stage, destination)
    return {"seconds": seconds, "frames": frames, "fps": fps, "method": method, "built": True}


MAX_SECONDS = 192.6925


def derived_no_max_path(item):
    from max_options import is_max
    if not is_max(item):return None
    target=Path(item['target_path'])
    if re.search(r'no[ _]*max',target.stem,re.I): return None
    stem=re.sub(r'\s*\(?\b(?:SMTV\s+)?MAX\b\)?','',target.stem,flags=re.I).strip()
    return target.with_name(stem+' (No Max)'+target.suffix)


def create_missing_no_max(items, refreshed=()):
    declared={str(Path(i['target_path'])).casefold() for i in items}
    results=[]
    for item in items:
        target=derived_no_max_path(item)
        if target is None or str(target).casefold() in declared or (target.exists() and item['target_name'] not in refreshed): continue
        if item.get('draft_duration'):
            seconds=item['draft_duration']
        else:
            seconds,frames,fps,method=source_duration(Path(item['source_path']))
            run(['ffmpeg','-v','error','-sseof','-2','-i',item['source_path'],'-map','0:a:0' if method=='audio-duration' else '0:v:0','-f','null','NUL'])
        duration=seconds-MAX_SECONDS
        if duration<=0:
            raise ValueError(f'Không thể tạo No Max: {item["source_name"]} chỉ dài {seconds:.6f} giây, nhỏ hơn đoạn Max {MAX_SECONDS} giây.')
        target.parent.mkdir(parents=True,exist_ok=True)
        stage=target.with_suffix('.building.mp4')
        run(['ffmpeg','-v','error','-y','-f','lavfi','-i','anullsrc=r=48000:cl=stereo',
             '-t',f'{duration:.9f}','-c:a','aac','-b:a','128k','-movflags','+faststart',str(stage)])
        os.replace(stage,target)
        results.append({**item,'target_path':str(target),'target_name':target.name,'built':True,
                        'method':'derived-no-max-minus-192.6925s','seconds':duration,
                        'source_seconds':seconds,'max_seconds':MAX_SECONDS})
    return results


def source_signature(item: dict) -> dict:
    """Track real source revisions, including replacement at the same path."""
    if item.get('draft_duration') or item.get('local_fallback'):
        return {}
    source = Path(item['source_path'])
    target = Path(item['target_path'])
    if str(source).casefold() == str(target).casefold():
        return {}
    stat = source.stat()
    return {'source_size': str(stat.st_size), 'source_mtime_ns': str(stat.st_mtime_ns)}


def source_changed(item: dict, old: dict) -> bool:
    signature = source_signature(item)
    return bool(signature) and (old.get('source_path') != item['source_path'] or
        any(str(old.get(key, '')) != value for key, value in signature.items()))


def is_daily_scroll_temp(name):
    return bool(re.search(r'\bDN[ _-]+TEMP\b', name, re.I))


def mark_daily_scroll_source(target, source_name):
    marker = target.with_suffix('.mp4.source-temp.json')
    if is_daily_scroll_temp(source_name):
        marker.write_text(json.dumps({'source_name': source_name}, ensure_ascii=False), 'utf-8')
    else:
        marker.unlink(missing_ok=True)


def latest_playlist_sources(episode, config, paths, scan, propose):
    """Resolve existing playlist rows to fresh source files without writing media."""
    from copy import deepcopy
    from portable_paths import LOCAL_ROOT

    if not str(episode).isdigit():
        return {}, {}, False
    ep = int(episode)
    source_dir = EXPORT_ROOT / f'EP {ep}'
    local = LOCAL_ROOT / f'EP {ep}'
    config = config or {}
    program = deepcopy(config.get('program', {}))
    known = {Path(item['source_path']): item['target_name']
             for item in config.get('rename_preview', {}).get('items', []) if not item.get('draft_duration')}
    relevant = {}
    for path in paths:
        if path.parent == local:
            relevant[path] = path.name.casefold()
        elif path in known:
            relevant[path] = known[path].casefold()
        elif path.parent == source_dir:
            relevant[path] = propose(path.name, ep, program)[0].casefold()
    if not relevant:
        return {}, {}, True
    if not source_dir.is_dir():
        raise OSError(f'EP source folder unavailable: {source_dir}')
    candidates = scan(source_dir, local, ep, program, config.get('ads', {}).get('items', []),
                      write_preview=False)['items']
    sources = {}
    for item in candidates:
        source = Path(item['source_path'])
        if item['rule'] != 'review' and not item.get('local_fallback') and source.parent != local and source.is_file():
            sources.setdefault(item['target_name'].casefold(), set()).add(source)
    matched, failures = {}, {}
    for path, name in relevant.items():
        options = sources.get(name, set())
        if len(options) == 1:
            source = next(iter(options))
            if (source != path and not (name == f'{ep} nwn daily scroll.mp4'
                    and path.parent == source_dir and not is_daily_scroll_temp(path.name)
                    and is_daily_scroll_temp(source.name))):
                matched[path] = source
        elif len(options) > 1:
            failures[path] = 'Ambiguous source'
    return matched, failures, True


def refresh_playlist_temps(episode, config, paths, scan):
    """Refresh only EP temps tracked by the creator and referenced by the playlist."""
    from copy import deepcopy
    from draft_input import item_key
    from portable_paths import LOCAL_ROOT

    if not str(episode).isdigit():
        return {}, {}, False
    ep = int(episode)
    local = LOCAL_ROOT / f'EP {ep}'
    manifest = local / 'pipeline_manifest.csv'
    if not manifest.is_file():
        return {}, {}, False
    with manifest.open(encoding='utf-8-sig', newline='') as handle:
        reader = csv.DictReader(handle)
        records = {row['target_name'].casefold(): row for row in reader}
        fields = reader.fieldnames
    targets = {path: records[path.name.casefold()] for path in paths
               if path.parent == local and path.name.casefold() in records}
    if not targets:
        return {}, {}, True
    source_dir = EXPORT_ROOT / f'EP {ep}'
    if not source_dir.is_dir():
        raise OSError(f'EP source folder unavailable: {source_dir}')
    config = config or {}
    candidates = scan(source_dir, local, ep, deepcopy(config.get('program', {})),
                      config.get('ads', {}).get('items', []), write_preview=False)['items']
    exact, slots, derived = {}, {}, {}
    for item in candidates:
        source = Path(item['source_path'])
        if (item.get('local_fallback') or item['rule'] == 'review' or item.get('draft_duration')
                or source.parent == local or source == Path(item['target_path'])):
            continue
        exact.setdefault(item['target_name'].casefold(), []).append(item)
        no_max = derived_no_max_path(item)
        if no_max:
            derived.setdefault(no_max.name.casefold(), []).append(item)
        key = item_key(item)
        if key:
            slots.setdefault(key, []).append(item)

    def version(name):
        return max((int(v) for v in re.findall(r'(?:^|[ _])v(\d+)(?=[ _.(]|$)', Path(name).stem, re.I)), default=0)

    pending, failures = {}, {}
    for path, old in targets.items():
        matches = exact.get(path.name.casefold(), [])
        use_derived = not matches and old['method'].startswith('derived-no-max')
        if use_derived:
            matches = derived.get(path.name.casefold(), [])
        if not matches and old['method'] == 'reported-duration':
            matches = slots.get(item_key(old), [])
        if len(matches) > 1:
            failures[path] = 'Ambiguous source'
            continue
        if not matches:
            continue
        item = matches[0]
        destination = path if use_derived else local / item['target_name']
        previous = records.get(destination.name.casefold(), old)
        try:
            signature = source_signature(item)
            was_draft = previous['method'] == 'reported-duration'
            old_name, new_name = previous['source_name'], item['source_name']
            is_scroll = item['rule'] == 'daily-scroll'
            official_scroll = is_scroll and is_daily_scroll_temp(old_name) and not is_daily_scroll_temp(new_name)
            if is_scroll and not is_daily_scroll_temp(old_name) and is_daily_scroll_temp(new_name) and not was_draft:
                continue
            if destination != path and destination.exists() and destination.name.casefold() not in records:
                failures[path] = 'Target already exists'
                continue
            if not was_draft and not official_scroll and Path(previous['source_path']) != Path(item['source_path']):
                older = version(new_name) < version(old_name)
                same_version = version(new_name) == version(old_name)
                if older or (previous.get('source_mtime_ns') and same_version
                             and int(signature['source_mtime_ns']) <= int(previous['source_mtime_ns'])):
                    continue
            needs_build = was_draft or not destination.exists() or source_changed(item, previous)
            if needs_build or destination != path:
                pending[path] = (item, destination, signature, needs_build, use_derived)
        except (OSError, ValueError) as error:
            failures[path] = str(error)

    if not pending:
        return {}, failures, True
    if any(needs_build for _, _, _, needs_build, _ in pending.values()):
        time.sleep(5)
    refreshed = {}
    with TemporaryDirectory(prefix='.f4-', dir=local) as temporary:
        stage_dir = Path(temporary)
        installed = set()
        for path, (item, destination, signature, needs_build, use_derived) in pending.items():
            try:
                if needs_build and destination not in installed:
                    if source_signature(item) != signature:
                        raise RuntimeError('Source is still changing')
                    if destination.exists() and source_duration(destination)[3] != 'audio-duration':
                        # An operator already installed playable media at this path.
                        continue
                    stage = stage_dir / destination.name
                    if use_derived:
                        max_stage = stage_dir / item['target_name']
                        detail, = create_missing_no_max([dict(item, target_path=str(max_stage))])
                    else:
                        detail = make_placeholder(Path(item['source_path']), stage)
                    if source_signature(item) != signature:
                        raise RuntimeError('Source changed during refresh')
                    os.replace(stage, destination)
                    records[destination.name.casefold()] = {**item, **signature, **detail,
                                                            'target_path': str(destination),
                                                            'target_name': destination.name}
                    installed.add(destination)
                    destination.with_suffix('.mp4.draft.json').unlink(missing_ok=True)
                    if item['rule'] == 'daily-scroll':
                        mark_daily_scroll_source(destination, item['source_name'])
                refreshed[path] = destination
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                failures[path] = str(error)
        if refreshed:
            staged_manifest = stage_dir / manifest.name
            with staged_manifest.open('w', encoding='utf-8-sig', newline='') as handle:
                writer = csv.DictWriter(handle, fieldnames=fields, extrasaction='ignore')
                writer.writeheader()
                writer.writerows(records.values())
            os.replace(staged_manifest, manifest)
    return refreshed, failures, True


def create_episode(config_path: Path) -> dict:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    from fn_rules import current_episode_rows
    current_episode_rows(config['rename_preview']['items'],config['episode'],config['local_dir'])
    from draft_input import expand_bmd_out
    expand_bmd_out(config)
    from max_options import apply_choices
    apply_choices(config)
    config_path.write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding='utf-8')
    episode = int(config["episode"])
    local_dir = Path(config["local_dir"])
    local_dir.mkdir(parents=True, exist_ok=True)
    items = config["rename_preview"]["items"]
    from missing_media import valid_episode_acceptance
    pending=[i['source_name'] for i in items if i.get('episode_name_issue') and
             (i.get('manual_kind')!='episode-name' or not valid_episode_acceptance(i))]
    if pending:
        raise ValueError('Cần xác nhận file sai EP trước khi tạo EP: '+ '; '.join(pending))
    if not config.get('schedule_settings',{}).get('tser_fn',True):
        from draft_input import item_key
        items=[i for i in items if item_key(i)!='TSER FN']
    if config.get('schedule_settings', {}).get('create_temps') is False:
        return {"episode": episode, "files": len(items), "created": 0, "kept": 0,
                "manifest": "", "direct_sources": True}
    stage_dir = local_dir / ".pipeline_build"
    stage_dir.mkdir(exist_ok=True)
    results = []
    old_records={}
    previous_manifest=local_dir/'pipeline_manifest.csv'
    if previous_manifest.exists():
        with previous_manifest.open(encoding='utf-8-sig',newline='') as handle:
            old_records={r['target_name']:r for r in csv.DictReader(handle)}
    replacing=set()
    for item in items:
        old=old_records.get(item['target_name'],{})
        if item.get('content_manual') and item.get('draft_duration') and (old.get('method')!='reported-duration' or float(old.get('seconds') or 0)!=item['draft_duration']):
            replacing.add(item['target_name'])
        if source_changed(item, old):
            replacing.add(item['target_name'])
        item.update(source_signature(item))
        if not item.get('draft_duration') and Path(item['target_path']).with_suffix('.mp4.draft.json').exists():
            replacing.add(item['target_name'])
        if old.get('method')=='reported-duration' and (not item.get('draft_duration') or float(old.get('seconds') or 0)!=item['draft_duration']):
            replacing.add(item['target_name'])
        if old.get('method')=='draft-out-variant' and not item.get('draft_out_variant'):
            replacing.add(item['target_name'])
    special_matches, special_missing = resolve_do_not_skip(config)

    try:
        # Check all network sources together. This preserves upload safety while
        # paying the five-second stability wait only once for the whole episode.
        sources_to_build = []
        declared_targets={str(Path(i['target_path'])).casefold() for i in items}
        for item in items:
            if item.get('draft_duration'):continue
            destination = Path(item.get('target_path') or local_dir / item['target_name'])
            old_placeholder = local_dir / item["source_name"]
            staged_target = stage_dir / item["target_name"]
            if item['target_name'] in replacing or (not destination.exists() and (item.get('draft_out_variant') or not old_placeholder.exists()) and not staged_target.exists()):
                sources_to_build.append(Path(item["source_path"]))
            derived_target=derived_no_max_path(item)
            if derived_target and not derived_target.exists() and str(derived_target).casefold() not in declared_targets:
                sources_to_build.append(Path(item['source_path']))
        sources_to_check = list(dict.fromkeys(sources_to_build + [row["source"] for row in special_matches]))
        first_stats = {path: (path.stat().st_size, path.stat().st_mtime_ns) for path in sources_to_check}
        if sources_to_check:
            time.sleep(5)
        for path in sources_to_check:
            fresh = path.stat()
            if first_stats[path] != (fresh.st_size, fresh.st_mtime_ns):
                raise RuntimeError(f"File nguồn còn đang thay đổi: {path.name}")

        for item in items:
            source = Path(item["source_path"])
            destination = Path(item.get('target_path') or local_dir / item['target_name'])
            old_placeholder = local_dir / item["source_name"]
            staged_target = stage_dir / item["target_name"]
            if destination.exists() and item['target_name'] not in replacing:
                old=old_records.get(item['target_name'],{})
                results.append({**item, "built": False, "method": old.get('method') if old.get('method') in ('reported-duration','draft-out-variant') else 'already-existing-target', 'seconds':old.get('seconds','')})
                continue
            if item.get('draft_duration'):
                run(['ffmpeg','-v','error','-y','-f','lavfi','-i','anullsrc=r=48000:cl=stereo',
                     '-t',str(item['draft_duration']),'-c:a','aac','-b:a','128k','-movflags','+faststart',str(staged_target)])
                detail={'built':True,'method':'reported-duration','seconds':item['draft_duration']}
            elif item['target_name'] in replacing:
                detail=make_placeholder(source,staged_target)
                if item.get('draft_out_variant'):
                    detail['method']='draft-out-variant' 
            elif staged_target.exists():
                detail = {"built": False, "method": "resume-staged-placeholder"}
            elif item.get('draft_out_variant'):
                detail=make_placeholder(source,staged_target)
                detail['method']='draft-out-variant'
            elif old_placeholder.exists():
                detail = make_placeholder(old_placeholder, staged_target)
            else:
                detail = make_placeholder(source, staged_target)
            if item.get('source_mtime_ns'):
                if source_signature(item) != {key: item[key] for key in ('source_size', 'source_mtime_ns')}:
                    raise RuntimeError(f"Source changed while building: {source.name}")
            results.append({**item, **detail})

        target_names = {item["target_name"].casefold() for item in items}
        archive_dir = local_dir / f"_OLD_NAMES_{datetime.now():%Y%m%d_%H%M%S}"
        old_manifest = local_dir / "placeholder_manifest.csv"
        old_names = {name.casefold() for name,row in old_records.items() if row.get('method')=='reported-duration'}
        if old_manifest.exists():
            with old_manifest.open("r", encoding="utf-8-sig", newline="") as handle:
                for row in csv.DictReader(handle):
                    placeholder = row.get("Placeholder", "")
                    if placeholder:
                        old_names.add(Path(placeholder).name.casefold())
        for existing in local_dir.glob("*.mp4"):
            if existing.name.casefold() in old_names and existing.name.casefold() not in target_names:
                archive_dir.mkdir(exist_ok=True)
                shutil.move(str(existing), archive_dir / existing.name)

        created = 0
        kept = sum(row.get("method") == "already-existing-target" for row in results)
        # Materialize the list first so Windows closes the directory scan handle.
        for staged in list(stage_dir.glob("*.mp4")):
            item = next(item for item in items if item['target_name']==staged.name)
            destination = Path(item.get('target_path') or local_dir / staged.name)
            destination.parent.mkdir(parents=True,exist_ok=True)
            if destination.exists() and staged.name not in replacing:
                kept += 1
                continue
            os.replace(staged, destination)
            marker=destination.with_suffix('.mp4.draft.json')
            if staged.name in replacing and marker.exists():marker.unlink()
            created += 1

        # Preserve source-temp provenance even after the local Daily Scroll is renamed.
        for item in items:
            if item.get('rule')!='daily-scroll':continue
            target=Path(item['target_path'])
            if not item.get('local_fallback') or is_daily_scroll_temp(item['source_name']):
                mark_daily_scroll_source(target, item['source_name'])
        special_results = []
        special_created = 0
        special_kept = 0
        previous_special={}
        special_manifest=local_dir/'do_not_skip_ads_manifest.csv'
        if special_manifest.exists():
            with special_manifest.open(encoding='utf-8-sig',newline='') as handle:
                previous_special={r.get('target'):r for r in csv.DictReader(handle)}
        for match in special_matches:
            source=match['source'];destination=local_dir/source.name
            signature=first_stats[source]
            previous=previous_special.get(str(destination),{})
            unchanged=(previous.get('method')=='source-temp' and previous.get('source')==str(source)
                       and previous.get('source_size')==str(signature[0])
                       and previous.get('source_mtime_ns')==str(signature[1]))
            seconds=previous.get('seconds','')
            if source.resolve()==destination.resolve():
                status='already-existing';method=previous.get('method','local-existing');special_kept+=1
            elif destination.exists() and unchanged:
                status='already-existing';method='source-temp';special_kept+=1
            else:
                stage=stage_dir/('special_'+source.name)
                detail=make_placeholder(source,stage)
                current=source.stat()
                if signature!=(current.st_size,current.st_mtime_ns):
                    raise RuntimeError(f'Source changed while building special ADS: {source.name}')
                os.replace(stage,destination)
                status='created-temp';method='source-temp';seconds=detail['seconds'];special_created+=1
            special_results.append({'requested':match['requested'],'part':match['part'],
                'source':str(source),'target':str(destination),'score':match['score'],'status':status,
                'method':method,'seconds':seconds,'source_size':signature[0],'source_mtime_ns':signature[1]})

        derived=create_missing_no_max(items, replacing)
        results.extend(derived)
        created+=len(derived)
        manifest = local_dir / "pipeline_manifest.csv"
        fields = ["rule", "source_name", "target_name", "source_path", "target_path", "built", "method", "seconds", "source_seconds", "max_seconds", "source_size", "source_mtime_ns"]
        with manifest.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(results)
        ads_manifest = local_dir / "do_not_skip_ads_manifest.csv"
        with ads_manifest.open("w", newline="", encoding="utf-8-sig") as handle:
            fields = ["requested", "part", "source", "target", "score", "status", "method", "seconds", "source_size", "source_mtime_ns"]
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(special_results)
            for name in special_missing:
                writer.writerow({"requested": name, "part": name, "status": "NOT FOUND"})
        return {
            "episode": episode,
            "files": len(items)+len(derived),
            "derived_no_max": [r['target_name'] for r in derived],
            "created": created,
            "kept": kept,
            "archive": str(archive_dir) if archive_dir.exists() else "",
            "manifest": str(manifest),
            "do_not_skip_ads_copied": special_created,
            "do_not_skip_ads_kept": special_kept,
            "do_not_skip_ads_missing": special_missing,
            "do_not_skip_ads_manifest": str(ads_manifest),
        }
    finally:
        if stage_dir.exists():
            shutil.rmtree(stage_dir)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    print(json.dumps(create_episode(args.config), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
