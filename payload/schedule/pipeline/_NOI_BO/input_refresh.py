"""Refresh PIP inputs from a Google Sheets Excel download."""
import os
import json
import re
import shutil
import tempfile
from datetime import date, datetime
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from import_sources import NS_MAIN, read_shared_strings, read_sheet, sheet_targets


SOURCE_TABS = {
    'IP 1 2026 airring': 'INPUT_1',
    'IP 2 SCHEDULING EP LIST': 'INPUT_2',
    'IP 3 Ads Schedule': 'INPUT_3',
}
XML = f'{{{NS_MAIN}}}'
ONLINE_TABS = {'INPUT_1': 1296114813, 'INPUT_2': 2125955545, 'INPUT_3': 1435905674}
MAX_PAGE = 12 * 1024 * 1024


class SheetGrid(HTMLParser):
    """Read the viewer grid using Google's row and column coordinates."""
    def __init__(self, gid):
        super().__init__(convert_charrefs=True)
        self.gid = str(gid)
        self.grid = False
        self.body = False
        self.columns = []
        self.rows = {}
        self.row = None
        self.position = 0
        self.visible_row = 0
        self.spans = {}
        self.cell = None
        self.parts = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'table' and 'waffle' in attrs.get('class', '').split():
            self.grid = True
        if not self.grid:
            return
        if tag == 'tbody':
            self.body = True
        if tag == 'th':
            match = re.fullmatch(self.gid + r'([CR])(\d+)', attrs.get('id', ''))
            if match:
                index = int(match[2])
                if match[1] == 'C':
                    self.columns.append(index)
                else:
                    self.row = index
                    self.rows[index] = {}
        elif tag == 'td' and self.body and self.row is not None:
            while self.spans.get(self.position, 0) > self.visible_row:
                self.position += 1
            width = int(attrs.get('colspan', '1'))
            height = int(attrs.get('rowspan', '1'))
            if self.position + width > len(self.columns):
                raise ValueError('Unexpected Google Sheets column layout.')
            self.cell = self.columns[self.position]
            self.parts = []
            if height > 1:
                for slot in range(self.position, self.position + width):
                    self.spans[slot] = self.visible_row + height
            self.position += width
        elif tag == 'br' and self.parts is not None:
            self.parts.append('\n')

    def handle_data(self, value):
        if self.parts is not None:
            self.parts.append(value)

    def handle_endtag(self, tag):
        if tag == 'td' and self.parts is not None:
            self.rows[self.row][self.cell] = ''.join(self.parts).replace('\xa0', ' ')
            self.parts = None
        elif tag == 'tr' and self.row is not None:
            self.visible_row += 1
            self.position = 0
            self.row = None
        elif tag == 'tbody':
            self.body = False
        elif tag == 'table':
            self.grid = False

    def values(self):
        if not self.columns or not self.rows or max(self.rows) > 20000 or max(self.columns) > 1000:
            raise ValueError('Missing or unsupported Google Sheets grid.')
        return [[self.rows.get(i, {}).get(j, '') for j in range(max(self.columns)+1)]
                if i in self.rows else [] for i in range(max(self.rows)+1)]


def _fetch_grid(sheet_id, gid):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', sheet_id):
        raise ValueError('Invalid Google Sheets ID.')
    query = urlencode({'headers': 'true', 'gid': gid})
    url = f'https://docs.google.com/spreadsheets/d/{sheet_id}/htmlview/sheet?{query}'
    with urlopen(url, timeout=18) as response:
        page = response.read(MAX_PAGE + 1)
    if len(page) > MAX_PAGE:
        raise ValueError('Google Sheets page is too large.')
    parser = SheetGrid(gid)
    parser.feed(page.decode('utf-8'))
    parser.close()
    return parser.values()


def online_cache_path(directory, episode):
    return directory / f'EP_{int(episode)}_online_input.json'


def online_snapshot_path(directory, sheet_id):
    source_key = sha256(sheet_id.encode('utf-8')).hexdigest()[:16]
    return directory / f'online_input_{source_key}.json'


def claim_daily_online_refresh(directory, sheet_id, *, day=None):
    """Claim one automatic attempt per day across PIP windows on this PC."""
    snapshot = online_snapshot_path(directory, sheet_id)
    marker = directory / 'online_input_refresh' / f'{snapshot.stem}_{day or date.today()}.stamp'
    marker.parent.mkdir(parents=True, exist_ok=True)
    try:
        with marker.open('x'):
            pass
    except FileExistsError:
        return False
    return True


