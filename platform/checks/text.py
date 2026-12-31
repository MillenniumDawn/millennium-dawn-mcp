"""Text outside the Windows code page, long file lists, and paths a caller compares."""
import subprocess
def show(name,r,n=400):
    print(f"{name:22} err={r.err} ok={r.get('ok')} {digest(r.d if r.d is not None else r.text)} {json.dumps(slashes(r.d),ensure_ascii=False)[:n] if r.d is not None else r.text[:n]}")
def export(i,names):
    start,end="2026-01-01T00:00:00Z","2026-01-01T00:00:12Z"
    jobs=[{"databaseId":i*10+k,"name":n,"status":"completed","conclusion":"success","startedAt":start,"completedAt":end,"steps":[]} for k,n in enumerate(names)]
    return {"databaseId":i,"attempt":1,"headSha":"abc","displayTitle":"CI","status":"completed","conclusion":"success","createdAt":start,"startedAt":start,"updatedAt":end,"jobs":jobs}
r=await call('validation_timing_summary',content=json.dumps([export(1,['unit tests']),export(2,['тести 🚢','łódź'])]),include_steps=True); show('timing',r,900)
r=await call('check_attribution_labels',content='Fix\n\nCo-Authored-By: Żółw 🐢 <a@b.c>\nGenerated with Claude Code\n'); show('attribution',r,700)
head='[2000.01.03.01][effectbase.cpp:1783]:  1:00, 3 January, 2000: '
lines=[f"[00:01:{i:02}]{head}{who}: {what}" for i,(who,what) in enumerate((who,what) for who in ('Türkiye',"Côte d'Ivoire",'Łódź','Україна') for what in ('Weekly Economic Update: Treasury: 29.5 Treasury Rate: 2 Debt: 108 Interest Rate: 4 Population Tax Rate: 6 Corporate Tax Rate: 8','Inflation Update: Current Inflation Rate: 5.5%'))]
log=root/'platform-check.log'; log.write_bytes(('\n'.join(lines)+'\n').encode())
r=await call('summarize_game_log',path=str(log)); show('game log',r,1500)
for name,args in (('focus_pacing',{}),('content_coverage',{'tag':'UKR'}),('economy_trend',{}),('benchmark_report',{})):
    r=await call(name,path=str(log),**args); show(name,r,500)
log.unlink()
def git(*a): return subprocess.run(['git','-C',str(root),'-c','user.name=t','-c','user.email=t@example.com','-c','core.autocrlf=false',*a],capture_output=True,check=True).stdout.decode().strip()
before=git('rev-parse','HEAD')
f=root/'events'/'łódź.txt'; f.write_text('add_namespace = lodz\n',encoding='utf-8',newline='\n')
git('add','--','events/łódź.txt'); git('commit','-q','-m','Zażółć gęślą jaźń 🐢')
r=await call('review_branch',base='HEAD~1'); print('review_branch',r.err,r.get('ok'),r.get('exit_code'),str(r.get('error'))[:300],'names:',sorted({w for w in re.findall(r'\S*(?:ł|🐢|jaźń)\S*',r.get('report') or r.text)})[:9])
r=await call('diff_summary',base='HEAD~1'); print('diff_summary',r.get('ok'),[x.get('file') or x.get('path') for x in (r.get('files') or [])])
r=await call('lint',files=['events/łódź.txt'],limit=5); print('lint',r.get('ok'),[(c['name'],c['ok'],c.get('total'),str(c.get('error'))[:80]) for c in r.get('checks') or []])
r=await call('validate',validator='events',files=['events/łódź.txt'],limit=5); print('validate',r.get('ok'),r.get('total'),str(r.get('error'))[:200],[i['file'] for i in r.get('issues') or []][:3])
git('reset','-q','--soft',before); git('rm','-q','--cached','--','events/łódź.txt'); f.unlink(); print('clean again:',repr(git('status','--porcelain','--untracked-files=no')))
files=sorted(p.relative_to(root).as_posix() for d in ('common/national_focus','common/decisions','common/ideas','events','common/scripted_effects','common/scripted_triggers','history/countries') for p in (root/d).rglob('*.txt'))
for n in (300,900,len(files)):
    pick=files[:n]; r=await call('lint',files=pick,checks=['common_mistakes'],validators=[],limit=1)
    print('lint',len(pick),'files of',len(files),'characters',len(' '.join(pick)),'ok',r.get('ok'),[(c['name'],c['ok'],c.get('total'),str(c.get('error'))[:160]) for c in r.get('checks') or []] or r.text[:200])
loc=sorted(p.relative_to(root).as_posix() for p in (root/'localisation/english').rglob('*.yml'))
r=await call('lint',files=loc,checks=['loc_encoding'],validators=[],limit=1); print('lint',len(loc),'loc files, characters',len(' '.join(loc)),r.get('ok'),[(c['name'],c['ok'],c.get('total'),str(c.get('error'))[:160]) for c in r.get('checks') or []])
parents=['ISR_national_camp']
for f in sorted((root/'common/national_focus').glob('*.txt')):
    m=re.search(r'(?ms)^shared_focus\s*=\s*\{.*?^\tid\s*=\s*(\w+)',f.read_text(encoding='utf-8-sig'))
    if m: parents.append(m[1])
print(len(parents)-1,'files with shared focuses')
for parent in parents:
    r=await call('suggest_focus_position',parent=parent,count=2); show('slot '+parent,r,300)
for key in ('add-leader/SKILL','add-leader/SKILL.md','add-leader','focus-tree-reference','.claude/skills/add-leader/SKILL'):
    for kind in ('skill','claude_docs'):
        r=await call('lookup_docs',kind=kind,key=key); print('docs',kind,key,r.get('ok'),str(r.get('error'))[:100],[e.get('key') for e in (r.get('entries') or r.get('results') or [])][:3])
