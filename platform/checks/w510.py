for n in ("GFX_doctrine_adverse_condition_ops","GFX_SOV_SAM_S_125","GFX_lend_lease","GFX_generic_circle_background","GFX_red_cross_texticon","GFX_ENG_devolution_map","GFX_goal_generic_construct_civ_factory","GFX_nope"):
    r=await call('resolve_sprite',name=n)
    print(n,{k:r.d.get(k) for k in ('kind','file','line','source','error') if r.d.get(k)})
r=await call('show_definition',kind='sprite',id='GFX_SOV_SAM_S_125'); print(json.dumps(r.d,sort_keys=True))
r=await res('md://sprite/GFX_generic_circle_background'); print(repr(r.text))
r=await call('check_refs',files=['common/decisions/Ukraine.txt'],kinds=['sprite'],limit=20); print(json.dumps(r.d['counts']),[u['ref'] for u in r.d['unresolved']])
