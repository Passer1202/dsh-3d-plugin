"""Close a new journaled A/C batch before opening any labels or computing verdicts."""
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
from math import fsum
import re

from study import WORKERS, digest, need, read, save
from audit import LOCAL, amounts, check_attempt, lines, path_for, price, trace_for
from confirmation import USABLE, load_protocol, verify_completed_run
from stages import candidate_hash

FIELDS = ("inputTokens","cachedInputTokens","outputTokens")


def token_row(row, fingerprint):
    need(type(row["status"]) is int and 200 <= row["status"] < 600 and
         type(row["estimatedCny"]) in (int,float) and row["estimatedCny"]>=0, "Unresolved network attempt")
    if row["status"]>=300 and "tokens" not in row:
        need(row["estimatedCny"]==0 and row["status"] in (401,402,403,429)
             and row.get("rejected") is True, "Missing failed-request charge")
        return None
    need(row["model"]=="deepseek-flash" and row["fingerprint"]==fingerprint
         and re.fullmatch("[0-9a-f]{64}",row["responseIdSha256"]), "Release or receipt changed")
    t = row["tokens"]
    result = dict(zip(FIELDS,(t["prompt_tokens"],t["prompt_cache_hit_tokens"],t["completion_tokens"])))
    need(all(type(v) is int and v>=0 for v in result.values()) and
         result["cachedInputTokens"]<=result["inputTokens"]
         and price(result)==round(row["estimatedCny"],8), "Token prices do not reconcile")
    return result


def journal(starts, ends, protocol):
    """Completeness is required even when a failed attempt has no saved result."""
    by_id = {r["id"]:r for r in ends}
    need(len(starts)==len(ends)==len(by_id), "Missing or duplicate HTTP receipt")
    paid = defaultdict(dict)
    hashes = set()
    for i,start in enumerate(starts,1):
        r = by_id.get(i)
        need(r and start["id"]==i and set(start)=={"id","attempt","startedAtMs","bodySha256"}
             and start.items()<=r.items() and re.fullmatch(r"[0-9]+-[AC]-1/attempt-[a-zA-Z0-9]+",r["attempt"])
             and re.fullmatch("[0-9a-f]{64}",r["bodySha256"]), "Changed dispatch")
        tm = datetime.fromtimestamp(start["startedAtMs"]/1000,LOCAL)
        need((tm.weekday()>=5 or not (9<=tm.hour<12 or 14<=tm.hour<18)) and
             r["startedAtMs"]<=r["at"] and 1<=r["activeAtStart"]<=r["concurrency"]==WORKERS, "Peak price or pacing")
        group = paid[r["attempt"]]
        tok = token_row(r,protocol["journalFingerprint"])
        if tok is not None:
            h = r["responseIdSha256"]
            need(h not in hashes, "Duplicate charged response")
            hashes.add(h)
            group[h] = tok
    total,stop = 0,None
    for r in ends:
        total += r["estimatedCny"] + r.get("extraChargeUpperCny",0)
        if stop is None and total>=protocol["flashStopCny"]:
            stop = r["at"]
    need(stop is None or all(r["startedAtMs"]<=stop for r in ends), "New request after stop")
    return paid


def interruptions(gaps,ends,protocol):
    """No charge or token count imputation. Bound a lost call using an identical resend."""
    items={r["id"]:r for r in gaps}
    need(len(items)==len(gaps),"Duplicate extra dispatch")
    totals=defaultdict(float)
    entries=[]
    for row in ends:
        gap=items.pop(row["id"],None)
        if gap is None:
            need("extraChargeUpperCny" not in row,"Unmatched recovery")
            continue
        need(protocol.get("series") in ("replication-v1","economy-v1") and protocol["flashSettings"]["agent"]["maxTokens"]==4096
             and gap["http"] in (None,502,503,504,520,521,522,523,524) and gap["chargeCny"] is None
             and gap["maxTokens"]==4096 and row["status"]==200 and row["tokens"]["prompt_tokens"]<=1_048_576
             and all(row[k]==gap[k] for k in ("bodySha256","startedAtMs","attempt"))
             and row["startedAtMs"]<=gap["failedAt"]<=gap["retryAt"]<=row["at"],"Mismatched recovery receipt")
        tm=datetime.fromtimestamp(gap["retryAt"]/1000,LOCAL)
        need(tm.weekday()>=5 or not (9<=tm.hour<12 or 14<=tm.hour<18),"Peak recovery")
        upper=(row["tokens"]["prompt_tokens"]+4*gap["maxTokens"])/1e6
        need(upper==row["extraChargeUpperCny"],"Unverified upper limit")
        trial=row["attempt"].split("/")[0]
        totals[trial]+=upper
        entries.append({"trial":trial,"status":gap["http"],"promptTokensOnRetry":row["tokens"]["prompt_tokens"],
                        "chargeCny":None,"upperCny":upper})
    need(not items,"Missing retry")
    return entries,totals


