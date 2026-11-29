"""Manual editing of a copy of the generated playlist."""
import json
import math
import os
import re
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock


_temp_refresh_lock = Lock()


def timeline(rows, offset):
    elapsed = offset
    wv = meditation = None
    times = []
    for row in rows:
        start = elapsed
        elapsed += row['duration']
        times.append((start, elapsed))
        if wv is None and row['kind'] == 'marker' and re.search(r'\bWV\b.*\(1\)', row['name'], re.I):
            wv = start
        if meditation is None and row['kind'] == 'meditation':
            meditation = start
    return times, wv if wv is not None else meditation, elapsed


def move_rows(rows, indices, target):
    """Move selected rows together before an insertion point in the old list."""
    selected = set(indices)
    moving = [row for index, row in enumerate(rows) if index in selected]
    remaining = [row for index, row in enumerate(rows) if index not in selected]
    position = target - sum(index < target for index in selected)
    return remaining[:position] + moving + remaining[position:], position


def playback_path(source_dir, path):
    return Path(os.path.abspath(source_dir / path))


def rename_matching_rows(rows, source, index, name):
    """Rename the display label for each occurrence of the same playback files."""
    source_dir = Path(source).parent
    def identity(row):
        return tuple(playback_path(source_dir, item) for item in row['playlist_paths'])

    target = identity(rows[index])
    if not target:
        return rows
    return [
        dict(row, display_name=name) if identity(row) == target and row.get('display_name', row['name']) != name else row
        for row in rows
    ]


def sibling_media_path(current, name):
    if (not name or re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.endswith('.')
            or Path(name).is_reserved()):
        return None
    return current.with_name(name if Path(name).suffix else name + current.suffix)


def relink_matching_rows(rows, source, old, new, probe):
    source_dir = Path(source).parent
    durations = {}
    updated = []
    for row in rows:
        paths = [playback_path(source_dir, path) for path in row['playlist_paths']]
        if old not in paths:
            updated.append(row)
            continue
        replacements = [new if path == old else path for path in paths]
        for path in replacements:
            if path not in durations:
                try:
                    durations[path] = probe(path)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                    durations[path] = None
        explicit = [path for path in row.get('manual_playlist_paths', []) if playback_path(source_dir, path) != old]
        row = dict(row, playlist_paths=[str(path) for path in replacements],
                   manual_playlist_paths=list(dict.fromkeys([*explicit, str(new)])))
        measured = [durations[path] for path in replacements]
        if any(seconds is None for seconds in measured):
            row['missing_media'] = True
        else:
            row['duration'] = sum(measured)
            row.pop('missing_media', None)
        if len(paths) == 1:
            row.update(path=str(new), display_name=new.name)
            row.pop('prepared_source', None)
            row.pop('duration_source', None)
            if row['kind'] != 'marker':
                row['name'] = new.name
        updated.append(row)
    return updated


def automatic_source_paths(rows, source):
    base = Path(source).parent
    explicit = {playback_path(base, path) for row in rows for path in row.get('manual_playlist_paths', [])}
    return {playback_path(base, path) for row in rows for path in row['playlist_paths']} - explicit


def update_temp_paths(rows, source, replacements):
    source_dir = Path(source).parent
    renamed = {old: new for old, new in replacements.items() if old != new}
    if not renamed:
        return rows
    updated = list(rows)
    for index, row in enumerate(rows):
        new_paths = []
        for path in row['playlist_paths']:
            current = renamed.get(playback_path(source_dir, path))
            new_paths.append(str(current) if current else path)
        if list(row['playlist_paths']) == new_paths:
            continue
        row = dict(row, playlist_paths=new_paths)
        if row.get('path'):
            current = renamed.get(playback_path(source_dir, row['path']))
            if current:
                row['path'] = str(current)
                row['name'] = current.name
        updated[index] = row
    return updated


def duration_paths(row, source_dir):
    return [playback_path(source_dir, path) for path in row['playlist_paths']]


def measure_playlist_files(rows, source, probe):
    source_dir = Path(source).parent
    paths = dict.fromkeys(path for row in rows for path in duration_paths(row, source_dir))
    durations, failures = {}, {}
    for path in paths:
        try:
            durations[path] = probe(path)
        except Exception as error:
            failures[path] = str(error)
    return durations, failures


