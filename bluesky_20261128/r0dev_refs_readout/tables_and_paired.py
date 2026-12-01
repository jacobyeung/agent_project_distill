import json, sys, numpy as np
from collections import defaultdict
W="/scratch/jjyeung/orch_home_distill/bluesky_20261128/"
D=W+"logs/r0dev_refs_readout/"
V=W+"logs/gate_v2/verdict_s2parent_5529a5a3/20261201T132859Z/"
ARMS={"v1.1":V+"v11/x/out/merged_preds.jsonl","parent":V+"parent/x/out/merged_preds.jsonl","B0":V+"b0/x/out/merged_preds.jsonl",
"B1 free":D+"b1_free256/x/out/merged_preds.jsonl","B1 prefill":D+"b1_prefill32/x/out/merged_preds.jsonl"}
def load(p):
    H=None;R={}
    for l in open(p):
        r=json.loads(l)
        if "_header" in r: H=r["_header"]
        else: R[r["qid"]]=r
    return H,R
data={k:load(p) for k,p in ARMS.items()}
print("## integrity (from predictions)")
for k,(H,R) in data.items():
    rows=list(R.values())
    print(k,"n",len(rows),"header",{x:(str(v)[:12] if v else v) for x,v in H.items()},
     "empty",sum(1 for r in rows if not str(r.get("pred_text","")).strip()),
     "truncated",sum(1 for r in rows if r.get("truncated")),
     "unparsed",sum(1 for r in rows if r.get("parsed") is None),
     "tool_calls_nonzero",sum(1 for r in rows if r.get("tool_calls")),
     "max_new_tok",max(r.get("n_new_tokens") or 0 for r in rows),"median_new_tok",float(np.median([r.get("n_new_tokens") or 0 for r in rows])),
     "benchmarks",sorted({r["benchmark"] for r in rows}))
qs=sorted(data["B0"][1]); 
cat={q:data["B0"][1][q]["category"] for q in qs}
cats=sorted(set(cat.values()))
S={k:np.array([float(R[q]["score"]) for q in qs])*100 for k,(H,R) in data.items()}
ci=np.array([cats.index(cat[q]) for q in qs])
def macro(s): return np.mean([s[ci==i].mean() for i in range(len(cats))])
print("\n## five-arm table")
print("| family | n | "+" | ".join(S)+" |"); print("|---|---:|"+"---:|"*len(S))
for i,c in enumerate(cats): print(f"| {c} | {(ci==i).sum()} | "+" | ".join(f"{S[k][ci==i].mean():.2f}" for k in S)+" |")
print("| micro | 2169 | "+" | ".join(f"{S[k].mean():.2f}" for k in S)+" |")
print("| macro | | "+" | ".join(f"{macro(S[k]):.2f}" for k in S)+" |")
print("\n## B1 minus v1.1 / B0 per family (free, prefill)")
for i,c in enumerate(cats):
    print(c, " ".join(f"{k}-{r}:{S[k][ci==i].mean()-S[r][ci==i].mean():+.2f}" for k in ("B1 free","B1 prefill") for r in ("v1.1","B0")))
print("\n## paired format comparison")
a,b=S["B1 free"]/100,S["B1 prefill"]/100
print("free right/prefill wrong",int(((a==1)&(b==0)).sum()),"free wrong/prefill right",int(((a==0)&(b==1)).sum()),"both right",int(((a==1)&(b==1)).sum()),"both wrong",int(((a==0)&(b==0)).sum()),"n non-binary scores",int((~np.isin(a,[0,1])|~np.isin(b,[0,1])).sum()),"items with different score",int((a!=b).sum()))
d=(S["B1 prefill"]-S["B1 free"])
rng=np.random.default_rng(0); n=len(qs); micro=[];mac=[]
idx_by=[np.where(ci==i)[0] for i in range(len(cats))]
for _ in range(10000):
    ix=rng.integers(0,n,n); micro.append(d[ix].mean())
    mac.append(np.mean([d[rng.choice(ii,len(ii))].mean() for ii in idx_by]))
print("micro diff (prefill-free) %.3f CI95 [%.3f, %.3f]"%(d.mean(),*np.percentile(micro,[2.5,97.5])))
print("macro diff (prefill-free) %.3f CI95 [%.3f, %.3f]"%(macro(S['B1 prefill'])-macro(S['B1 free']),*np.percentile(mac,[2.5,97.5])))
print("per-family diff (prefill-free), item-resample within family:")
for i,c in enumerate(cats):
    dd=d[ci==i]; bs=[dd[rng.integers(0,len(dd),len(dd))].mean() for _ in range(10000)]
    ra=a[ci==i];rb=b[ci==i]
    print(f"{c} {dd.mean():+.2f} [{np.percentile(bs,2.5):+.2f},{np.percentile(bs,97.5):+.2f}] free>pre {int(((ra==1)&(rb==0)).sum())} pre>free {int(((ra==0)&(rb==1)).sum())}")