def charged_attempt(folder, trial, query, live, charges):
    """Only a final published result needs complete trace/answer coverage.

    The write-ahead journal covers empty preflight attempts and interrupted traces.
    Never infer zero from a missing result or from an unpaired network dispatch.
    """
    path,trace = path_for(folder,trial),trace_for(folder,trial)
    if live:
        rec = check_attempt(folder,trial,query)
        need(rec["status"] in USABLE, "Invalid published result")
    elif path.exists():
        rec = read(path)
        need(rec["trial_id"]==trial["id"] and rec["status"] in {"timeout","cancelled","failed","interrupted"},
             "Unpublished usable result")
    else:
        rec = {"status":"interrupted", "usage":[]}
    if live:
        seen = {}
        for e in rec["usage"]:
            need(e["type"]=="usage" and e["responseId"],"Unpriced final trial")
            seen[sha256(e["responseId"].encode()).hexdigest()] = {k:e[k] for k in FIELDS}
        need(list(seen.items())==list(charges.items()) and len(seen)==len(rec["usage"]), "Unmatched final receipt")
        amounts(rec["usage"])
    tokens = {k:sum(item[k] for item in charges.values()) for k in FIELDS}
    return {"trial":trial["id"],"status":rec["status"],"published":live,"requests":len(charges),
            "cny":price(tokens),**tokens,"resultSha256":digest(path) if path.exists() else None,
            "traceSha256":digest(trace) if trace.exists() else None}


def archived_charges(runs,plan):
    """Return separately dated credits. Only the identical opening tool prefix is reusable."""
    replay=runs/"replayed.jsonl"
    if plan.get("series")!="economy-v1" or plan["lockedCohort"]=="confirmation":
        need(not replay.exists(),"No cached responses allowed here")
        return {},{}
    index=defaultdict(list)
    if replay.exists():
        for item in lines(replay):
            index[item["attempt"]].append(item)
    bank={}
    assets={}
    for q,source in plan["archive"].items():
        name=source["stage"]
        need(name in ("dev1","dev2","dev3"),"Not an eligible archive")
        p=runs.parents[3]/"iteration-v17"/"stages"/name/"runs"
        if name not in bank:
            need(digest(p/"requests.jsonl")==source["ledgerSha256"],"Archive ledger drift")
            bank[name]={x["responseIdSha256"]:x for x in lines(p/"requests.jsonl") if x.get("responseIdSha256")}
        saved=p/"repeat-1"/"A"/(q+".json")
        need(digest(saved)==source["resultSha256"],"Wrong archive answer")
        seq=[]
        data=read(saved)
        messages=[e["data"]["message"]["content"] for e in data["session_log"] if e["type"]=="assistant/message"]
        need(len(data["usage"])==len(messages)==data["steps"]==source["requests"],"Control length drift")
        for u,blocks in zip(data["usage"],messages):
            h=sha256(u["responseId"].encode()).hexdigest()
            r=bank[name][h]
            need(r["attempt"].startswith(q+"-A-1/") and r["status"]==200 and
                 "extraChargeUpperCny" not in r,"Uncertain archive charge")
            seq.append((h,r["bodySha256"],token_row(r,plan["journalFingerprint"]),
                        any(b["type"]=="tool-call" for b in blocks)))
        assets[q]=seq
    return assets,dict(index)


def historical_portion(t,scope,folder,plan,assets,index):
    if not assets:
        return {}
    q=t["queryId"]
    if t["condition"]=="A":
        src=plan["archive"][q]
        need(digest(path_for(folder,t))==src["resultSha256"] and digest(trace_for(folder,t))==src["traceSha256"],
             "Control no longer matches archived records")
        return {h:tokens for h,_,tokens,_ in assets[q]}
    prefix=index.pop(scope,[])
    need(len(prefix)<=min(2,len(assets[q])),"Unsupported prefix length")
    result={}
    for i,item in enumerate(prefix):
        h,body,tokens,tool=assets[q][i]
        need(tool and item=={"index":i+1,"attempt":scope,"bodySha256":body,"responseIdSha256":h},
             "Drift in reused request or non-tool reply")
        result[h]=tokens
    return result


