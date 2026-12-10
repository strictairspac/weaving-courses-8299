from dataclasses import dataclass
from hashlib import sha256


def number(value,field,low,high):
    if type(value) is not int or not low<=value<=high:
        raise ValueError(f"invalid {field}")
    return value


def feature_key(actor):
    return "skill-"+sha256(actor.encode()).hexdigest()[:35]


@dataclass(frozen=True)
class Skills:
    version:int
    observed:int
    minutes:int
    levels:dict
    focus:dict

    @classmethod
    def parse(cls,row,policy):
        version=number(row.get("version"),"schema version",1,2)
        day=number(row.get("observed"),"feature day",1,3660)
        if version==1:
            minutes=number(row.get("minutes"),"practice minutes",0,100000)
            levels=row.get("level_by_machine")
            notes=row.get("focus")
        else:
            events=row.get("practice_seconds")
            if not isinstance(events,list) or len(events)>1000:
                raise ValueError("verified practice segments must be an array")
            seen={}
            for item in events:
                if not isinstance(item,dict) or not isinstance(item.get("id"),str):
                    raise ValueError("practice segment requires unique id")
                seconds=number(item.get("seconds"),"practice seconds",1,7200)
                if item["id"] in seen and seen[item["id"]]!=seconds:
                    raise ValueError("duplicate practical segment differs in duration")
                seen[item["id"]]=seconds
            minutes=sum(seen.values())//60
            levels=row.get("permissions")
            notes=row.get("practice_needs")
        if not isinstance(levels,dict) or not set(levels)<=set(policy["machines"]) or not isinstance(notes,dict):
            raise ValueError("qualification matrices missing or invalid")
        return cls(version,day,minutes,{name:number(value,"qualification",0,3) for name,value in levels.items()},
                   {name:number(value,"practice priority",0,9) for name,value in notes.items()})


def load(rows,actor,day,policy):
    matches=[row for row in rows if row.get("kind")=="features" and row.get("actor")==actor and type(row.get("serial")) is int]
    if not matches:
        return None,"missing"
    newest=max(matches,key=lambda row:(row["serial"],row["id"]))
    try:
        current=Skills.parse(newest,policy)
    except ValueError:
        return None,"schema_unreadable"
    if not 0<=day-current.observed<=policy["fresh_days"]:
        return None,"out_of_date"
    return current,"verified"
