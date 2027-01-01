"""Free, deterministic billing questions. Never call a model or reserve a hold."""
import re
from decimal import Decimal

import grid_client as grid
import tasia_units as units
from tasia_economy import avatar, catalog

WALLET = "[Tasia Wallet](/api/v1/tasia-wallet/)"
MEDIA = re.compile(r"\b(?:images?|pictures?|photos?|drawings?|edits?|songs?|music|tracks?|audio|"
                   r"obraz\w*|grafik\w*|zdjęci\w*|piosenk\w*|muzyk\w*|utwór|utwory)\b")
TEXT = re.compile(r"\b(?:model\w*|chats?|messages?|tokens?|text|replies|reply|czat\w*|wiadomoś\w*|token\w*)\b")


def incoming(body):
    """Browser turns may send only user_message and no history in messages."""
    if not isinstance(body,dict) or body.get("automation_id") or body.get("assistant_message_id"):
        return None
    msg=body.get("user_message") or body.get("parent_message")
    if not msg:
        messages=body.get("messages")
        if not isinstance(messages,list) or not messages:
            return None
        msg=messages[-1]
    if not isinstance(msg,dict) or msg.get("role")!="user":
        return None
    text=msg.get("content")
    if isinstance(text,list):
        if not all(isinstance(part,dict) and part.get("type") in ("text","input_text")
                   and isinstance(part.get("text"),str) for part in text):
            return None
        text=" ".join(part["text"] for part in text)
    return question(text)


async def local_response(kind,request,body,user,metadata,model):
    """Terminal response: never enter provider, router, tool, or model task execution."""
    from tasia_admin import current
    from open_webui.functions import chat_completion_message_template
    from open_webui.utils.middleware import build_chat_response_context,process_chat_response
    reply=await answer(kind,await current(),user,body["model"],metadata)
    response=chat_completion_message_template(body["model"],reply)
    if not metadata.get("chat_id") or not metadata.get("message_id"):
        return response
    ctx=await build_chat_response_context(request,body,user,model,metadata,None,[])
    return await process_chat_response(response,ctx)


def question(text):
    if not isinstance(text,str) or len(text)>200:
        return None
    s=" ".join(text.lower().replace("’","'").strip(" \t\r\n.?!").split())
    s=re.sub(r"^(?:(?:hey|hi|tasia|please|can you|could you|tell me|show me|proszę|powiedz mi|pokaż mi)[, ]+)+","",s)
    conversion=units.conversion(s)
    if conversion:
        return conversion
    if re.fullmatch(r"is (?:this|it|billing|this billing|tasia) (?:still |really )?(?:live|real|a simulation|in simulation mode|simulated)|is live billing enabled",s):
        return "mode"
    if re.fullmatch(r"how (?:many|much) doritos do i have(?: left| in my wallet)?|ile mam doritos"
                    r"|(?:(?:what(?:'s| is)|check|show|how much is) )?(?:my |the )?(?:current |available )?(?:doritos? )?"
                    r"(?:(?:i-grid|grid|wallet|i\$|account) )*balance(?: in my wallet)?|how much (?:i\$|money|credit) do i have(?: left| in my wallet)?"
                    r"|how much (?:money )?is in my wallet"
                    r"|(?:jakie (?:jest|mam) |sprawdź )?(?:moje )?saldo(?: portfela)?|ile mam (?:i\$|pieniędzy|na koncie)",s):
        return "balance"
    if (re.search(r"\b(?:chats?|messages?|requests?|czat\w*|wiadomoś\w*)\b",s)
            and re.search(r"\b(?:left|remaining|remain|free|zostało|zostalo|pozostało|darmow\w*)\b",s)
            and re.match(r"(?:how many|what(?:'s| is)|my |free |remaining |ile |darmow)",s)):
        return "remaining"
    if not re.match(r"^(?:how much|how many doritos|what(?:'s| is| are) (?:the |your )?(?:cost|prices?|rates?|pricing)|"
                    r"how expensive|price[s]?|cost|pricing|rates?|ile koszt\w*|jaka jest cena|cena|cennik)\b",s):
        return None
    if re.search(r"\b(?:frame|camera|car|salary|worth|earn|weigh|weighs|lyrics|write|explain|compare)\b",s):
        return None
    media,chat=bool(MEDIA.search(s)),bool(TEXT.search(s))
    if media and re.search(r"\b(?:image|song|music) model\b",s):
        chat=False
    if media and not chat:
        return "media"
    if chat and not media:
        return "text"
    if media or re.fullmatch(r"(?:(?:tasia|ai) )?(?:how much(?: (?:does )?(?:it |this |tasia )?costs?)?"
                             r"|what(?:'s| is| are) (?:the |your )?(?:cost|prices?|rates?|pricing)|cost|prices?|pricing|rates?"
                             r"|ile koszt\w*(?: to)?|cena|cennik)",s):
        return "both"
    return None