def refresh_online(sheet_id, episode, directory):
    from episode_scanner import extract_ads, extract_cycle_rules, extract_program

    tabs, errors = {}, []
    with ThreadPoolExecutor(max_workers=len(ONLINE_TABS)) as workers:
        requests = {tab: workers.submit(_fetch_grid, sheet_id, gid) for tab, gid in ONLINE_TABS.items()}
        for tab, request in requests.items():
            try:
                rows = request.result()
                _validate_input(tab, rows)
                if tab == 'INPUT_1':
                    extract_program(rows, episode)
                elif tab == 'INPUT_2' and not extract_cycle_rules(rows, episode).get('source_column'):
                    raise ValueError('Không tìm thấy EP ' + str(episode))
                elif tab == 'INPUT_3' and not extract_ads(rows, episode).get('source_row'):
                    raise ValueError('Không tìm thấy EP ' + str(episode))
                tabs[tab] = rows
            except (OSError, ValueError, KeyError, IndexError) as error:
                errors.append(f'{tab} — {error}')
    if errors:
        raise ValueError('\n'.join(errors))
    # Each response contains the entire tab, so all EPs can use the same snapshot.
    path = online_snapshot_path(directory, sheet_id)
    payload = json.dumps(tabs, ensure_ascii=False, separators=(',', ':'))
    if path.is_file() and path.read_text(encoding='utf-8', errors='replace') == payload:
        claim_daily_online_refresh(directory, sheet_id)
        return path
    directory.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=directory, mode='w', encoding='utf-8', delete=False) as handle:
            temp = Path(handle.name)
            handle.write(payload)
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    claim_daily_online_refresh(directory, sheet_id)
    return path


def _validate_input(name, rows):
    if name == 'INPUT_1':
        valid = any(re.fullmatch(r'EPISODE\s+\d+', v.strip(), re.I) for row in rows for v in row[:8])
    elif name == 'INPUT_2':
        valid = len(rows) >= 24 and rows[1][0].strip().upper() == 'EPISODE #' and any(
            v.strip().isdigit() for v in rows[1][1:])
    else:
        valid = len(rows) > 2 and len(rows[1]) > 2 and rows[1][2].strip().upper() == 'EP#' and any(
            len(row) > 2 and row[2].strip().isdigit() for row in rows[2:])
    if not valid:
        raise ValueError('Cấu trúc tab không đúng hoặc thiếu dữ liệu EP.')


def _snapshot(source, path, strings):
    """Copy literal and cached values without importing Google sheet dependencies."""
    incoming = ET.fromstring(source.read(path))
    data = ET.Element(XML+'sheetData')
    for row in incoming.findall(f'{XML}sheetData/{XML}row'):
        output_row = ET.SubElement(data, XML+'row', {'r': row.attrib['r']})
        for cell in row.findall(XML+'c'):
            kind = cell.get('t', 'n')
            value = cell.findtext(XML+'v')
            if kind == 'inlineStr':
                value = ''.join(t.text or '' for t in cell.iter(XML+'t'))
            elif kind == 's':
                value = strings[int(value)] if value is not None else ''
            if not value:
                continue
            new = ET.SubElement(output_row, XML+'c', {'r': cell.attrib['r']})
            if kind in ('s', 'str', 'inlineStr'):
                new.set('t', 'inlineStr')
                inline = ET.SubElement(new, XML+'is')
                text = ET.SubElement(inline, XML+'t', {'{http://www.w3.org/XML/1998/namespace}space':'preserve'})
                text.text = value
            else:
                if kind != 'n':
                    new.set('t', kind)
                ET.SubElement(new, XML+'v').text = value
        if not len(output_row):
            data.remove(output_row)
    sheet = ET.Element(XML+'worksheet')
    sheet.append(data)
    return ET.tostring(sheet, encoding='utf-8', xml_declaration=True)


def refresh_input(download, workbook, backup_dir):
    """Verify all three tabs before atomically replacing the local workbook."""
    download, workbook, backup_dir = map(Path, (download, workbook, backup_dir))
    if download.resolve() == workbook.resolve():
        raise ValueError('Choose the Google Sheets download.')
    original_stat = workbook.stat()
    with tempfile.NamedTemporaryFile(dir=workbook.parent, suffix='.xlsx', delete=False) as handle:
        staged = Path(handle.name)
    try:
        with ZipFile(download) as source, ZipFile(workbook) as local, ZipFile(staged, 'w') as output:
            source_paths, local_paths = sheet_targets(source), sheet_targets(local)
            strings = read_shared_strings(source)
            changes = {}
            for origin, target in SOURCE_TABS.items():
                changes[local_paths[target]] = _snapshot(source, source_paths[origin], strings)
            for member in local.infolist():
                output.writestr(member, changes[member.filename] if member.filename in changes else local.read(member))
        with ZipFile(staged) as verified:
            tabs = sheet_targets(verified)
            shared = read_shared_strings(verified)
            for target in SOURCE_TABS.values():
                _validate_input(target, read_sheet(verified, tabs[target], shared))
        latest_stat = workbook.stat()
        if (original_stat.st_mtime_ns, original_stat.st_size) != (latest_stat.st_mtime_ns, latest_stat.st_size):
            raise OSError('INPUT.xlsx changed during update.')
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / f'{workbook.stem}_before_schedule_refresh_{datetime.now():%Y%m%d_%H%M%S_%f}.xlsx'
        shutil.copy2(workbook, backup)
        os.replace(staged, workbook)
        return backup
    finally:
        staged.unlink(missing_ok=True)


