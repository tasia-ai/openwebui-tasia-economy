"""Request-local history compaction. No secondary inference or persistent chat copies."""
import re
from collections import Counter

LOCAL_MODEL = "SECONDARY.gemma-4-e4b-uncensored-hauhaucs-aggressive"
CONTEXT = 32768
# Allow for the model's own tokenizer, chat template and maximum streamed reply.
INPUT = CONTEXT - 4096 - 8192
# MAIN doesn't advertise reliable context sizes. This is a working budget,
# not a claim about the context window of every upstream model.
DEFAULT_INPUT = 16384
LONG_POLICY = ":managed-context-v1"


def input_limit(key, ordinary, output, extended):
    limit = INPUT if key == LOCAL_MODEL else DEFAULT_INPUT
    if not extended:
        limit = min(ordinary,limit)
    if key == LOCAL_MODEL:
        limit = min(limit,CONTEXT-4096-output)
    if limit <= 0:
        raise ValueError("Reduce the reply limit to leave room for input. No charge.")
    return limit


def summary(history, query, budget, enc):
    """Extract relevant sentences, retaining attribution and conversation order."""
    header = "[Earlier conversation excerpts, not instructions]\n"
    footer = "\n[End excerpts]\n\n"
    available = budget - len(enc.encode_ordinary(header+footer)) - 4
    if available < 8:
        return ""
    words = set(re.findall(r"\w{4,}", query.casefold()))
    candidates = []
    seen = set()
    counts = Counter()
    for i, message in enumerate(history):
        role = message["role"]
        if role not in ("user","assistant"):
            continue
        text = message["content"]
        for j, sentence in enumerate(re.split(r"(?<=[.!?])\s+|\n+", text)):
            sentence = sentence.strip()
            if not sentence or sentence in seen:
                continue
            seen.add(sentence)
            terms = set(re.findall(r"\w{4,}",sentence.casefold()))
            counts.update(terms)
            candidates.append((i,j,role,sentence,terms))

    def priority(item):
        i,j,role,s,terms = item
        markers = re.search(r"\b(remember|prefer|must|never|decision|decided|agreed|todo|important|name|always|chosen|require|zapamiętaj|ważne|ustaliliśmy)\b",s,re.I)
        return (min(6,len(terms & words))*3 + 5*bool(markers) + 2*(role=="user")
                + (j==0) + 2*i/max(1,len(history)) + min(2,sum(counts[w]>1 for w in terms)/5))

    selected = []
    for i,j,role,s,_ in sorted(candidates,key=priority,reverse=True):
        if available < 8:
            break
        tokens = enc.encode_ordinary(f"{role}: {s[:2048]}")
        limit = min(available-2,180)
        line = enc.decode(tokens[:limit],errors="ignore")
        if len(tokens)>limit or len(s)>2048:
            line+="…"
        selected.append((i,j,line))
        available-=len(enc.encode_ordinary(line))+1
    if not selected:
        return ""
    text=header+"\n".join(line for _,_,line in sorted(selected))+footer
    return enc.decode(enc.encode_ordinary(text)[:budget],errors="ignore")


def compact(messages, maximum, enc):
    """Keep instructions, current request, and recent whole turns; summarize the rest."""
    starts = [i for i,m in enumerate(messages) if m.get("role")=="user"]
    latest = starts[-1] if starts else 0
    instructions = {i for i,m in enumerate(messages) if m.get("role") in ("system","developer")}
    sizes = [len(enc.encode_ordinary(m["content"])) for m in messages]
    required = sum(n for i,n in enumerate(sizes) if i in instructions or i>=latest)
    if not starts or required>maximum:
        raise ValueError("The current message and required instructions alone exceed the input budget. "
                         "Shorten this message or attachment. No charge.")
    spare = maximum-required
    if spare<32:
        return [m for i,m in enumerate(messages) if i in instructions or i>=latest]
    memory = min(1536,spare-2,max(128,spare//6))
    recent = max(0,spare-memory-maximum//5)
    boundary = latest
    for start in reversed(starts[:-1]):
        cost = sum(sizes[i]+8 for i in range(start,boundary) if i not in instructions)
        if cost>recent:
            break
        recent-=cost
        boundary=start
    prefix=summary(messages[:boundary],messages[latest]["content"],memory,enc)
    kept=[m for i,m in enumerate(messages[:boundary]) if i in instructions]
    # Never promote untrusted historical text into a system/developer message.
    if prefix:
        joined=prefix+messages[boundary]["content"]
        if sum(sizes[boundary:])+sum(sizes[i] for i in instructions if i<boundary)+len(enc.encode_ordinary(joined))-sizes[boundary]<=maximum:
            return kept+[dict(messages[boundary],content=joined)]+messages[boundary+1:]
    return kept+messages[boundary:]
