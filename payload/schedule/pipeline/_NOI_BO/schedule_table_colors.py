"""Shared row colors for the Cycle 1 and All cycles schedule tables."""
from pathlib import Path


PALETTE = {
    'teaser': dict(background='#DCEBFF', foreground='#174A7E'),
    'fixed': dict(background='#FFE8B3', foreground='#5D4300'),
    'daily': dict(background='#DDF3E4', foreground='#176B46'),
    'daily_low': dict(background='#DDF3E4', foreground='#C62828'),
    'added': dict(background='#EADCF5', foreground='#5E357A'),
    'special': dict(background='#DDF3F5', foreground='#145B63'),
    'warning': dict(background='#FFF29A', foreground='#8A3B00'),
}

EVEN_BACKGROUNDS = {
    'program': '#E9EEF5',
    'teaser': '#C4DDF9',
    'fixed': '#F7D68F',
    'daily': '#C4E8D0',
    'daily_low': '#C4E8D0',
    'added': '#DBC6EF',
    'special': '#BDE6E9',
    'warning': '#F5E173',
}

INSERT_KINDS = {'teaser', 'fixed', 'optional', 'intro', 'PRIORITY', 'DO_NOT_SKIP'}


def _identity(value):
    return str(value or '').replace('\\', '/').casefold()


def build_context(schedule):
    """Build stable lookup data once, then reuse it for both tables."""
    daily = {}
    for item in schedule.get('ads_usage', []):
        info = dict(item, cycle_count=len(set(item.get('cycles', []))))
        for value in (item.get('path'), item.get('name')):
            if value:
                daily[_identity(value)] = info
    warnings = {_identity(item.get('name')) for item in schedule.get('reported_items', []) if item.get('name')}
    return dict(daily=daily, warnings=warnings, missing=[str(x).casefold() for x in schedule.get('missing', [])])


def row_style(row, context):
    """Return (tag, display name) without changing the saved schedule row."""
    name = str(row.get('name', ''))
    identity = _identity(name)
    explicit_warning = any(row.get(key) for key in ('error', 'warning', 'needs_review', 'temporary_duration', 'draft_duration'))
    named_warning = identity in context['warnings'] or any(identity and len(identity) >= 6 and identity in issue for issue in context['missing'])
    if explicit_warning or named_warning or row.get('duration', 0) <= 0:
        return 'warning', name if name.startswith('⚠ ') else '⚠ ' + name

    kind = row.get('kind', 'program')
    if kind == 'program':
        return '', name
    if kind == 'teaser':
        return 'teaser', name
    if kind == 'fixed':
        return 'fixed', name
    if row.get('mandatory_event') or kind in ('marker', 'meditation'):
        return 'special', name

    daily = context['daily'].get(_identity(row.get('path'))) or context['daily'].get(identity)
    if daily:
        return ('daily_low' if daily['cycle_count'] < 3 else 'daily'), name
    if kind in INSERT_KINDS:
        return 'added', name
    return 'special', name


def configure_tree(tree):
    for tag, colors in PALETTE.items():
        tree.tag_configure(tag, **colors)


def cycle_row_style(row, context, cycle):
    tag, name = row_style(row, context)
    if str(cycle).isdigit() and int(cycle) % 2 == 0:
        tag = 'cycle_even_' + (tag or 'program')
    return tag, name


def configure_cycle_view(tree, scrollbar, legend):
    import tkinter as tk

    for tag, background in EVEN_BACKGROUNDS.items():
        foreground = PALETTE.get(tag, {}).get('foreground', '#202020')
        tree.tag_configure('cycle_even_' + tag, background=background, foreground=foreground)

    indicator = tk.Label(legend, text='', padx=9, pady=3, font=('Segoe UI',9,'bold'), foreground='white')
    indicator.pack(side='right', padx=(8,0))

    def update(first, last):
        scrollbar.set(first, last)
        items = tree.get_children()
        cycle = tree.set(items[min(len(items)-1,round(float(first)*len(items)))], 'cycle') if items else ''
        even = str(cycle).isdigit() and int(cycle) % 2 == 0
        indicator.configure(text='Đang xem Cycle '+str(cycle or '—'),
                            background='#51405F' if even else '#243E59')

    def refresh():
        update(*tree.yview())

    tree.configure(yscrollcommand=update)
    refresh()
    return refresh


def attach_selection_total(table_frame, tree, scrollbar, duration):
    from math import fsum
    from tkinter import ttk
    from schedule_timing import clock

    strip = ttk.Frame(table_frame.master)
    strip.pack(fill='x', before=table_frame)
    label = ttk.Label(strip, text='Σ '+clock(0), font=('Segoe UI',9,'bold'))
    strip.configure(height=label.winfo_reqheight())

    def align(_event=None):
        columns = list(tree['columns'])
        length_index = columns.index('length')
        right_margin = (scrollbar.winfo_reqwidth() + sum(tree.column(key,'width') for key in columns[length_index+1:])
                        + tree.column('length','width') // 2)
        label.place(relx=1, x=-right_margin, y=0, anchor='n')

    def refresh(_event=None):
        label.configure(text='Σ '+clock(fsum(duration(iid) for iid in tree.selection())))

    tree.bind('<<TreeviewSelect>>', refresh, add='+')
    tree.bind('<Configure>', align, add='+')
    tree.bind('<ButtonRelease-1>', lambda _event:tree.after_idle(align), add='+')
    align()
    return refresh


def add_legend(parent):
    import tkinter as tk
    frame = tk.Frame(parent, background='#F0F0F0')
    frame.pack(fill='x', pady=(0, 7))
    items = [
        ('Teaser', 'teaser'),
        ('ADS cố định', 'fixed'),
        ('ADS ngày', 'daily'),
        ('ADS ngày dưới 3 cycle', 'daily_low'),
        ('ADS thêm', 'added'),
        ('Đặc biệt', 'special'),
        ('⚠ Lỗi', 'warning'),
    ]
    for text, tag in items:
        colors = PALETTE[tag]
        tk.Label(frame, text=text, padx=7, pady=3, relief='solid', borderwidth=1,
                 background=colors['background'], foreground=colors['foreground']).pack(side='left', padx=(0, 5))
    return frame
