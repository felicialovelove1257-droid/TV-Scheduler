"""Keep cycle ADS stable; adjust only the cycles nearest Meditation."""
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
import re

MT_SEARCH_SECONDS=15
SEARCH_TIME_CHOICES=(30,60,120,180,240,300)


def search_time_seconds(value):
    return value if type(value) is int and value in SEARCH_TIME_CHOICES else SEARCH_TIME_CHOICES[0]


def repeat_cycle_ads(rows, pending, make, missing):
    cycles=sorted({r['cycle'] for r in rows})
    # A common block boundary avoids scattering a priority ad across cycles.
    available={c:{r['block'] for r in rows if r['cycle']==c and r.get('free_slot')} for c in cycles}
    common=set.intersection(*(available[c] for c in cycles)) if cycles else set()
    order=list(dict.fromkeys(r['block'] for r in rows if r.get('free_slot')))
    placements={}
    for path,kind in pending:
        block=next((b for b in order if b in common),None)
        if block is None:
            missing.append('Thiếu vị trí ADS chung giữa các cycle: '+path.name)
            continue
        common.remove(block);placements[block]=(path,kind)
    result=[]
    for row in rows:
        r=dict(row);result.append(r)
        if r.get('free_slot') and r['block'] in placements:
            path,kind=placements[r['block']]
            r.pop('free_slot',None);boundary=r.pop('boundary','program')
            result.append(dict(make(path,r['cycle'],r['block'],kind),boundary=boundary,cycle_template=True))
    return result


def legal_mt_boundaries(rows):
    """Exclude ordinary show interiors even if an insert inherited a boundary."""
    upcoming = None
    next_programs = []
    for row in reversed(rows):
        next_programs.append(upcoming)
        if row.get('kind') == 'program':
            upcoming = row
    previous = None
    result = []
    for row, following in zip(rows, reversed(next_programs)):
        if row.get('kind') == 'program':
            previous = row
        if row.get('boundary') and previous and following:
            same_show = (previous['cycle'], previous['block']) == (following['cycle'], following['block'])
            nwn_cut = (row['boundary'] == 'nwn_segment'
                       and previous['block'] in (4,8)
                       and re.search(r'\bNWN\s+(?:S1C|S2|S3)\b', previous['name'], re.I))
            if same_show and not nwn_cut:
                row = dict(row)
                row.pop('boundary')
        result.append(row)
    return result


def optimize_near_mt(rows, options, assets, target, optimize, assign, *, deadline=None, search_scale=1, wide_search=False):
    """Exhaust normal boundaries and ADS adjustments before interrupting NWN."""
    import time
    if deadline is None:
        deadline=time.monotonic()+MT_SEARCH_SECONDS
    fitting_assets = SimpleNamespace(duration=lru_cache(maxsize=None)(assets.duration))
    rows = legal_mt_boundaries(rows)
    preferred=[];previous_program=None
    for row in rows:
        r=dict(row)
        if r.get('kind')=='program':previous_program=r
        if r.get('boundary') and previous_program and re.search(r'\bNWN\s+S(?:1[ABC]?|2)\b',previous_program.get('name',''),re.I):
            r['_mt_saved_boundary']=r.pop('boundary')
        preferred.append(r)
    best=(rows,None,[])
    for allow_priority,allow_fn in ((False,False),(False,True),(True,True)):
        if time.monotonic()>=deadline:break
        for candidates in (preferred, rows):
            if time.monotonic()>=deadline:break
            result=_optimize_near_mt(candidates,options,fitting_assets,target,optimize,assign,allow_priority,allow_fn,deadline,search_scale,wide_search)
            if result[1] and (not best[1] or abs(result[1][3])<abs(best[1][3])):
                best=result
            if result[1] and abs(result[1][3])<=15:break
        if best[1] and abs(best[1][3])<=15:break
    fitted, solution, changes=best
    if any('_mt_saved_boundary' in row for row in fitted):
        fitted=[dict(row) for row in fitted]
        for row in fitted:
            if '_mt_saved_boundary' in row:row['boundary']=row.pop('_mt_saved_boundary')
    return fitted,solution,changes


