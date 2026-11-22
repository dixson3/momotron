import json,os,sys,pim
d=os.getcwd(); mode=sys.argv[1]
s=pim.Pim(f"ladybug:{d}/store",None,actor="momotron",create=True,cwd=d)
for f,n in [("planning.edn","planning"),("val.edn","plan-validation"),("res.edn","plan-research")]: s.graph_mount({"file":f"file:{f}","as":n})
pl=pim.Pim(s.store_uri,"planning",actor="observer",cwd=d)
owner = "planning#planning" if mode=="epic" else pl.node_create({"kind":"task","label":["momotron-revision"],"prop":['title="Rev 1"']})["node"]["id"]
r=pim.Pim(s.store_uri,"plan-research",actor="agent",cwd=d)
v=pim.Pim(s.store_uri,"plan-validation",actor="observer",cwd=d)
run=r.invoke("plan-research#research",owner=owner,owner_namespace="planning",hook="research",plan="planning",params={"question":"q"},by="observer")["run"]
outs={"retrieve":{"sources":[]},"assess":{"assessment":[]},"synthesize":{"draft":"x"},"critique":{"route":"accept"},"publish":{"report":"r","sources":[]}}
for i in range(20):
    a=r.run("run",{"op":"ready","target":run})["actionable"]
    if not a: break
    o=a[0]; at=r.run("run",{"op":"claim","target":o["occurrence"]},by="agent")["attempt"]
    loc=o["element"].rsplit("/",1)[1]
    if o["kind"]=="task": r.run_complete(o["occurrence"],attempt=at,outputs=outs[loc],by="agent")
    else: r.run("run",{"op":"complete","target":o["occurrence"]},by="agent")
print("research", r.run_outcome(run)["outcome"])
if len(sys.argv)>2:
    for name in ("report.md","sources.json"):
        print("ref", pl.ref_add({"node":owner,"kind":"path","target":f"file:runs/20261122-01/artifacts/research/{run[:16]}/{name}#sha256={'a'*64}","role":f"research:{run}"})["added"]["id"][:8])
extra=[pim.Pim(s.store_uri, ns, actor=a, cwd=d) for ns in ('planning','plan-research','plan-validation') for a in ('a1','a2','a3','a4')]
for h in extra: h.node_list({'label':['x']})
print('handles', len(extra)+4)
try: print("invoke validation ok", v.invoke("plan-validation#validate",owner="planning#planning",owner_namespace="planning",hook="validation",plan="planning",by="observer")["status"])
except pim.PimError as e: print("invoke validation ERR", e.message[:200])
