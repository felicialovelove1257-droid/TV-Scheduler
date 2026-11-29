"""Infer a starting occurrence from both programs in an airing notice."""
import re
from schedule_engine import show_aliases,show_alias_pattern,show_code,show_title_prefix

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