def reconcile(directory, questions):
    """Verify links, include all restarts, then write aggregate receipts. No scoring."""
    runs = directory/"runs"
    protocol = directory/"protocol.json"
    plan = load_protocol(protocol)
    cohort = plan["lockedCohort"]
    manifest,_ = verify_completed_run(runs,protocol,plan,cohort)
    need(not plan.get("previewOnly"),"A preview cannot be graded")
    if cohort=="confirmation":
        need(plan["selection"]["candidateSha256"]==candidate_hash(manifest), "Different test candidate")
    need(plan["offPeakOnly"] and plan["requireFrozenPlan"] and plan["concurrency"]==WORKERS
         and digest(directory/"questions.jsonl")==plan["questionSha256"]==manifest["questionSha256"]
         and list(questions)==plan["cohorts"][cohort] and
         {k:v for k,v in manifest.items() if k!="startedAt"}==read(directory/"plan.json"), "Unfrozen batch")
    starts = lines(runs/"dispatches.jsonl")
    ends = lines(runs/"requests.jsonl")
    paid = journal(starts,ends,plan)
    gaps=runs/"interrupted.jsonl"
    extras,reserves=interruptions(lines(gaps) if gaps.exists() else [],ends,plan)
    if plan.get("series")=="economy-v1":
        witness=(directory/"send-witness.txt").read_text().splitlines()
        expected=[s+" "+sha256(line).hexdigest() for s in ("dispatches","interrupted")
                  for line in (runs/(s+".jsonl")).read_bytes().splitlines()]
        need(sorted(witness)==sorted(expected),"Missing physical dispatch")
        need(cohort=="confirmation" or (runs/"replayed.jsonl").is_file(),"Missing replay ledger")
    assets,replays=archived_charges(runs,plan)
    archived=[]
    attempts = runs/"attempts"
    need({p.name for p in attempts.iterdir()}=={t["id"] for t in manifest["schedule"]},"Attempt set")
    records,by_trial = [],{}
    for t in manifest["schedule"]:
        tid = t["id"]
        published = path_for(runs,t)
        entries = []
        for folder in sorted((attempts/tid).glob("attempt-*")):
            result = path_for(folder,t)
            live = result.exists() and result.samefile(published)
            if live:
                need(trace_for(folder,t).samefile(trace_for(runs,t)), "Broken published trace link")
            scope=tid+"/"+folder.name
            charges = paid.pop(scope,{})
            if assets and t["condition"]=="A":
                need(not charges and scope not in replays and (live or not result.exists()),
                     "Paid or unpublished control")
                if not live:
                    # Atomic copy stopped before publication. A new directory
                    # can supply the sole published control with no added cost.
                    entries.append(charged_attempt(folder,t,None,False,{}))
                    continue
            historic=historical_portion(t,scope,folder,plan,assets,replays)
            if historic:
                need(not historic.keys()&charges.keys() and (t["condition"]=="C" or (live and not charges)),
                     "Duplicate archive or control payment")
                tokens={k:sum(a[k] for a in historic.values()) for k in FIELDS}
                archived.append({"trial":tid,"requests":len(historic),"cny":price(tokens),**tokens})
                charges={**historic,**charges}
            entries.append(charged_attempt(folder,t,questions[t["queryId"]]["query"],live,charges))
        need(sum(e["published"] for e in entries)==1, "Publication coverage")
        records.extend(entries)
        by_trial[tid] = {"cny":round(fsum(e["cny"] for e in entries),8),
                         "retryCny":round(fsum(e["cny"] for e in entries if not e["published"]),8),
                         "attempts":len(entries)}
    charged = round(fsum(r["estimatedCny"] for r in ends),8)
    credit=round(fsum(r["cny"] for r in archived),8)
    total = round(charged+credit,8)
    need(not paid and not replays and not (runs/".runner-active").exists()
         and total==round(fsum(e["cny"] for e in records),8), "Unmatched spend")
    receipt = {"complete":True,"planSha256":digest(directory/"plan.json"),
               "dispatchSha256":digest(runs/"dispatches.jsonl"), "ledgerSha256":digest(runs/"requests.jsonl"),
               "httpAttempts":len(ends),"cny":total,"exhausted":sum(r["status"]=="budget_exhausted" for r in records),
               "retryCny":round(fsum(t["retryCny"] for t in by_trial.values()),8),
               "attempts":records,"trials":by_trial}
    if plan.get("series") in ("replication-v1","economy-v1"):
        need(reserves.keys()<=by_trial.keys(),"Lost receipt for unrelated trial")
        for k,t in by_trial.items():
            t["upperCny"]=round(t["cny"]+reserves[k],8)
        receipt.update(httpAttempts=len(ends)+len(extras),interruptions=extras,
                       interruptedSha256=digest(gaps) if extras else None,
                       upperCny=round(total+fsum(reserves.values()),8))
    if plan.get("series")=="economy-v1":
        file=runs/"replayed.jsonl"
        receipt.update(reused=archived,reusedCny=credit,newCny=charged,sendSha256=digest(directory/"send-witness.txt"),
                       reusedLogSha256=digest(file) if file.exists() and file.stat().st_size else None,
                       newUpperCny=round(receipt["upperCny"]-credit,8))
    save(directory/"closure.json",receipt)
    return receipt
