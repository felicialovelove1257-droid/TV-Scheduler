"""Infer a starting occurrence from both programs in an airing notice."""
import re
from zipfile import BadZipFile
from schedule_engine import show_aliases,show_alias_pattern,show_code,show_title_prefix


def airing_block_codes(episode, program):
    from ap_rules import slot_family
    codes = {1: slot_family(episode, program), 3: 'BMD', 4: 'NWN', 7: 'BMD', 8: 'NWN'}
    for show in program.get('active_shows', []):
        block = {1: 2, 2: 5, 3: 6}.get(show.get('output_slot', show.get('slot')))
        code = show_code(show.get('code', '')).upper()
        if block and re.fullmatch(r'[A-Z][A-Z0-9]*', code) and (block != 2 or program.get('schedule_type') != 'FN'):
            codes[block] = code
    return dict(sorted(codes.items()))


def continuation_block(codes, first_order, final_order, start_block=None):
    if not first_order or not final_order:
        return None
    blocks = list(codes)
    candidates = set()
    for index, block in enumerate(blocks):
        if start_block is not None and block != start_block:
            continue
        order = blocks[index:] + blocks[:index]
        names = [codes[number] for number in order]
        if first_order == names[:len(first_order)] and final_order == names[:len(final_order)]:
            candidates.add(order[len(final_order) % len(order)])
    return next(iter(candidates)) if len(candidates) == 1 else None


def next_day_notice(episode, next_block=None, *, text=None):
    """Generate an announcement or check the one from the Word footer."""
    upcoming = int(episode) + 1
    result = {'text': text or '', 'level': 'REVIEW', 'message': ''}
    if text is None and next_block is None:
        result['message'] = 'Chưa xác định được show mở đầu ngày mai từ phần cuối lịch.'
        return result
    if text is not None:
        if not text:
            result['message'] = 'Không thấy dòng Next day will air trong Word.'
            return result
        numbers = re.findall(r'(?<!\d)\d{4}(?!\d)', text)
        if not numbers or any(int(number) != upcoming for number in numbers):
            result.update(level='ERROR', message='Số EP trong thông báo ngày mai phải là '+str(upcoming)+'.')
            return result
        if not re.search(r'\bFOLLOWED\s+BY\b', text, re.I):
            result.update(level='ERROR', message='Thông báo ngày mai cần ghi hai show theo thứ tự phát.')
            return result
    from episode_scanner import extract_program, load_inputs
    try:
        program = extract_program(load_inputs(upcoming)['INPUT_1'], upcoming)
    except (OSError, ValueError, KeyError, IndexError, BadZipFile):
        result['message'] = 'Chưa đọc được INPUT của EP '+str(upcoming)+' để kiểm tra thông báo ngày mai.'
        return result
    codes = airing_block_codes(upcoming, program)
    expected = ''
    if next_block in codes:
        blocks = list(codes)
        subsequent = blocks[(blocks.index(next_block)+1) % len(blocks)]
        expected = f'Next day will air {upcoming} {codes[next_block]} followed by {upcoming} {codes[subsequent]}'
    if text is None:
        if not expected:
            result['message'] = 'Show nối tiếp hiện tại chưa có vị trí tương ứng trong INPUT ngày mai.'
        else:
            result.update(level='PASS', text=expected)
        return result
    if expected and ' '.join(text.upper().split()) == expected.upper():
        result.update(level='PASS', message='Thông báo ngày mai khớp INPUT và thứ tự nối tiếp.')
        return result
    actual, _ = infer_start(text, program, program.get('schedule_type') == 'FN', upcoming)
    if actual is None or (expected and actual != next_block):
        result.update(level='ERROR', message='Thông báo ngày mai không khớp thứ tự show.' + (' Dự kiến '+expected if expected else ''))
    elif expected:
        result.update(level='PASS', message='Thông báo ngày mai khớp INPUT và thứ tự nối tiếp.')
    else:
        result['message'] = 'Hai show khớp INPUT ngày mai. Chưa xác định được vị trí nối tiếp từ phần cuối Word.'
    return result

def infer_start(sentence, program, fn, episode=None):
    text=sentence.upper().strip()
    if episode is not None:
        numbers=re.findall(r'\b(?:EP\s*)?(\d{4})\b',text)
        if numbers and any(int(n)!=int(episode) for n in numbers):
            return None, 'Số EP trong thông báo khác EP đang quét.'
    halves=re.split(r'\bFOLLOWED\s+BY\b|\s*/\s*',text)
    fixed_blocks={'WOW':{1},'AP':{1},'BMD':{3,7},'NWN':{4,8}}
    aliases={alias:blocks.copy() for code,blocks in fixed_blocks.items() for alias in show_aliases(code)}
    active=[1,3,4,5,7,8] if fn else [1,2,3,4,5,7,8]
    for show in program.get('active_shows',[]):
        slot=show.get('output_slot')
        block={1:2,2:5,3:6}.get(slot)
        if not block or (fn and block==2): continue
        names=show_aliases(show.get('code',''))
        if not names: continue
        if block==6 and block not in active: active.insert(active.index(7),6)
        for token in (*names,f"SHOW {show.get('slot',slot)}"):
            aliases.setdefault(token,set()).add(block)
        # When a show moves because of FN, accept its original and output slot labels.
        aliases.setdefault(f'SHOW {slot}',set()).add(block)
        aliases.setdefault('SHOW',set()).add(block)
    def find(part):
        found=[]
        titles=[]
        for start in re.finditer(r'(?<![A-Z0-9])[A-Z0-9]', part):
            position = start.start()
            if titles and position < titles[-1][1]:
                continue
            named = show_title_prefix(part[position:])
            if named:
                titles.append((position, position + named[1], named[0]))
        for token,blocks in aliases.items():
            pattern=show_alias_pattern(token)
            if not pattern:continue
            match=re.search(r'(?<![A-Z0-9])'+pattern+r'(?![A-Z0-9])',part)
            if match:
                if any(start <= match.start() < end and code != show_code(token).upper()
                       for start, end, code in titles):
                    continue
                found.append((match.start(),len(match.group()),blocks))
        if not found: return set()
        first=min(p for p,_,_ in found)
        longest=max(length for p,length,_ in found if p==first)
        return set().union(*(bs for p,length,bs in found if p==first and length==longest))
    def unknown(part,position):
        accepted=', '.join(sorted(token for token,blocks in aliases.items() if blocks & set(active)))
        return None, ('Cannot identify '+position+': '+part.strip()+'\n\nReason: no recognized program code matches this text in the current EP.\nAccepted names/codes: '+accepted+'\n\nCheck the notice against INPUT, or select Start block manually.')
    starts=find(halves[0]) & set(active)
    if not starts: return unknown(halves[0],'starting program')
    for offset,part in enumerate(halves[1:],1):
        next_blocks=find(part) & set(active)
        if not next_blocks: return unknown(part,'following program')
        starts={b for b in starts if active[(active.index(b)+offset)%len(active)] in next_blocks}
        if not starts: return None, ('Programs were recognized, but their order does not match this EP.\nNotice: '+sentence+'\nCurrent block order: '+' -> '.join(map(str,active))+'\nCheck INPUT / the notice, or select Start block manually.')
    if len(starts)!=1: return None, 'Có nhiều vị trí phù hợp; thêm “followed by …” hoặc chọn block tay.'
    block=next(iter(starts))
    return block, f'→ Block {block} (đã đối chiếu chương trình kế tiếp)' if len(halves)>1 else f'→ Block {block}'
