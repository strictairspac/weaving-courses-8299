from collections import Counter

from .snapshot import load,number


def evaluate(query,records,policy,context):
    machine=query.get("machine")
    if machine not in policy["machines"]:
        raise ValueError("unknown loom model")
    when=number(query.get("day"),"work day",1,3660)
    available=number(query.get("available_minutes"),"shift minutes",1,120)
    features,status=load(records,context["actor"],when,policy)
    level=features.levels.get(machine,0) if features else 0
    practice=features.minutes if features else 0
    deferrals=Counter()
    items=[]
    for row in records:
        if row.get("kind")!="course" or row.get("machine")!=machine or row.get("state")!="open":
            continue
        try:
            minutes=number(row.get("minutes"),"course extent",1,120)
            minimum=number(row.get("min_practice"),"minimum practice",0,100000)
            need=number(row.get("level"),"course level",0,3)
            seats=number(row.get("seats"),"remaining seats",0,100000)
        except ValueError:
            deferrals["course_data"]+=1
            continue
        if not seats or minutes>available:
            deferrals["operational_capacity"]+=1
            continue
        if level<need or practice<minimum:
            deferrals["qualification"]+=1
            continue
        score=policy["tiers"][need]+(features.focus.get(row["skill"],0) if features else policy["warmup_score"])
        items.append({"id":row["id"],"minutes":minutes,"score":score,"evidence_level":level,
                      "verified_minutes":practice,"open_seats":seats})
    items.sort(key=lambda row:(-row["score"],row["minutes"],row["id"]))
    return {"items":items[:8],"feature_state":status,"feature_format":features.version if features else None,
            "deferrals":dict(deferrals)}