def apply_measured_durations(rows, source, durations):
    source_dir = Path(source).parent
    updated = list(rows)
    for index, row in enumerate(rows):
        paths = duration_paths(row, source_dir)
        if paths and all(path in durations for path in paths):
            duration = sum(durations[path] for path in paths)
            if row.get('missing_media') or abs(duration - row['duration']) >= .001:
                updated[index] = dict(row, duration=duration)
                updated[index].pop('missing_media', None)
    return updated


def localize_episode_rows(rows, original, config):
    """Convert older generated adjustments that saved raw or prepared share paths."""
    if not config:
        return rows
    local = Path(config['local_dir'])
    base = Path(original).parent
    prepared = Path(config['source_dir']) / 'temp' if config.get('source_dir') else None
    aliases = {}
    for item in config.get('rename_preview', {}).get('items', []):
        if not item.get('source_path') or item.get('draft_duration') or item['rule'] == 'review':
            continue
        source = playback_path(base, item['source_path'])
        target = local / Path(item['target_name']).name
        aliases.setdefault(source, set()).add((source,target))
        if prepared:
            aliases.setdefault(prepared/target.name,set()).add((source,target))
    updated = []
    for row in rows:
        if not row.get('manual_playlist_paths') and len(row['playlist_paths']) == 1:
            path = playback_path(base, row['playlist_paths'][0])
            matches = aliases.get(path, ())
            if len(matches) == 1:
                _, target = next(iter(matches))
                if path != target:
                    row = dict(row, name=target.name, path=str(target), playlist_paths=[str(target)])
                    row.pop('prepared_source', None)
        if 'duration_source' in row:
            row = dict(row)
            row.pop('duration_source')
        updated.append(row)
    return updated


def playlist_bytes(rows, original):
    if not rows:
        raise ValueError('Chưa có mục nào để xuất.')
    source_dir = Path(original).parent
    lines = ['#EXTM3U']
    for row in rows:
        label = ' '.join(row.get('display_name', '').splitlines()).strip()
        explicit = {playback_path(source_dir, path) for path in row.get('manual_playlist_paths', [])}
        for path in map(Path, row['playlist_paths']):
            manual = playback_path(source_dir, path) in explicit
            pending = manual and row.get('missing_media') and len(row['playlist_paths']) == 1
            if pending and row['duration'] > 0:
                lines.append(f"#EXTINF:{row['duration']:.6f},{label or path.name}")
            elif label and label != path.name:
                lines.append(f'#EXTINF:-1,{label}')
            if manual:
                lines.append('#PIP-PATH:manual')
            lines.append(str(path if path.is_absolute() else (source_dir / path).resolve()))
    return ('\n'.join(lines) + '\n').encode('utf-8-sig')


def export_rows(destination, rows, original):
    destination = Path(destination)
    if destination.resolve() == Path(original).resolve():
        raise ValueError('Chọn tên M3U mới để giữ bản gốc.')
    data = playlist_bytes(rows, original)
    with destination.open('xb') as handle:
        handle.write(data)


def adjustment_path(directory, episode, imported=False):
    mode = 'imported' if imported else 'generated'
    return Path(directory) / f'EP_{int(episode)}_adjust_{mode}.json'


def save_adjustment(directory, episode, imported, schedule, rows, offset):
    original = Path(schedule['m3u_path'])
    stem = re.sub(r' adjust(?:ed)?(?: \d+)?$', '', original.stem, flags=re.I)
    opened_adjustment = imported and re.search(r' adjust(?: \d+)?$', original.stem, re.I)
    destination = original if opened_adjustment else original.with_name(f'{stem} adjust.m3u')
    if not opened_adjustment and destination.resolve() == original.resolve():
        raise ValueError('Chọn tên M3U mới để giữ bản gốc.')
    state = adjustment_path(directory, episode, imported)
    metadata = {key:value for key,value in schedule.items() if key in
                ('m3u_path', 'timing', 'day_end', 'ads_usage', 'reported_items', 'missing')}
    payload = dict(version=1, exported=str(destination), offset=offset, schedule=metadata, rows=rows)
    outputs = ((destination, playlist_bytes(rows, original)),
               (state, json.dumps(payload, ensure_ascii=False).encode('utf-8')))
    staged = []
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        for target, data in outputs:
            with NamedTemporaryFile(dir=target.parent, delete=False) as handle:
                staged.append((Path(handle.name), target))
                handle.write(data)
        for temporary, target in staged:
            temporary.replace(target)
    except OSError as error:
        raise OSError(f'M3U: {destination}\n{state}: {error}') from error
    finally:
        for temporary, _ in staged:
            temporary.unlink(missing_ok=True)
    return destination