def show_refresh(parent, workbook, backup_dir, source_file, episode, on_success, on_offline):
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk
    from queue import Empty, Queue
    from threading import Thread
    import webbrowser

    dialog = tk.Toplevel(parent)
    dialog.title('Cập nhật lịch')
    dialog.transient(parent)
    dialog.grab_set()
    body = ttk.Frame(dialog, padding=16)
    body.pack(fill='both', expand=True)
    status = tk.StringVar(value='Đang lấy lịch từ Google Sheets…')
    ttk.Label(body, textvariable=status, wraplength=480).pack(anchor='w', pady=(0, 12))
    fallback = ttk.Frame(body)

    def get_source():
        sheet_id = source_file.read_text(encoding='utf-8').strip() if source_file.is_file() else ''
        if re.fullmatch(r'[A-Za-z0-9_-]+', sheet_id):
            return sheet_id
        url = simpledialog.askstring('Cập nhật lịch', 'Dán link Google Sheets của lịch:', parent=dialog)
        if not url:
            return None
        match = re.fullmatch(r'https://docs\.google\.com/spreadsheets/d/([\w-]+)(?:[/?#].*)?', url.strip())
        if not match:
            raise ValueError('Link Google Sheets không hợp lệ.')
        source_file.parent.mkdir(parents=True, exist_ok=True)
        source_file.write_text(match[1], encoding='utf-8')
        return match[1]

    def download():
        try:
            sheet_id = get_source()
            if not sheet_id or webbrowser.open(f'https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=xlsx'):
                return
        except (OSError, ValueError):
            pass
        messagebox.showwarning('Cập nhật lịch', 'Không mở được trang tải. Hãy cập nhật INPUT.xlsx trên máy.', parent=dialog)

    def use_local():
        try:
            on_offline()
        except OSError as error:
            show_error(error)
            return
        dialog.destroy()

    def choose():
        selected = filedialog.askopenfilename(parent=dialog, title='Chọn file Excel vừa tải',
                                              filetypes=[('Excel', '*.xlsx')])
        if not selected:
            return
        try:
            backup = refresh_input(selected, workbook, backup_dir)
            on_offline()
        except Exception as error:
            messagebox.showwarning('Cập nhật lịch',
                                   'Chưa cập nhật được lịch. Kiểm tra file tải, đóng INPUT.xlsx nếu đang mở hoặc cập nhật INPUT.xlsx thủ công.\n\n'+str(error),
                                   parent=dialog)
            return
        messagebox.showinfo('Cập nhật lịch',
                            'Đã cập nhật INPUT_1, INPUT_2 và INPUT_3. Bấm Scan EP để đọc dữ liệu mới.\n\nBản dự phòng: '+str(backup),
                            parent=dialog)
        dialog.destroy()

    def show_error(error=None):
        text = 'Không lấy được lịch online. Hãy cập nhật INPUT.xlsx trên máy hoặc nhập bản Excel mới.'
        if error:
            text += '\n\n' + str(error)
        status.set(text)
        fallback.pack(fill='x')
        dialog.protocol('WM_DELETE_WINDOW', dialog.destroy)

    ttk.Button(fallback, text='Dùng INPUT trên máy', command=use_local).pack(side='left')
    ttk.Button(fallback, text='Tải từ Google Sheets', command=download).pack(side='left', padx=6)
    ttk.Button(fallback, text='Chọn file đã tải', command=choose).pack(side='left')
    ttk.Button(fallback, text='Đóng', command=dialog.destroy).pack(side='left', padx=6)
    try:
        sheet_id = get_source()
    except (OSError, ValueError) as error:
        show_error(error)
        return
    if not sheet_id:
        dialog.destroy()
        return
    results = Queue()
    dialog.protocol('WM_DELETE_WINDOW', lambda: None)

    def worker():
        try:
            refresh_online(sheet_id, episode, source_file.parent)
            results.put(None)
        except Exception as error:
            results.put(error)

    def poll():
        try:
            error = results.get_nowait()
        except Empty:
            dialog.after(100, poll)
            return
        if error is not None:
            show_error(error)
            return
        on_success('Đã lưu lịch Google Sheets cho EP ' + str(episode) + '. Bấm Scan EP để đọc dữ liệu mới.')
        dialog.destroy()

    Thread(target=worker, daemon=True).start()
    dialog.after(100, poll)
