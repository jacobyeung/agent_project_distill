import json, sys, collections
def rows(p):
    o={}
    for l in open(p):
        d=json.loads(l)
        if "qid" in d: o[d["qid"]]=d
    return o
def off(rs):
    c=collections.defaultdict(list)
    for r in rs: c[r["category"]].append(r["score"])
    return 100*sum(sum(v)/len(v) for v in c.values())/len(c), 100*sum(r["score"] for r in rs)/len(rs)
old=rows(sys.argv[1]); new=rows(sys.argv[2])
for bm in ("vsi5130","dsi","egoexo4d_2ab","dev_twins"):
    o={k:v for k,v in old.items() if v["benchmark"]==bm}; n={k:v for k,v in new.items() if v["benchmark"]==bm}
    com=sorted(set(o)&set(n))
    ob,mb=off([o[q] for q in o]); nb,mn=off([n[q] for q in n])
    ident=sum(o[q]["pred_text"]==n[q]["pred_text"] for q in com)
    idp=sum(o[q]["parsed"]==n[q]["parsed"] for q in com)
    cw=sum(bool(o[q]["correct"]) and not n[q]["correct"] for q in com)
    wc=sum((not o[q]["correct"]) and bool(n[q]["correct"]) for q in com)
    sd=sum(o[q]["score"]!=n[q]["score"] for q in com)
    ans=sum(r["parsed"] is not None for r in n.values()); tr=sum(bool(r["truncated"]) for r in n.values())
    print(f"{bm}: banked n={len(o)} new n={len(n)} common={len(com)} banked_official={ob:.2f} micro={mb:.2f} | new_official={nb:.2f} micro={mn:.2f} diff={nb-ob:+.2f} | identical_text={ident} identical_parsed={idp} score_differs={sd} correct->wrong={cw} wrong->correct={wc} | new parsed={ans} truncated={tr}")