def _optimize_near_mt(rows, options, assets, target, optimize, assign, allow_priority=False,allow_fn=False,deadline=None,search_scale=1,wide_search=False):
    import time
    # First exhaust Max/No Max changes while preserving every ADS position.
    # Reserve most of the budget for local ADS adjustments instead of allowing
    # the Max-only pre-pass to consume it all.
    prepass_deadline=time.monotonic()+3*search_scale
    if deadline is not None:prepass_deadline=min(deadline,prepass_deadline)
    initial=optimize(rows,[],assets,target,tolerance=15,deadline=prepass_deadline)
    if initial and abs(initial[3])<=15:return rows,initial,[]
    elapsed=0;boundaries=[]
    for i,r in enumerate(rows):
        elapsed+=r['duration']
        if r.get('boundary'):boundaries.append((i,elapsed))
    if not boundaries:return rows,initial,[]
    best=(rows,initial,[])
    state_limit=3000*search_scale
    cycles=sorted({r['cycle'] for r in rows})
    options=list(dict.fromkeys(options))
    from schedule_timing import INSERT_KINDS, removable_fn_copies
    from smtv_intro import is_intro, start_slots
    fn_removable=removable_fn_copies(rows) if allow_fn else set()
    depths = range(len(cycles) - 1, -1, -1) if wide_search else range(len(cycles))
    for depth in depths:
        if deadline is not None and time.monotonic()>=deadline:return best
        for end,base in sorted(boundaries,key=lambda v:abs(target-v[1])):
            if deadline is not None and time.monotonic()>=deadline:return best
            mt_cycle=rows[end]['cycle']
            prior=[c for c in cycles if c<=mt_cycle]
            allowed=set(prior[-(depth+1):])
            # Cycle immediately before MT is selected naturally when MT is at its end.
            prefix=rows[:end+1]
            free=[r for r in prefix if r.get('free_slot') and r['cycle'] in allowed]
            starts=[prefix[i] for i in start_slots(prefix) if prefix[i]['cycle'] in allowed]
            used={(r['cycle'],r.get('path')) for r in prefix if r['kind'] in INSERT_KINDS}
            ad_actions=[]
            for path in options:
                seconds=assets.duration(path)
                eligible=starts if is_intro(path) else [
                    r for r in free if seconds<120 or r.get('insert_slot')!='inside_show']
                count=len({r['cycle'] for r in eligible if (r['cycle'],str(path)) not in used})
                ad_actions.extend([(seconds,'ad',path)]*count)
            def required_gap(index):
                anchor=next((p for p in reversed(prefix[:index]) if p.get('kind')=='program'),None)
                return bool(anchor and anchor.get('required_insert'))
            removable=[i for i,r in enumerate(prefix) if r['cycle'] in allowed
                       and (r.get('kind') in (('optional','intro','PRIORITY') if allow_priority else ('optional','intro')) or i in fn_removable) and not r.get('priority_name')
                       and not required_gap(i)]
            swaps=[i for i,r in enumerate(prefix) if r.get('alternative')]
            gap=target-base
            possible_addition = (sum(rows[i]['alternative']['delta'] for i in swaps)
                                 + sum(seconds for seconds,_,_ in ad_actions))
            if best[1] and gap - possible_addition >= abs(best[1][3]):
                continue
            if gap < -sum(rows[i]['duration'] for i in removable)-15:continue
            # Fallback order: add locally; move to after MT; then remove ADS.
            modes = ('add','move','remove') if removable else ('add',)
            for mode in modes:
                if deadline is not None and time.monotonic()>=deadline:return best
                actions=[(rows[i]['alternative']['delta'],'max',i) for i in swaps]
                actions += ad_actions
                if mode!='add':actions += [(-rows[i]['duration'],'remove',i) for i in removable if mode!='move' or rows[i]['kind']!='intro']
                states={0:((),(),())}
                lower=-sum(rows[i]['duration'] for i in removable) if mode!='add' else 0
                upper=max(0,gap+15-lower)
                for seconds,kind,value in actions:
                    if deadline is not None and time.monotonic()>=deadline:break
                    delta=round(seconds*1000);new={}
                    for total,(chosen,ads,removed) in states.items():
                        next_total=total+delta
                        if not lower*1000-1<=next_total<=upper*1000+1:continue
                        if kind=='ad' and len(ads)>=len(free)+len(starts):continue
                        item=(chosen+(value,) if kind=='max' else chosen,
                              ads+(value,) if kind=='ad' else ads,
                              removed+(value,) if kind=='remove' else removed)
                        old=new.get(next_total,states.get(next_total))
                        if old is None or (len(item[1])+len(item[2]),len(item[0]))<(len(old[1])+len(old[2]),len(old[0])):new[next_total]=item
                    states.update(new)
                    if len(states)>state_limit:
                        states=dict(sorted(states.items(),key=lambda x:abs(x[0]-gap*1000))[:state_limit])
                def candidate_order(entry):
                    total, (_, ads, removed) = entry
                    error = abs(total - gap*1000)
                    edits = len(ads) + len(removed)
                    return (0, edits, error) if error <= 15000 else (1, error, edits)

                partial_checks = 0
                for _,(chosen,ads,removed) in sorted(states.items(),key=candidate_order):
                    if deadline is not None and time.monotonic()>=deadline:return best
                    remaining=gap-sum(rows[i]['alternative']['delta'] for i in chosen)-sum(assets.duration(p) for p in ads)+sum(rows[i]['duration'] for i in removed)
                    partial = abs(remaining)>15
                    if partial:
                        if (mode!='add' or remaining<0 or not ads
                                or (best[1] and remaining>=abs(best[1][3]))):
                            continue
                        partial_checks += 1
                        if partial_checks > 24:
                            break
                    # Keep an occupied slot occupied when an ADS is removed; additions use independent free gaps.
                    trial=[dict(r) for i,r in enumerate(rows) if i not in removed]
                    index_map={old:new for new,old in enumerate(i for i in range(len(rows)) if i not in removed)}
                    new_end=index_map.get(end)
                    if new_end is None:continue
                    for r in trial[:new_end+1]:
                        if r['cycle'] not in allowed:
                            r.pop('free_slot',None);r['_intro_disabled']=True
                    placements=assign(trial[:new_end+1],ads,assets)
                    if placements is None:continue
                    changes=[];destinations={}
                    if mode=='move':
                        valid=True
                        for i in removed:
                            ad=rows[i]
                            candidates=[j for j,r in enumerate(trial) if j>new_end and r['cycle']==ad['cycle']==mt_cycle
                                        and r.get('free_slot') and j not in destinations
                                        and (ad['duration']<120 or r.get('insert_slot')!='inside_show')]
                            if not candidates:valid=False;break
                            destinations[candidates[0]]=ad
                        if not valid:continue
                    for i in removed:
                        ad=rows[i]
                        changes.append(dict(cycle=ad['cycle'],name=ad['name'],action='move_after_mt' if mode=='move' else 'remove',reason='Canh MT trong ±15 giây; đã thử các phương án gần hơn.'))
                    if destinations:
                        expanded=[]
                        for i,r in enumerate(trial):
                            expanded.append(r)
                            if i in destinations:
                                moved=dict(destinations[i],block=r['block']);r.pop('free_slot',None)
                                moved['boundary']=r.pop('boundary','program');expanded.append(moved)
                        trial=expanded # All inserted destinations follow end, so prefix indices stay valid.
                    answer=(new_end,tuple(index_map[i] for i in chosen),ads,remaining)
                    if partial:
                        best = (trial,answer,[])
                        break
                    return trial,answer,changes
    return best