async def notify(metadata,message):
    from open_webui.socket.main import get_event_emitter
    emit=await get_event_emitter(metadata,update_db=False)
    await emit({"type":"notification","data":{"type":"info","content":message}})


def money(currency,value):
    whole,_,fraction=format(Decimal(value),"f").partition(".")
    return grid.amount(currency,f"{whole}.{fraction.rstrip('0').ljust(2,'0')}")


async def answer(kind,v,user,model_id,metadata):
    """Only trusted identity supplies the wallet ID. Never echo a balance in history."""
    try:
        identity=user.model_dump()
        if v.engine!="grid" or not v.require_uuid_subject or identity.get("role") not in ("admin","user"):
            return "Grid pricing is unavailable."
        if isinstance(kind,tuple):
            if grid.currency_label(v.currency)!="Doritos":
                return "Dorito denominations are unavailable for this currency."
            if kind[0]=="convert":
                return f"**{kind[1]} = {kind[2]}**"
            rows=units.catalog()
            return " = ".join(units.display(rows[-1]["value"],r) for r in reversed(rows))
        if v.mode!="live":
            return f"Real billing is off. See {WALLET} for current settings."
        if kind=="mode":
            grid.authorize(v)
            return (f"**Billing is live.** Paid requests deduct {grid.currency_label(v.currency)} from your wallet "
                    f"after you opt in. This lookup is free. {WALLET}")
        if kind in ("balance","remaining"):
            if (not metadata or metadata.get("user_id")!=identity.get("id")
                    or not metadata.get("chat_id") or metadata["chat_id"].startswith("channel:")):
                return f"Check your private account in {WALLET}."
            try:
                uid=avatar(v,identity)
            except (TypeError,ValueError,AttributeError):
                return "Sign in with your linked I-Grid account to check your wallet or free chats."
            if kind=="balance" and not (metadata.get("session_id") and metadata.get("message_id")):
                return f"View your private balance in {WALLET}."
            snapshot=await grid.gateway(v,"overview",avatar=uid)
            if kind=="balance":
                balance=int(snapshot["balance"])
                alt=units.equivalent(balance,units.catalog()) if grid.currency_label(v.currency)=="Doritos" else ""
                await notify(metadata,"Available I-Grid balance: "+grid.amount(v.currency,format(balance,","))+
                             (f" ({alt})" if alt else ""))
                return f"Your balance is shown privately, not saved in this chat. {WALLET}"
            if not grid.chat_plan(v) or snapshot.get("chat_plan")!=grid.chat_plan(v):
                return f"Check your current allowance in {WALLET}."
            left=max(0,grid.FREE_CHATS-snapshot["completed_today"]-snapshot["pending_today"])
            return (f"You have **{left} of {grid.FREE_CHATS} free chats** available. "
                    "In-progress chats already count. Resets at 00:00 UTC.")

        parts=[]
        if kind in ("text","both"):
            if grid.chat_plan(v):
                parts.append(f"**{grid.FREE_CHATS} free managed chats per day** (reset 00:00 UTC). "
                             "Paid overages require opt-in.")
            model=catalog(v.models_json).get(model_id.removeprefix("tasia_economy.")) if model_id.startswith("tasia_economy.") else None
            if model and grid.allowed(model,*(await grid.membership(v,identity))[1:]):
                parts.append(f"`{model.id}` per 1,000 tokens: **{money(v.currency,model.input)} input**, "
                             f"**{money(v.currency,model.output)} output**.")
            else:
                parts.append("No verified managed text rate for this chat. Select a Tasia model to see its rates.")
        if kind in ("media","both"):
            rate=grid.media_rate(v)
            if rate:
                price=money(v.currency,Decimal(grid.MEDIA_TOKENS*rate)/grid.UNIT)
                alt=units.equivalent(Decimal(grid.MEDIA_TOKENS*rate)/grid.UNIT,units.catalog()) if grid.currency_label(v.currency)=="Doritos" else ""
                if alt:
                    price+=f" ({alt})"
                parts.append(f"**{price} per completed image, edit or song** ({grid.MEDIA_TOKENS:,} output units each). "
                             "Separate media opt-in required; free chats don’t cover media.")
            else:
                parts.append("Paid media is disabled.")
        parts.append(f"Base rates before benefits. This lookup is free. {WALLET}")
        return "\n\n".join(parts)
    except Exception:
        return f"I couldn’t verify that right now. This lookup was free. Try {WALLET}."
