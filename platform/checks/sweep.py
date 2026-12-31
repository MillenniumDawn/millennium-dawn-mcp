"""Many files, countries and folders per tool, also with the path style of the machine."""
import os,random
rnd=random.Random(7)
def rel(p): return p.relative_to(root).as_posix()
def native(p): return p.replace('/',os.sep)
def show(name,arg,r,note=''):
    d=r.d
    print(f"{name:22} {arg[:70]:70} ok={r.get('ok')} err={r.err} {digest(d if d is not None else r.text)} {note}{'' if r.get('ok') or d is None else str(r.get('error'))[:110]}")
def pick(folder,n,pattern='*.txt'):
    files=sorted(rel(p) for p in (root/folder).rglob(pattern) if p.is_file())
    return rnd.sample(files,min(n,len(files)))
focus=sorted(rel(p) for p in (root/'common/national_focus').glob('*.txt'))
# shared focuses: files that define or import them
shared=[f for f in focus if 'shared_focus' in (root/f).read_text(encoding='utf-8-sig',errors='replace')]
for f in shared+rnd.sample([f for f in focus if f not in shared],12):
    a=await call('focus_layout',file=f,limit=40); show('focus_layout',f,a)
    b=await call('focus_layout',file=native(f),limit=40)
    if digest(a.d)!=digest(b.d): print('   DIFFERENT with native path',digest(b.d))
for f in shared:
    ids=re.findall(r'(?m)^shared_focus\s*=\s*\{[^}]*?\bid\s*=\s*(\w+)',(root/f).read_text(encoding='utf-8-sig',errors='replace'))
    for i in ids[:1]+ids[-1:]:
        r=await call('suggest_focus_position',parent=i); show('suggest_focus_position',i,r,note=f"trees={len(r.d.get('trees',[]))} ")
        r=await call('resolve_focus',focus_id=i); show('resolve_focus',i,r)
for t in ('UKR','ISR','USA','CHI','SOV','GER','FRA','BRA','ENG','SER'):
    for tool in ('list_country_content','check_refs','focus_graph'):
        show(tool,t,await call(tool,tag=t,**({'limit':20} if tool=='check_refs' else {})))
for folder in ('common/decisions','common/decisions/categories','common/ideas','common/characters','common/military_industrial_organization/organizations','common/scripted_effects','common/units/equipment','events','history/countries','history/units','common/scripted_guis','common/ai_strategy'):
    for f in pick(folder,3):
        a=await call('check_refs',files=[f],limit=20); show('check_refs',f,a)
        for form in (native(f),str(root/f)):
            b=await call('check_refs',files=[form],limit=20)
            keep=lambda d:[(u['kind'],u['ref'],u['count']) for u in d.get('unresolved',[])]
            if keep(a.d)!=keep(b.d): print('   DIFFERENT with another form of the path')
        show('generate_missing_loc',f,await call('generate_missing_loc',file=native(f)))
        show('fix_lint styling',f,await call('fix_lint',fixer='styling',path=native(f)))
        show('fix_lint log_ids',f,await call('fix_lint',fixer='log_ids',path=native(f)))
        show('check_encoding',f,await call('check_encoding',files=[native(f)]))
        show('parse_file',f,await call('parse_file',path=native(f),top_level_only=True))
for kind,folder in (('focus','common/national_focus'),('event','events'),('decision','common/decisions'),('idea','common/ideas'),('mio','common/military_industrial_organization/organizations')):
    for f in pick(folder,3):
        show('standardize '+kind,f,await call('standardize',path=native(f),content_type=kind))
for kind,folder in (('scripted_effect','common/scripted_effects'),('scripted_trigger','common/scripted_triggers'),('idea','common/ideas'),('scripted_loc','common/scripted_localisation')):
    for f in pick(folder,2):
        show('find_unreferenced '+kind,f,await call('find_unreferenced',kind=kind,file=native(f),limit=20))
for kind,ids in (('focus',['ISR_national_camp','UKR_party_regions_start']),('event',['pmc_events.2','UNSC.200']),('idea',['NATO_member']),('character',['ENG_prince_charles']),('mio',['FRA_nexter_manufacturer']),('country_history',['UKR','AUS']),('sprite',['GFX_goal_unknown','GFX_lend_lease']),('scripted_effect',['AB_war_main','AFG_build_infrastructure_or_internet']),('scripted_trigger',['10_percent_government_popularity']),('country_tag',['UKR']),('oob',['ABK_2000_bba']),('technology',['AA_upgrade_1']),('division_template',['ABK_2000_nsb:Morskoy Pekhotnyy Batalyon','ABK_2000_nonnsb:Motostrelkovaya Brigada'])):
    for i in ids: show('show_definition '+kind,i,await call('show_definition',kind=kind,id=i))
for kind in ('effect','trigger','modifier','docs','skill'):
    r=await call('lookup_docs',kind=kind,limit=100); show('lookup_docs',kind,r)
    for e in (r.d.get('entries') or [])[:100]:
        for key in ([e['key'],e['key'].replace('.claude/skills/',''),e['key'].replace('.claude/skills/','').replace('/references/','/')] if kind=='skill' else [e['key']])[:3]:
            one=await call('lookup_docs',kind=kind,key=key)
            if not one.get('ok'): print('   no answer for',kind,key,one.get('error'))
for u in ('md://focus/ISR_national_camp','md://event/pmc_events.2','md://decision/debt_default_main_mission','md://idea/NATO_member','md://sprite/GFX_lend_lease','md://loc/ISR'):
    r=await res(u); print(f"{u:60} err={r.err} {digest(r.text)} {len(r.text)}")
files=['common/national_focus/05_israel.txt','common/ideas/00_african_ideas.txt','events/Israel.txt','common/decisions/05_CHI_decisions.txt','interface/MD_goals.gfx','localisation/english/MD_focus_ISR_l_english.yml']
files=[f for f in files if (root/f).exists()]
a=await call('lint',files=files,limit=50); show('lint',f'{len(files)} files',a)
b=await call('lint',files=[native(f) for f in files],limit=50); show('lint',f'{len(files)} files, native paths',b)
for v in ('style','variables','ideas','events','decisions','focus_tree','cosmetic_tags','common_mistakes'):
    r=await call('validate',validator=v,files=[native(f) for f in files],limit=20)
    if isinstance(r.d,dict): r.d.pop('elapsed_s',None); r.d.pop('duration_s',None)
    show('validate files',v,r)
for f in ('common/national_focus/05_israel.txt','common/national_focus/05_ukraine.txt'):
    tag='ISR' if 'israel' in f else 'UKR'
    show('focus_reward_audit',f,await call('focus_reward_audit',tag=tag,limit=10))
    show('focus_overlap_scenarios',f,await call('focus_overlap_scenarios',file=native(f),tag=tag,limit=10))
    show('rename_focus_ids',f,await call('rename_focus_ids',focus_file=native(f),tag=tag,limit=10))