def enable_windows_file_drop(widget, insert_files):
    """Receive Explorer drops and deliver them through Tk's event loop."""
    import sys
    if sys.platform != 'win32':
        return
    import ctypes as c
    from ctypes import wintypes as w
    from collections import deque

    shell = c.WinDLL('shell32')
    controls = c.WinDLL('comctl32')
    subclass = c.WINFUNCTYPE(c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM, c.c_size_t, c.c_size_t)
    controls.SetWindowSubclass.argtypes = (w.HWND, subclass, c.c_size_t, c.c_size_t)
    controls.SetWindowSubclass.restype = w.BOOL
    controls.RemoveWindowSubclass.argtypes = (w.HWND, subclass, c.c_size_t)
    controls.RemoveWindowSubclass.restype = w.BOOL
    controls.DefSubclassProc.argtypes = (w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    controls.DefSubclassProc.restype = c.c_ssize_t
    shell.DragAcceptFiles.argtypes = (w.HWND, w.BOOL)
    shell.DragAcceptFiles.restype = None
    shell.DragQueryFileW.argtypes = (w.HANDLE, w.UINT, w.LPWSTR, w.UINT)
    shell.DragQueryFileW.restype = w.UINT
    shell.DragQueryPoint.argtypes = (w.HANDLE, c.POINTER(w.POINT))
    shell.DragQueryPoint.restype = w.BOOL
    shell.DragFinish.argtypes = (w.HANDLE,)
    shell.DragFinish.restype = None
    pending = deque()
    timer = None
    hwnd = widget.winfo_id()
    wm_dropfiles, wm_ncdestroy = 0x0233, 0x0082

    @subclass
    def receive(window, message, wparam, lparam, subclass_id, _data):
        if message == wm_dropfiles:
            try:
                point = w.POINT()
                if shell.DragQueryPoint(wparam, c.byref(point)):
                    files = []
                    count = shell.DragQueryFileW(wparam, 0xffffffff, None, 0)
                    for index in range(count):
                        size = shell.DragQueryFileW(wparam, index, None, 0) + 1
                        name = c.create_unicode_buffer(size)
                        if shell.DragQueryFileW(wparam, index, name, size):
                            files.append(name.value)
                    if files:
                        pending.append((files, point.y))
            finally:
                shell.DragFinish(wparam)
            return 0
        if message == wm_ncdestroy:
            controls.RemoveWindowSubclass(window, receive, subclass_id)
        return controls.DefSubclassProc(window, message, wparam, lparam)

    def poll():
        nonlocal timer
        timer = None
        if pending:
            insert_files(*pending.popleft())
        if widget.winfo_exists():
            timer = widget.after(100, poll)

    def close(_event):
        # Keep the callback alive until the native hook has been removed.
        shell.DragAcceptFiles(hwnd, False)
        controls.RemoveWindowSubclass(hwnd, receive, 1)
        if timer is not None:
            widget.after_cancel(timer)
        pending.clear()

    if controls.SetWindowSubclass(hwnd, receive, 1, 0):
        shell.DragAcceptFiles(hwnd, True)
        widget.bind('<Destroy>', close, add='+')
        timer = widget.after(100, poll)


def attach(parent, configure_tree, *, state_dir=None, imported=False, current_ep=None, current_offset=None,
           initialdir=None, clipboard=None, scan_sources=None):
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk
    from schedule_timing import clock
    from schedule_table_colors import add_legend, build_context, cycle_row_style, configure_cycle_view, attach_selection_total
    from live_schedule import measure
    from ui_language import get_language

    english = get_language() == 'en'
    def t(vi, en):
        return en if english else vi

    title = t('Điều chỉnh', 'Adjust schedule')
    if clipboard is None:
        clipboard = []
    rows, undo = [], []
    schedule = config = None
    base_schedule = base_config = None
    episode = None
    saved_rows = []
    loading = False
    generation = 0
    offset = 0
    prepared = False
    drag = None
    toolbar = ttk.Frame(parent, padding=(0, 8))
    toolbar.pack(fill='x')
    status = ttk.Label(parent)
    metrics = ttk.Frame(toolbar)
    metrics.pack(side='right', padx=12)
    wv = ttk.Label(metrics, font=('Segoe UI', 10, 'bold'))
    wv.pack(anchor='w')
    end = ttk.Label(metrics, font=('Segoe UI', 10, 'bold'))
    end.pack(anchor='w')
    legend = add_legend(parent)
    table_frame = ttk.Frame(parent)
    table_frame.pack(fill='both', expand=True)
    columns = ('cycle', 'block', 'name', 'length', 'start', 'end')
    table = ttk.Treeview(table_frame, columns=columns, show='headings', selectmode='extended')
    configure_tree(table)
    for key, label, size in zip(columns, ('Cycle', 'Block', t('Nội dung', 'Item'), 'Length', 'Start', 'End'),
                                (60, 60, 550, 112, 112, 112)):
        table.heading(key, text=label)
        table.column(key, width=size, stretch=key=='name')
    scroll = ttk.Scrollbar(table_frame, orient='vertical', command=table.yview)
    refresh_cycle_indicator = configure_cycle_view(table, scroll, legend)
    scroll.pack(side='right', fill='y')
    table.pack(side='left', fill='both', expand=True)
    refresh_selection_total = attach_selection_total(table_frame, table, scroll, lambda iid:rows[int(iid)]['duration'])

    def selected():
        return sorted(int(iid) for iid in table.selection())

    def metric(label, actual, target):
        if actual is None:
            return label + '  —', ''
        delta = actual - target
        actual_clock = clock((actual + 3600) % 86400)
        target_clock = clock((target + 3600) % 86400)
        rounded = round(delta, 3)
        distance = abs(rounded)
        action = 'ADD ' if rounded < 0 else 'MIN ' if rounded > 0 else ''
        text = f'{action}{clock(distance)}   |   {label}  {actual_clock} / {target_clock}'
        if distance <= 15:
            color = '#176B46'
        elif distance <= 30:
            color = '#8A4B14'
        else:
            color = '#C62828'
        return text, color

    def render(selection=(), keep_view=True):
        view = table.yview()[0] if keep_view else 0
        table.delete(*table.get_children())
        times, wv_time, end_time = timeline(rows, offset)
        style_context = build_context(schedule or {})
        display_cycle = None
        for index, (row, (start, finish)) in enumerate(zip(rows, times)):
            marker = re.search(r'\bCYCLE\s*(\d+)\b', row['name'], re.I) if row['kind']=='marker' else None
            if marker:
                display_cycle = marker[1]
            cycle = display_cycle or row.get('cycle','')
            tag, name = cycle_row_style(row, style_context, cycle)
            name = row.get('display_name', name)
            table.insert('', 'end', iid=str(index), tags=(tag,) if tag else (),
                         values=(cycle, row.get('block',''), name,
                                 clock(row['duration']), clock(start), clock(finish)))
        if selection:
            table.selection_set(*(str(index) for index in selection))
            table.focus(str(selection[0]))
        table.yview_moveto(view)
        refresh_cycle_indicator()
        refresh_selection_total()
        mt_target = (schedule or {}).get('timing', {}).get('target_seconds', 71970-offset) + offset
        end_target = (schedule or {}).get('day_end', {}).get('target_seconds', 86400-offset) + offset
        for widget, label, actual, target in ((wv, 'WV', wv_time, mt_target),
                                              (end, 'END', end_time if rows else None, end_target)):
            text, color = metric(label, actual, target)
            widget.configure(text=text, foreground=color)
        for button in buttons:
            button.configure(state='normal' if prepared and not loading else 'disabled')
        undo_button.configure(state='normal' if undo and not loading else 'disabled')
        export_button.configure(state='normal' if rows and not loading else 'disabled')
        save_button.configure(state='normal' if rows and state_dir is not None and episode and not loading else 'disabled')
        refresh_duration_button.configure(state='normal' if rows and prepared and not loading else 'disabled')
        if not imported:
            original_button.configure(state='normal' if base_schedule is not None else 'disabled')

    def fail(error):
        messagebox.showerror(title, str(error), parent=parent)

    def prepare():
        nonlocal prepared
        if prepared or schedule is None:
            return
        try:
            items = [dict(row) for cycle in schedule['cycles'] for row in cycle['rows']]
            legacy_groups = any('playlist_paths' not in row and '_groups' in {part.lower() for part in Path(row['path']).parts}
                                for row in items)
            if legacy_groups:
                from schedule_assets import Assets
                from ad_groups import playlist_paths
                assets = Assets(config)
            for row in items:
                if 'playlist_paths' not in row:
                    row['playlist_paths'] = playlist_paths(row['path'], assets) if legacy_groups else [row['path']]
                    if '_groups' in {p.lower() for p in Path(row['path']).parts} and len(row['playlist_paths']) < 2:
                        raise ValueError(t('Không đọc được ADS nhóm: ', 'Could not recover grouped ADS: ') + row['name'])
        except Exception as error:
            fail(error)
            return
        rows[:] = items if imported else localize_episode_rows(items, schedule['m3u_path'], config)
        prepared = True
        render(keep_view=False)

    def reset(new_schedule=None, new_config=None, new_episode=None, *, restore_saved=True):
        nonlocal schedule, config, offset, prepared, episode, base_schedule, base_config, generation
        generation += 1
        base_schedule, base_config = new_schedule, new_config
        schedule, config = new_schedule, new_config
        episode = new_episode or (schedule or {}).get('episode') or (config or {}).get('episode')
        settings = (config or {}).get('schedule_settings', {})
        offset = (schedule or {}).get('start_offset_seconds', settings.get('offset_seconds', 0))
        prepared = False
        rows.clear()
        saved_rows.clear()
        undo.clear()
        status.configure(text='')
        if restore_saved and state_dir is not None and str(episode).isdigit():
            state = adjustment_path(state_dir, episode, imported)
            if state.is_file():
                try:
                    saved = json.loads(state.read_text(encoding='utf-8'))
                    if saved['version'] != 1 or not isinstance(saved['rows'], list):
                        raise ValueError(t('Dữ liệu đã lưu không hợp lệ.', 'Invalid saved adjustment.'))
                    restored_offset = float(saved['offset'])
                    if not math.isfinite(restored_offset):
                        raise ValueError(t('Start offset không hợp lệ.', 'Invalid start offset.'))
                    schedule, offset = saved['schedule'], restored_offset
                    rows[:] = (saved['rows'] if imported else
                               localize_episode_rows(saved['rows'], schedule['m3u_path'], config))
                    saved_rows[:] = rows
                    prepared = True
                    status.configure(text=t('Bản đã lưu: ', 'Saved version: ')+Path(saved['exported']).name)
                except (OSError, ValueError, KeyError, TypeError) as error:
                    fail(error)
        render(keep_view=False)
        if parent.winfo_ismapped():
            prepare()

    def add():
        files = filedialog.askopenfilenames(parent=parent, title=t('Chọn file để thêm', 'Select media to add'),
                                            filetypes=[(t('File media', 'Media files'), '*.mp4 *.mov *.mkv *.mp3 *.wav *.m4v *.aac'),
                                                       (t('Tất cả file', 'All files'), '*.*')])
        indices = selected()
        insert_files(files, indices[0] if indices else len(rows))

    def insert_rows(items, at):
        undo.append(list(rows))
        rows[at:at] = items
        render(tuple(range(at, at + len(items))))
        table.see(str(at))

    def insert_files(files, at):
        if not files or not prepared or loading:
            return
        cycle = rows[min(at,len(rows)-1)].get('cycle','') if rows else 1
        additions = []
        try:
            for path in files:
                name = Path(path).name
                if re.match(r'^(?:MED[ _]+TIME\b|MEDITATION\b)', name, re.I):
                    kind = 'meditation'
                elif re.search(r'^[- _]+(?:WV|CYCLE\s*\d+)\b', name, re.I):
                    kind = 'marker'
                elif re.match(r'^(?:TSER|TEASER)[ _-]+', name, re.I):
                    kind = 'teaser'
                else:
                    kind = 'program'
                additions.append(dict(name=name, path=path, duration=measure(path), kind=kind, cycle=cycle, playlist_paths=[path]))
        except Exception as error:
            fail(error)
            return
        insert_rows(additions, at)

    def copy_selected_rows():
        indices = selected()
        if indices:
            source_dir = Path(schedule['m3u_path']).parent
            clipboard[:] = [
                dict(rows[index], playlist_paths=[
                    str(path if Path(path).is_absolute() else (source_dir / path).absolute())
                    for path in rows[index]['playlist_paths']
                ])
                for index in indices
            ]

    def paste_copied_rows():
        if clipboard:
            indices = selected()
            at = indices[-1] + 1 if indices else len(rows)
            insert_rows([dict(row, playlist_paths=list(row['playlist_paths'])) for row in clipboard], at)

    def index_at(y, empty_target):
        iid = table.identify_row(y)
        if not iid:
            return empty_target
        _, top, _, height = table.bbox(iid)
        return int(iid) + (y >= top + height/2)

    def remove():
        indices = selected()
        if not indices or loading:
            return
        undo.append(list(rows))
        for index in reversed(indices):
            del rows[index]
        render((min(indices[0], len(rows)-1),) if rows else ())

    def move(indices, target):
        if loading:
            return
        reordered, position = move_rows(rows, indices, target)
        if all(a is b for a,b in zip(rows,reordered)):
            return
        undo.append(list(rows))
        rows[:] = reordered
        render(tuple(range(position, position+len(indices))))
        table.see(str(position))

    def nudge(direction):
        indices = selected()
        if indices:
            target = max(0,indices[0]-1) if direction < 0 else min(len(rows),indices[-1]+2)
            move(indices, target)

    def on_press(event):
        nonlocal drag
        iid = table.identify_row(event.y)
        drag = None
        if iid and not event.state & (1|4):
            indices = selected()
            drag = (event.y, indices if int(iid) in indices else [int(iid)])

    def on_drop(event):
        nonlocal drag
        if drag is None:
            return
        y, indices = drag
        drag = None
        if abs(event.y-y)<5:
            return
        move(indices,index_at(event.y,0 if event.y < y else len(rows)))

    def on_drag(event):
        if drag is None or abs(event.y-drag[0])<5:
            return
        if event.y < 26:
            table.yview_scroll(-1, 'units')
        elif event.y > table.winfo_height()-24:
            table.yview_scroll(1, 'units')
        return 'break'

    def edit_display_name(event):
        nonlocal drag
        iid = table.identify_row(event.y)
        if loading or not prepared or not iid or table.identify_column(event.x) != '#3':
            return
        drag = None
        index = int(iid)
        row = rows[index]
        if not row['playlist_paths']:
            return 'break'
        opened_generation = generation
        value = simpledialog.askstring(
            t('Đổi tên file trong lịch', 'Rename file in schedule'),
            t('Nhập tên file mới trong cùng thư mục. PIP cập nhật tên ở mọi cycle.',
              'Enter the new file name in the same folder. PIP updates the name across all cycles.'),
            initialvalue=row.get('display_name', row['name']), parent=parent)
        if value and value.strip() and generation == opened_generation:
            source = schedule['m3u_path']
            name = value.strip()
            updated = None
            relinked = False
            if len(row['playlist_paths']) == 1:
                old = playback_path(Path(source).parent, row['playlist_paths'][0])
                try:
                    new = sibling_media_path(old, name)
                    if new is None:
                        raise ValueError(t('Tên file không hợp lệ.', 'Invalid file name.'))
                    if str(new) != str(old):
                        updated = relink_matching_rows(rows, source, old, new, measure)
                        relinked = True
                except Exception as error:
                    fail(error)
                    return 'break'
            if updated is None:
                updated = rename_matching_rows(rows, source, index, name)
            if updated != rows:
                undo.append(list(rows))
                rows[:] = updated
                render(tuple(selected()) or (index,))
                if relinked:
                    count = sum(bool(item.get('missing_media')) for item in rows)
                    report = t('Đã cập nhật đường dẫn: ', 'Updated file path: ') + new.name
                    if count:
                        report += t(' · Dòng còn thiếu file: ', ' · Rows still missing files: ') + str(count)
                    status.configure(text=report)
        return 'break'

    def undo_edit():
        if undo:
            rows[:] = undo.pop()
            render()

    def export():
        source = Path(schedule['m3u_path'])
        destination = filedialog.asksaveasfilename(
            parent=parent, title='Export M3U', initialdir=source.parent,
            initialfile=f'{source.stem} adjusted.m3u', defaultextension='.m3u',
            filetypes=[('M3U', '*.m3u')])
        if destination:
            try:
                export_rows(destination, rows, source)
            except Exception as error:
                fail(error)
                return
            messagebox.showinfo('Export M3U', t('Đã xuất M3U mới: ', 'Exported new M3U: ')+destination, parent=parent)

    def save():
        try:
            path = save_adjustment(state_dir, episode, imported, schedule, rows, offset)
        except (OSError, ValueError) as error:
            fail(error)
            return
        saved_rows[:] = rows
        status.configure(text=t('Đã lưu và xuất: ', 'Saved and exported: ')+path.name)

    def start_from_original():
        if rows != saved_rows and undo and not messagebox.askyesno(
                title,t('Nạp lịch gốc và bỏ các thay đổi chưa lưu?', 'Load the original and discard unsaved edits?'),parent=parent):
            return
        reset(base_schedule, base_config, episode, restore_saved=False)

    def refresh_temps():
        nonlocal loading
        from queue import Empty, Queue
        from threading import Thread
        if loading or not prepared or not rows:
            return
        selection = selected()
        snapshot = list(rows)
        source = schedule['m3u_path']
        ep, source_config = episode, config
        request_generation = generation
        results = Queue()
        loading = True
        render(selection)
        status.configure(text=t('Đang kiểm tra file mới và đọc thời lượng…', 'Checking for new files and reading durations…'))

        def worker():
            try:
                refreshed, source_failures, checked = {}, {}, False
                source_error = None
                with _temp_refresh_lock:
                    try:
                        from create_episode import refresh_playlist_temps
                        inputs = source_config
                        if not inputs and state_dir and str(ep).isdigit():
                            scan_path = Path(state_dir) / f'EP_{ep}_scan.json'
                            if scan_path.is_file():
                                inputs = json.loads(scan_path.read_text(encoding='utf-8'))
                        paths = automatic_source_paths(snapshot, source)
                        if scan_sources:
                            refreshed, source_failures, checked = refresh_playlist_temps(ep, inputs, paths, scan_sources)
                    except Exception as error:
                        source_error = error
                    mapped_rows = update_temp_paths(snapshot, source, refreshed)
                    durations, measure_failures = measure_playlist_files(mapped_rows, source, measure)
                result = refreshed, source_failures, checked, source_error, mapped_rows, durations, measure_failures
                results.put((result, None))
            except Exception as error:
                results.put((None, error))

        def poll():
            nonlocal loading
            try:
                result, error = results.get_nowait()
            except Empty:
                parent.after(100, poll)
                return
            loading = False
            if generation != request_generation:
                render()
                return
            if error:
                status.configure(text='')
                render(selection)
                fail(error)
                return
            refreshed, source_failures, checked, source_error, mapped_rows, durations, measure_failures = result
            updated = apply_measured_durations(mapped_rows, source, durations)
            changed = sum(before is not after for before, after in zip(mapped_rows, updated))
            rows[:] = updated
            undo[:] = [apply_measured_durations(update_temp_paths(previous, source, refreshed), source, durations)
                       for previous in undo]
            render(selection)
            report = t('Temp cập nhật: ', 'Temps updated: ') + str(len(set(refreshed.values())))
            if source_error:
                report = t('Chưa kiểm tra được nguồn trên W.', 'Could not check W for new files.')
            elif not checked:
                report = t('Không có dữ liệu temp của EP này.', 'No temp records for this episode.')
            elif not refreshed and not source_failures:
                report = t('Không có temp mới.', 'No new temps.')
            report += t(' · Dòng đổi thời lượng: ', ' · Durations changed: ') + str(changed)
            status.configure(text=report)
            warnings = []
            if source_error:
                warnings.append(str(source_error))
            if source_failures:
                details = '\n'.join(f'{path.name} — {error}' for path, error in list(source_failures.items())[:8])
                warnings.append(t('File chưa cập nhật:', 'Files not refreshed:') + '\n' + details)
            if measure_failures:
                details = '\n'.join(path.name for path in list(measure_failures)[:8])
                warnings.append(t('Giữ thời lượng cũ cho file không đọc được:', 'Kept old durations for unreadable files:')
                                + '\n' + details)
            if warnings:
                messagebox.showwarning(title, '\n\n'.join(warnings), parent=parent)

        Thread(target=worker,daemon=True).start()
        parent.after(100,poll)

    def import_file():
        nonlocal loading
        from queue import Empty, Queue
        from threading import Thread
        from live_schedule import import_playlist
        if loading:
            return
        if rows != saved_rows and undo and not messagebox.askyesno(
                title,t('Mở M3U khác và bỏ các thay đổi chưa lưu?', 'Open another M3U and discard unsaved edits?'),parent=parent):
            return
        path = filedialog.askopenfilename(parent=parent, title='Import M3U',
                                          initialdir=initialdir, filetypes=[('M3U', '*.m3u *.m3u8')])
        if not path:
            return
        value = current_ep()
        try:
            selected_offset = float(current_offset() or 0)
            if not math.isfinite(selected_offset):
                raise ValueError
        except ValueError:
            fail(t('Start offset không hợp lệ.', 'Invalid start offset.'))
            return
        matches = re.search(r'\bEP[ _-]+(\d{4})\b', Path(path).stem, re.I)
        number = int(matches[1]) if matches else int(value) if str(value).isdigit() else None
        if number is None:
            fail(t('Chọn EP trước khi import M3U.', 'Select an EP before importing M3U.'))
            return
        queue = Queue()
        loading = True
        import_button.configure(state='disabled')
        render()
        status.configure(text=t('Đang đọc M3U và đo thời lượng…', 'Reading M3U and measuring media…'))

        def worker():
            try:
                queue.put((import_playlist(path, require_meditation=False, allow_missing=True), None))
            except Exception as error:
                queue.put((None, error))

        def poll():
            nonlocal loading
            try:
                document, error = queue.get_nowait()
            except Empty:
                parent.after(100, poll)
                return
            loading = False
            import_button.configure(state='normal')
            if error:
                status.configure(text='')
                render()
                fail(error)
                return
            imported_offset = document.get('resume',{}).get('start_seconds')
            if imported_offset is not None:
                imported_offset -= 3600
            else:
                imported_offset = selected_offset
            reset(dict(episode=number,m3u_path=document['path'],
                       cycles=[{'rows':document['rows']}],start_offset_seconds=imported_offset),
                  new_episode=number,restore_saved=False)
            report = t('Đang chỉnh: ', 'Editing: ')+Path(path).name
            missing = sum(bool(row.get('missing_media')) for row in document['rows'])
            if missing:
                report += t(' · Dòng thiếu file, nhấp đúp tên để đổi đường dẫn: ',
                            ' · Rows with missing files, double-click the name to relink: ') + str(missing)
            status.configure(text=report)

        Thread(target=worker, daemon=True).start()
        parent.after(100, poll)

    buttons = []
    if imported:
        import_button = ttk.Button(toolbar, text='Import M3U', command=import_file)
        import_button.pack(side='left', padx=(0,6))
    for label, command in ((t('Thêm file', 'Add files'), add), (t('Bỏ mục', 'Remove'), remove),
                           ('↑', lambda:nudge(-1)), ('↓', lambda:nudge(1))):
        button = ttk.Button(toolbar, text=label, command=command, width=3 if label in ('↑','↓') else None)
        button.pack(side='left', padx=(0,6))
        buttons.append(button)
    undo_button = ttk.Button(toolbar, text=t('Hoàn tác', 'Undo'), command=undo_edit)
    undo_button.pack(side='left', padx=(0,6))
    if not imported:
        original_button = ttk.Button(toolbar,text=t('Nạp lịch gốc', 'Load original'),command=start_from_original)
        original_button.pack(side='left', padx=(0,6))
    save_button = ttk.Button(toolbar,text='Save',command=save)
    save_button.pack(side='left', padx=(0,6))
    export_button = ttk.Button(toolbar, text='Export M3U', command=export)
    export_button.pack(side='left')
    refresh_duration_button = ttk.Button(toolbar,text=t('Cập nhật file (F4)', 'Refresh files (F4)'),command=refresh_temps)
    refresh_duration_button.pack(side='left',padx=(6,0))

    def schedule_shortcut(event):
        if not parent.winfo_exists() or not parent.winfo_ismapped():
            return
        if event.keysym == 'F4':
            if event.state & (0x0001 | 0x0004 | 0x0008 | 0x20000):
                return
            button = refresh_duration_button
        else:
            button = export_button if event.state & 0x0001 else save_button
        if button.instate(('!disabled',)):
            button.invoke()
            return 'break'

    def edit_shortcut(event):
        if (not parent.winfo_exists() or not parent.winfo_ismapped() or not prepared or loading
                or event.state & 0x0001 or isinstance(event.widget, (tk.Entry, ttk.Entry, tk.Text))):
            return
        if event.keysym.lower() == 'c':
            copy_selected_rows()
        elif event.keysym.lower() == 'v':
            paste_copied_rows()
        elif undo_button.instate(('!disabled',)):
            undo_button.invoke()
        return 'break'

    window = parent.winfo_toplevel()
    window.bind('<Control-KeyPress-s>', schedule_shortcut, add='+')
    window.bind('<Control-KeyPress-S>', schedule_shortcut, add='+')
    window.bind('<F4>', schedule_shortcut, add='+')
    for key in 'cCvVzZ':
        window.bind(f'<Control-KeyPress-{key}>', edit_shortcut, add='+')
    status.pack(before=table_frame, anchor='w')
    table.bind('<ButtonPress-1>', on_press, add='+')
    table.bind('<B1-Motion>', on_drag, add='+')
    table.bind('<ButtonRelease-1>', on_drop, add='+')
    table.bind('<Double-Button-1>', edit_display_name, add='+')
    table.bind('<Delete>', lambda _event:remove())
    enable_windows_file_drop(table, lambda files,y:insert_files(files,index_at(y,len(rows))))
    parent.bind('<Map>', lambda _event:prepare(), add='+')
    render()
    return reset
