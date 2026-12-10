import re
from hashlib import sha256

from .engine import evaluate
from .snapshot import Skills,feature_key,number


REF=re.compile(r"[a-zA-Z0-9_-]{1,50}")


def ingest(payload,records,policy):
    name=payload.get("actor")
    if not isinstance(name,str) or not REF.fullmatch(name):
        raise ValueError("valid learner identity required")
    serial=number(payload.get("serial"),"feature serial",1,1000000)
    key=feature_key(name)
    prior=max((row["serial"] for row in records if row.get("kind")=="features" and row.get("actor")==name),default=0)
    if serial<=prior:
        raise ValueError("ignore old feature records; source serial is not current")
    raw={**payload,"id":key,"kind":"features"}
    try:
        parsed=Skills.parse(raw,policy)
        state=f"v{parsed.version}"
    except ValueError:
        state="fallback_required"
    return {"changes":[raw],"response":{"actor":name,"serial":serial,"state":state}}


def apply(command,payload,records,policy,context):
    if command=="ingest_skill_features":
        return ingest(payload,records,policy)
    if command!="enroll_practice":
        raise ValueError("unknown teaching operation")
    ref=payload.get("ref")
    query=payload.get("query")
    selection=payload.get("course")
    if not isinstance(ref,str) or not REF.fullmatch(ref) or not isinstance(query,dict):
        raise ValueError("enrollment reference and recommendation query required")
    identity=sha256((context["actor"]+"\0"+ref).encode()).hexdigest()[:35]
    key="enroll-"+identity
    prior=next((row for row in records if row["id"]==key),None)
    if prior:
        if (query,selection)!=(prior["query"],prior["course"]):
            raise ValueError("that reference belongs to another enrollment")
        return {"response":{"id":key,"course":selection,"replay":True}}
    if not any(row["id"]==selection for row in evaluate(query,records,policy,context)["items"]):
        raise ValueError("course no longer meets current qualification or seating requirements")
    course=next(row for row in records if row["id"]==selection)
    enrolled={"id":key,"kind":"enrollment","actor":context["actor"],"course":selection,"query":query,"generation":context["generation"]}
    return {"changes":[{**course,"seats":course["seats"]-1},enrolled],"response":{"id":key,"course":selection}}
