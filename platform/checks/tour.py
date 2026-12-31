"""Every tool that works without a log, a save or git history, with ordinary arguments."""
FF='common/national_focus/05_israel.txt'
OK={
'resolve_focus':dict(focus_id='ISR_national_camp'),'resolve_loc':dict(key='ISR'),'resolve_sprite':dict(name='GFX_goal_unknown'),'resolve_event':dict(event_id='pmc_events.2'),
'resolve_decision':dict(decision_id='debt_default_main_mission'),'resolve_decision_category':dict(category_id='economic_decisions'),'resolve_mio':dict(mio_id='FRA_nexter_manufacturer'),
'resolve_ai_strategy':dict(strategy_id='SIA'),'resolve_scripted_gui':dict(gui_id='x'),'resolve_idea':dict(idea_id='NATO_member'),'resolve_country_tag':dict(tag='UKR'),
'resolve_character':dict(character_id='ENG_prince_charles'),'resolve_trait':dict(trait_id='organizer'),'resolve_scripted_effect':dict(effect_id='x'),'resolve_scripted_trigger':dict(trigger_id='x'),
'resolve_on_action':dict(on_action_id='on_startup'),'resolve_technology':dict(technology_id='x'),'resolve_dynamic_modifier':dict(modifier_id='x'),'resolve_modifier_definition':dict(modifier_id='x'),
'resolve_country_history':dict(tag='UKR'),'resolve_division_template':dict(template_id='x'),'resolve_oob':dict(oob_id='UKR_2000'),'show_definition':dict(kind='focus',id='ISR_national_camp'),
'parse_file':dict(path=FF,top_level_only=True),'parse_string':dict(text='a = b'),'find_focuses':dict(tag='ISR',limit=3),'find_country_tags':dict(query='UK',limit=3),'find_characters':dict(query='ENG',limit=3),
'find_traits':dict(query='org',limit=3),'find_scripted_effects':dict(query='gdp',limit=3),'find_scripted_triggers':dict(query='gdp',limit=3),'find_mios':dict(query='FRA',limit=3),'find_on_actions':dict(query='on_',limit=3),
'find_technologies':dict(query='a',limit=3),'find_dynamic_modifiers':dict(query='a',limit=3),'find_modifier_definitions':dict(query='a',limit=3),'find_country_histories':dict(query='U',limit=3),
'find_division_templates':dict(query='a',limit=3),'find_oobs':dict(query='a',limit=3),'lookup_docs':dict(kind='effect',key='add_ideas'),'find_references':dict(kind='idea',target='NATO_member',limit=3),
'find_unreferenced':dict(kind='idea',file='common/ideas/00_african_ideas.txt',limit=3),'list_country_content':dict(tag='ISR'),'check_equipment_variant':dict(text='create_equipment_variant = { name = "x" type = medium_plane_airframe_1 modules = { } }'),
'validate_list':dict(limit=3),'fix_lint':dict(fixer='styling',content='a = b\n'),'generate_focus':dict(id='TST_a',tag='TST'),'generate_event':dict(namespace='tst',number=1),'generate_decision':dict(id='TST_d'),'generate_idea':dict(id='TST_i'),
'generate_gfx_entry':dict(name='GFX_x',texturefile='gfx/x.dds'),'generate_gfx_merge':dict(texture_dir='interface',gfx_file='interface/MD_goals.gfx',prefix='GFX_',limit=2),'generate_loc_stub':dict(keys=[{'key':'a','value':'b'}]),
'generate_missing_loc':dict(focus_ids=['ISR_national_camp']),'standardize':dict(content='focus_tree = {\n\tid = x\n}\n',content_type='focus'),'transform_content':dict(transform='logging_tool',content='x = { }',action='add',content_type='focus'),
'tick_audit':dict(limit=3),'tick_spot_check':dict(files=['common/on_actions/99_SIA_on_actions.txt'],limit=3),'estimate_gdp':dict(tag='ISR'),'event_load':dict(tag='ISR',limit=2),'ai_path_report':dict(tag='ISR',limit=2),'focus_reward_audit':dict(tag='ISR',limit=2),'focus_overlap_scenarios':dict(file=FF,tag='ISR',limit=2),'rename_focus_ids':dict(focus_file=FF,tag='ISR',limit=2),
'calculate_days':dict(year=2020,month=2,day=3),'validation_timing_summary':dict(content='{}'),'focus_graph':dict(tag='ISR'),'check_refs':dict(tag='ISR',limit=2),'focus_layout':dict(tag='ISR',limit=2),
'suggest_focus_position':dict(parent='ISR_national_camp'),'render_focus_tree':dict(tag='ISR',focus_ids=['ISR_national_camp'],format='png'),'check_encoding':dict(files=[FF]),
'check_attribution_labels':dict(content='hello'),'validate':dict(validator='style',limit=2),'lint':dict(files=[FF],limit=2),
}

SKIP={'summarize_game_log','focus_pacing','content_coverage','economy_trend','benchmark_report','script_test_report','inspect_save','save_structure','save_integrity','diff_summary','changelog_preflight','review_branch'}
tools=(await session.list_tools()).tools
print('tools',len(tools),'without a call',sorted(t.name for t in tools if t.name not in OK and t.name not in SKIP))
styles={}
for name in sorted(OK):
    r=await call(name,**OK[name])
    keep={k:v for k,v in (r.d or {}).items() if k not in ('html_path','png_path','path','file_path','timings','timing')} if isinstance(r.d,dict) else r.text
    print(f"{name:28} ok={r.get('ok')} err={r.err} keys={len(r.d) if isinstance(r.d,dict) else None} {digest(keep)} {'' if r.get('ok') else (r.get('error') or '')[:120] if r.d else r.text[:120]}")
    if name in ('find_references','render_focus_tree'):
        for k,v in sorted(keep.items()): print(f"      {k:24} {digest(v)} {json.dumps(slashes(v),ensure_ascii=False,sort_keys=True)[:300]}")
    bad=backslash_paths(r.d)
    if bad: styles[name]=(len(bad),bad[0][:100])
for find,resolve,arg,field in (('find_country_tags','resolve_country_tag','tag','tag'),('find_characters','resolve_character','character_id','id'),('find_traits','resolve_trait','trait_id','id'),('find_scripted_effects','resolve_scripted_effect','effect_id','id'),('find_scripted_triggers','resolve_scripted_trigger','trigger_id','id'),('find_mios','resolve_mio','mio_id','id'),('find_on_actions','resolve_on_action','on_action_id','id'),('find_technologies','resolve_technology','technology_id','id'),('find_dynamic_modifiers','resolve_dynamic_modifier','modifier_id','id'),('find_modifier_definitions','resolve_modifier_definition','modifier_id','id'),('find_country_histories','resolve_country_history','tag','tag'),('find_division_templates','resolve_division_template','template_id','id'),('find_oobs','resolve_oob','oob_id','id')):
    r=await call(find,query='a',limit=40)
    rows=next((v for v in r.d.values() if isinstance(v,list) and v),[])
    ids=[row if isinstance(row,str) else row.get(field) or next(iter(row.values())) for row in rows]
    got=[(await call(resolve,**{arg:i})).d for i in ids]
    print(f"{resolve:28} {len(ids)} ids, found {sum(1 for g in got if g and g.get('ok'))}, {digest(got)}")
print('answers with backslashes in paths:',json.dumps(styles))
