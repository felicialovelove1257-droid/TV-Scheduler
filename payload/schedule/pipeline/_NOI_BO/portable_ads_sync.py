"""Download portable ADS from the shared distribution to this installation."""
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from pip_updater import UPDATE_ROOT
from shared_ads_sync import atomic_write


DISTRIBUTION_ROOT = UPDATE_ROOT.parent


def enabled(portable, settings):
    return portable and settings.get('ads_sync_role') != 'publisher'


def extended_windows_path(path):
    """Use Win32 long paths even when long path support is off on this PC."""
    if os.name != 'nt':
        return path
    value = str(path)
    if value.startswith('\\\\?\\'):
        return path
    if value.startswith('\\\\'):
        return Path('\\\\?\\UNC\\' + value[2:])
    return Path('\\\\?\\' + value)


def signature(path):
    value = path.stat()
    return [value.st_size, value.st_mtime_ns]


def media_files(directory):
    pending = [directory]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                elif entry.name.lower().endswith('.mp4') and entry.is_file(follow_symlinks=False):
                    value = entry.stat(follow_symlinks=False)
                    yield Path(entry.path), [value.st_size, value.st_mtime_ns]


def digest(path):
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for part in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(part)
    return result.digest()


def copy_changed(source, destination, expected, existing):
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with source.open('rb') as reader, tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as writer:
            temporary = Path(writer.name)
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
        if signature(source) != expected or temporary.stat().st_size != expected[0]:
            raise OSError('Source changed during copy.')
        if existing and existing[0] == expected[0] and digest(temporary) == digest(destination):
            return False
        os.utime(temporary, ns=(expected[1], expected[1]))
        temporary.replace(destination)
        return True
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def synchronize(source, destination, state_path):
    source = source.resolve(strict=True)
    destination = destination.resolve()
    if source == destination:
        return 0, []
    # Persist the same source identity across upgrades and use extended paths
    # for enumeration, verification and copying.
    source_id = str(source)
    source = extended_windows_path(source)
    destination = extended_windows_path(destination)
    state_path = extended_windows_path(state_path.absolute())
    try:
        saved = json.loads(state_path.read_text('utf-8'))
        old = saved.get('files', {}) if saved.get('source') == source_id else {}
    except (OSError, ValueError, AttributeError):
        old = {}
    if not isinstance(old, dict):
        old = {}
    records = {}
    changed, failures = 0, []
    for origin, expected in media_files(source):
        relative = origin.relative_to(source)
        key = relative.as_posix()
        target = destination / relative
        try:
            if expected[0] <= 0:
                raise OSError('Source file is empty.')
            try:
                existing = signature(target)
            except FileNotFoundError:
                existing = None
            if not existing or (existing != expected and old.get(key) != [expected, existing]):
                if not origin.resolve().is_relative_to(source) or not target.resolve().is_relative_to(destination):
                    raise OSError('Invalid ADS path.')
                changed += copy_changed(origin, target, expected, existing)
                existing = signature(target)
            records[key] = [expected, existing]
        except (OSError, RuntimeError) as error:
            failures.append(f'{key}: {error}')
    if old != records:
        atomic_write(state_path, json.dumps({'source': source_id, 'files': records}, ensure_ascii=False).encode('utf-8'))
    return changed, failures


def update_library():
    from portable_paths import ADS_ROOT, BASE, PORTABLE, SETTINGS

    if not enabled(PORTABLE, SETTINGS):
        return None
    source = DISTRIBUTION_ROOT / 'SMTV_LIVE' / '@ ADS 2'
    return synchronize(source, ADS_ROOT, BASE / 'configs' / 'portable_ads_sync.json')
