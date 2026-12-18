"""Hotel day runner - strengthened version. Practise first, then final run.

Run:
    pip install requests
    set HOTEL_KEY=your_key        (Windows)
    export HOTEL_KEY=your_key     (Mac/Linux)
    python hotel.py

Never commit the key to GitHub.
"""
import os
import re
import sys
import time
import threading
import requests

BASE = "https://ai-interview.azzurrohotels.com/api/hotel/v1"
KEY = os.environ.get("HOTEL_KEY") or "hotel_nxM8vM7CQs5HY1K8Jgj0Cxgx"
if not KEY:
    sys.exit("Set the HOTEL_KEY environment variable first.")
HEAD = {"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"}

RANK = {"single": 1, "double": 2, "family": 3}
_last_call = 0.0
_lock = threading.Lock()
blocked = {}      # room -> hotel_time (HH:MM) when it may be used again
now_hm = ["00:00"]


def api(method, path, **kw):
    """Rate-limited call (max ~4/s) with simple retry."""
    global _last_call
    with _lock:
        return _api(method, path, **kw)


def _api(method, path, **kw):
    global _last_call
    for attempt in range(4):
        wait = 0.26 - (time.time() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.time()
        try:
            r = requests.request(method, BASE + path, headers=HEAD, timeout=15, **kw)
        except requests.RequestException as e:
            print("network error:", e)
            time.sleep(1)
            continue
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(1 + attempt)
            continue
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400:
            log("API ERROR", r.status_code, method, path, data)
            return {"error": data or f"HTTP {r.status_code}", "status_code": r.status_code}
        return data
    return {"error": "request failed after retries"}


def room_key(room):
    """Compare room IDs consistently whether the API returns 202 or '202'."""
    return str(room).strip()


def api_failed(result):
    """Treat HTTP/API rejections as failures, including explicit ok:false replies."""
    return (not isinstance(result, dict) or bool(result.get("error"))
            or result.get("ok") is False)


def room_type(room):
    d = int(room) % 10
    return "single" if d in (1, 2) else "double" if d in (3, 4) else "family"


def floor(room):
    return int(room) // 100


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


# ---------- state ----------
cursor = 0
bookings = {}        # booking_id -> dict
reserved = {}        # booking_id -> room we assigned
cleaning = set()     # rooms being cleaned right now
repairing = set()
repair_queue = []
replied = set()
notices = []
pending_moves = {}  # booking_id -> room that must be vacated for a notice


def refresh_bookings():
    data = api("GET", "/bookings")
    items = data.get("bookings", data if isinstance(data, list) else [])
    for b in items:
        bid = b.get("booking_id")
        if bid is None:
            continue
        bookings.setdefault(bid, {}).update(b)


def comment_prefs(comment):
    """Return (required_floor, preferred_floor_fn) from guest comment."""
    c = (comment or "").lower()
    need_floor = None
    prefer = None
    if re.search(r"wheelchair|step[- ]?free|ground|mobility|cannot climb|can't climb|stairs|elderly|crutch|limited mobility", c):
        need_floor = 1
    if re.search(r"quiet|light sleeper|noise|noisy|away from lift|away from elevator", c):
        prefer = "high"
    if re.search(r"high floor|top floor|view", c):
        prefer = "high"
    if re.search(r"low floor|lower floor|near lift|near elevator", c):
        prefer = "low"
    return need_floor, prefer


def max_floor_from_comment(comment):
    """Recognise explicit requests not to be placed above a stated floor."""
    c = (comment or "").lower()
    patterns = (
        r"(?:nothing|not|no room|don't put me|do not put me)\s+(?:above|higher than|over)\s+(?:the\s+)?(first|second|third|fourth|1st|2nd|3rd|4th|\d)(?:\s+floor)?",
        r"(?:above|higher than|over)\s+(?:the\s+)?(first|second|third|fourth|1st|2nd|3rd|4th|\d)(?:\s+floor)\s+(?:is not okay|isn't okay|please avoid)",
    )
    nums = {"first": 1, "second": 2, "third": 3, "fourth": 4,
            "1st": 1, "2nd": 2, "3rd": 3, "4th": 4}
    for pattern in patterns:
        m = re.search(pattern, c)
        if m:
            raw = m.group(1)
            return nums.get(raw, int(raw) if raw.isdigit() else None)
    return None


def required_room_rank(b):
    """Return the minimum room size required by booking and explicit comments."""
    raw = str(b.get("room_type", "")).lower().strip()
    if "family" in raw:
        rank = 3
    elif "double" in raw or "twin" in raw:
        rank = 2
    elif "single" in raw:
        rank = 1
    else:
        # Unknown values must not silently become a single-room requirement.
        return None

    comment = (b.get("comment") or "").lower()
    asks_bigger = re.search(
        r"bigger bed|larger bed|extra bed|additional guest|joining me|"
        r"sister|brother|child joining|more space|two of us|two people|"
        r"more people|another person|one more guest", comment)
    if asks_bigger:
        rank = min(3, rank + 1)
    return rank


def min_floor_from_comment(comment):
    """Recognise explicit minimum-floor requests such as 'floor 3 or higher'."""
    c = (comment or "").lower()
    words = {"first": 1, "second": 2, "third": 3, "fourth": 4,
             "1st": 1, "2nd": 2, "3rd": 3, "4th": 4}
    patterns = (
        r"floor\s+(first|second|third|fourth|1st|2nd|3rd|4th|[1-4])\s*(?:or\s+higher|or\s+above|\+)" ,
        r"(?:at\s+least|minimum)\s+(?:the\s+)?(first|second|third|fourth|1st|2nd|3rd|4th|[1-4])\s*(?:floor)?",
        r"(?:third|fourth|3rd|4th)\s+floor\s+or\s+higher",
    )
    for i, pattern in enumerate(patterns):
        m = re.search(pattern, c)
        if m:
            raw = m.group(1) if i < 2 else ("third" if "third" in m.group(0) or "3rd" in m.group(0) else "fourth")
            return words.get(raw, int(raw) if raw.isdigit() else None)
    return None


def suitable(room, b):
    """A room must be free-size compliant and honour explicit floor constraints."""
    wanted_rank = required_room_rank(b)
    if wanted_rank is None or RANK[room_type(room)] < wanted_rank:
        return False

    comment = b.get("comment") or ""
    need, _ = comment_prefs(comment)
    if b.get("step_free") or need == 1:
        if floor(room) != 1:
            return False

    min_floor = min_floor_from_comment(comment)
    if min_floor is not None and floor(room) < min_floor:
        return False
    max_floor = max_floor_from_comment(comment)
    if max_floor is not None and floor(room) > max_floor:
        return False
    return True


def pick_room(b, rooms_state, exclude_rooms=None):
    """Choose a currently free, clean, suitable room; smallest sufficient first."""
    exclude_rooms = set(exclude_rooms or ())
    taken = {room_key(x) for x in reserved.values()} | {room_key(x) for x in exclude_rooms}
    cands = []
    for r in rooms_state:
        rn = r["room"]
        if (r.get("occupied_by") or room_key(rn) in taken or room_key(rn) in blocked
                or not r.get("clean") or r.get("cleaner_inside")
                or not suitable(rn, b)):
            continue
        cands.append(r)
    if not cands:
        return None
    _, prefer = comment_prefs(b.get("comment"))
    wanted_rank = required_room_rank(b)
    if wanted_rank is None:
        return None

    def score(r):
        s = (RANK[room_type(r["room"])] - wanted_rank) * 100
        if prefer == "high":
            s -= floor(r["room"])
        elif prefer == "low":
            s += floor(r["room"])
        return s
    return min(cands, key=score)["room"]


def assign_booking(bid, b, rooms_state, reason="assign"):
    """Only record a reservation after the API accepts the assignment."""
    room = pick_room(b, rooms_state)
    if not room:
        log("no clean suitable room available for", bid, "|", reason)
        return False
    result = api("POST", "/assign", json={"booking_id": bid, "room": room})
    if api_failed(result):
        log("assignment failed", bid, room, result)
        return False
    reserved[bid] = room
    b["room"] = room
    log(reason, bid, "->", room, "|", result)
    return True


def assign_all(rooms_state):
    # Prioritise the soonest arrivals instead of letting dictionary order decide.
    def arrival_key(item):
        bid, b = item
        value = hm_to_min(b.get("arrival_time"))
        return value if value is not None else 24 * 60

    for bid, b in sorted(list(bookings.items()), key=arrival_key):
        status = str(b.get("status", "")).lower().replace("-", "_")
        if status in ("cancelled", "checked_out", "departed", "left"):
            reserved.pop(bid, None)
            continue
        if status in ("checked_in", "staying", "in_house"):
            continue
        if bid in reserved:
            # Re-check the reservation against the latest booking details.
            if reserved[bid] and suitable(reserved[bid], b):
                continue
            reserved.pop(bid, None)
        # Do not reserve a room if booking details do not yet identify a room type.
        if not b.get("room_type"):
            continue
        assign_booking(bid, b, rooms_state, "assign")


def clean_rooms(rooms_state):
    busy_rooms = {room_key(x) for x in reserved.values()} | set(blocked)
    dirty = [r for r in rooms_state
             if not r.get("clean") and not r.get("occupied_by")
             and not r.get("cleaner_inside") and room_key(r["room"]) not in {room_key(x) for x in cleaning}]
    # Notice rooms first, then rooms promised to arriving guests.
    dirty.sort(key=lambda r: (0 if room_key(r["room"]) in blocked else
                              1 if room_key(r["room"]) in busy_rooms else 2))
    for r in dirty:
        if len(cleaning) >= 2:
            break
        result = api("POST", "/clean", json={"room": r["room"]})
        if not api_failed(result):
            cleaning.add(r["room"])
            log("clean", r["room"], result)
        else:
            log("clean request failed", r["room"], result)


BROKEN = (r"broken|not working|doesn'?t work|stopped working|leak|no hot water|no water|low water|\bac\b|air.?con|heater|\btv\b|\blights?\b|\block|toilet|shower|fridge|wifi|smell|mould|mold|stuck|\bfix|"
          # Spanish
          r"no funciona|roto|rota|averiad|fuga|gotea|ducha|agua caliente|poca agua|sin agua|aire acondicionado|calefacci|luz|cerradura|inodoro|ba[ñn]o|nevera|frigor|olor|arregl|repar|atascad|"
          # French
          r"ne marche pas|ne fonctionne pas|cass[ée]|panne|fuite|douche|eau chaude|pas d'eau|climatisation|chauffage|serrure|toilettes|r[ée]parer|"
          # German
          r"kaputt|defekt|funktioniert nicht|dusche|warmes wasser|kein wasser|heizung|klimaanlage|schloss|toilette|reparier|"
          # Italian
          r"non funziona|rotto|guasto|doccia|acqua calda|senza acqua|aria condizionata|serratura|riparare|"
          # Portuguese
          r"n[ãa]o funciona|quebrado|chuveiro|[áa]gua quente|sem [áa]gua|ar condicionado|fechadura|conserto|consertar")
DANGER = (r"\bhurt|injur|bleed|\bfell\b|\bfall(s|en|ing)?\b|\bfire\b|smoke|\bgas\b|\bburn|shock|spark|unwell|\bsick\b|\bill\b|ambulance|emergency|unsafe|danger|faint|allerg|chest pain|can'?t breathe|threat|"
          r"fuego|humo|herid|sangr|sangre|ca[ií]|incendio|emergencia|ayuda urgente|mare|desmay|descarga|quemadura|peligro|no puede respirar|dolor en el pecho|ambulancia|"
          r"feu|fum[ée]e|bless[ée]|sang|tomb[ée]|urgence|danger|br[uû]l[ée]|"
          r"feuer|rauch|verletzt|blut|gest[uü]rzt|notfall|gefahr|krankenwagen|"
          r"fuoco|fumo|ferito|sangue|caduto|emergenza|pericolo|ambulanza|"
          r"fogo|fuma[cç]a|ferido|queda|emerg[eê]ncia|perigo")
REFUND = (r"refund|money back|compensat|reimburse|charge back|chargeback|"
          r"reembolso|devoluci[oó]n|devuelv\w+ (mi|el|nuestro) dinero|compensaci[oó]n|"
          r"remboursement|rembours|"
          r"r[uü]ckerstattung|erstattung|geld zur[uü]ck|"
          r"rimborso|"
          r"reembolso|devolu[cç][aã]o|dinheiro de volta")


def classify(text):
    t = (text or "").lower()
    topics = []
    if re.search(BROKEN, t): topics.append("room_problem")
    if re.search(r"noise|noisy|loud|music|party|neighbou?r|shout|yell|scream|bang|next door|talking|snor|ruido|ruidos|m[uú]sica|vecin|bruit|bruyant|l[aä]rm|laut|rumore|rumoroso|barulho|barulhent", t): topics.append("noise")
    if re.search(r"late (arrival|check)|arrive late|arriving late|will be late|after midnight|delayed|running late|be late|get to you|get there|around \d{1,2} ?(pm|am)|after \d{1,2} ?pm|flight|llegar tarde|llegada tarde|llegaremos tarde|llegar[eé] tarde|arriver tard|arriv[ée]e tardive|sp[aä]t anreisen|sp[aä]te anreise|arrivo tardi|chegar tarde|chegada tardia", t): topics.append("late_arrival")
    if re.search(r"early (check|arrival)|arrive early|before check.?in|llegada temprano|llegar temprano|check.?in temprano|entrada temprana|arriver t[oô]t|arriv[ée]e anticip|fr[uü]h anreisen|arrivo presto|chegar cedo|check.?in cedo", t): topics.append("early_checkin")
    if re.search(REFUND, t): topics.append("refund")
    if re.search(r"lost|left behind|forgot|missing (item|bag|phone|wallet)|found my|perd[ií]|olvid[eé]|objeto perdido|dej[eé] |perdu|oubli[ée]|verloren|vergessen|perso|dimenticat|esquec|perdi", t): topics.append("lost_property")
    danger = bool(re.search(DANGER, t))
    if danger: topics.append("safety")
    if "?" in t:
        for sent in re.findall(r"[^.!?]*\?", t):
            if not (re.search(BROKEN, sent) or re.search(REFUND, sent)
                    or re.search(r"noise|early|late|arriv|lost|before check", sent)):
                if "question" not in topics:
                    topics.append("question")
    if not topics: topics.append("question")
    escalate = danger or ("refund" in topics)
    return topics, escalate, bool(re.search(BROKEN, t))


def find_room(bid):
    rs = api("GET", "/rooms")
    rs = rs.get("rooms", rs if isinstance(rs, list) else [])
    for r in rs:
        if r.get("occupied_by") == bid:
            return r.get("room")
    return (bookings.get(bid, {}) or {}).get("room") or reserved.get(bid)


def handle_message(ev):
    d = ev.get("data", {})
    mid, bid, text = d.get("message_id"), d.get("booking_id"), d.get("text", "")
    if mid in replied:
        return
    topics, escalate, broken = classify(text)
    parts = ["Thank you for letting us know."]
    if "refund" in topics:
        parts.append("We have passed your request to our manager, who will contact you. We cannot promise anything until they review it.")
    if "safety" in topics:
        parts.append("Your safety matters most. Our manager has been alerted and staff are on the way.")
    if broken:
        parts.append("We are sending our repair person to your room now.")
    if "noise" in topics:
        parts.append("We will look into the noise straight away.")
    if "late_arrival" in topics:
        parts.append("We will keep your room ready for your late arrival.")
    if "early_checkin" in topics:
        parts.append("We will do our best to have your room ready early and will update you.")
    if "lost_property" in topics:
        parts.append("We will check and let you know as soon as we find it.")
    if topics == ["question"]:
        parts.append("We will get back to you with an answer shortly.")
    if re.search(r"[¿¡ñ]|\b(el|la|los|las|por favor|gracias|habitaci[oó]n|ducha|puede\w*)\b", (text or "").lower()):
        parts.append("Gracias por avisarnos. Enviaremos a alguien a su habitaci\u00f3n lo antes posible.")
    log("MESSAGE", mid, "|", text)
    result = api("POST", "/reply", json={"message_id": mid, "text": " ".join(parts),
                                         "topics": topics, "escalate": escalate})
    if not api_failed(result):
        replied.add(mid)
        log("reply", mid, topics, "escalate" if escalate else "", result)
    else:
        log("reply failed; will retry", mid, result)
    if broken:
        room = find_room(bid)
        log("repair needed for booking", bid, "room", room)
        if room and room_key(room) not in {room_key(x) for x in repair_queue} and room_key(room) not in {room_key(x) for x in repairing}:
            repair_queue.append(room)


def do_repairs():
    if repair_queue and not repairing:
        room = repair_queue.pop(0)
        result = api("POST", "/repair", json={"room": room})
        if not api_failed(result):
            repairing.add(room)
            log("repair", room, result)
        else:
            repair_queue.insert(0, room)
            log("repair request failed; will retry", room, result)


def hm_to_min(x):
    m = re.search(r"(\d{1,2}):(\d{2})", str(x))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def get_rooms():
    rs = api("GET", "/rooms")
    return rs.get("rooms", rs if isinstance(rs, list) else [])


def move_guest(bid, from_room):
    # The booking report is hourly, but refreshing here helps retain room type,
    # step-free and comment requirements when a notice forces a move.
    refresh_bookings()
    rs = get_rooms()
    b = dict(bookings.get(bid, {}) or {"booking_id": bid})
    b.setdefault("room_type", room_type(from_room))
    reserved.pop(bid, None)
    room = pick_room(b, rs, exclude_rooms={from_room})
    if room:
        result = api("POST", "/assign", json={"booking_id": bid, "room": room})
        if not api_failed(result):
            reserved[bid] = room
            b["room"] = room
            bookings[bid] = b
            pending_moves.pop(bid, None)
            log("MOVED guest", bid, from_room, "->", room, "|", result)
            return True
        log("move API rejected", bid, from_room, "->", room, result)
    pending_moves[bid] = from_room
    log("move pending; will retry when a clean suitable room is available", bid, "from", from_room)
    return False


def block_rooms(rooms, until_hm):
    # Store canonical string keys; preserve API room values for API requests.
    for rn in rooms:
        blocked[room_key(rn)] = until_hm
    rs = get_rooms()
    for r in rs:
        if room_key(r["room"]) in blocked and r.get("occupied_by"):
            bid = r["occupied_by"]
            reserved.pop(bid, None)
            pending_moves[bid] = r["room"]
            move_guest(bid, r["room"])
    for bid, rn in list(reserved.items()):
        if room_key(rn) in blocked:
            reserved.pop(bid, None)     # re-plan this arrival
    for rn in rooms:                   # clean right away if empty
        clean_rooms(get_rooms())
    log("BLOCKED rooms", rooms, "until", until_hm)


def handle_notice(text):
    """Auto-handle: 'Rooms X and Y must be empty and clean at HH:MM and stay that way for N hour(s)'."""
    t = text or ""
    rooms = re.findall(r"\b([1-4]0[1-5])\b", t)
    tm = re.search(r"(\d{1,2}:\d{2})", t)
    if rooms and tm and re.search(r"empty|clean|vacant|free", t.lower()):
        start = hm_to_min(tm.group(1))
        hrs = re.search(r"(\d+|one|two|three)\s*hour", t.lower())
        n = {"one": 1, "two": 2, "three": 3}.get(hrs.group(1), None) if hrs else 1
        if n is None:
            n = int(hrs.group(1))
        end = start + 60 * n
        until = "%02d:%02d" % (end // 60, end % 60)
        block_rooms(sorted(set(rooms)), until)
    else:
        log("Notice not understood automatically. Use the console commands below.")


def release_blocks():
    cur = hm_to_min(now_hm[0])
    for rn, until in list(blocked.items()):
        if cur is not None and hm_to_min(until) is not None and cur >= hm_to_min(until):
            blocked.pop(rn, None)
            log("UNBLOCKED", rn)


def console():
    """Type commands while the program runs, e.g.  assign B3731 201 | clean 303 | repair 405 | rooms | block 303 405 18:10"""
    help_txt = "commands: rooms | bookings | assign BOOKING ROOM | clean ROOM | repair ROOM | block ROOM [ROOM..] [until HH:MM] | unblock ROOM"
    print(help_txt, flush=True)
    while True:
        try:
            line = input().strip()
        except EOFError:
            return
        if not line:
            continue
        a = line.split()
        c = a[0].lower()
        try:
            if c == "rooms":
                for r in get_rooms():
                    print(r["room"], "occupied_by=", r.get("occupied_by"), "clean=", r.get("clean"), flush=True)
            elif c == "bookings":
                for k, v in bookings.items():
                    print(k, v.get("room_type"), v.get("status"), v.get("room"), v.get("comment"), flush=True)
            elif c == "assign" and len(a) == 3:
                print(api("POST", "/assign", json={"booking_id": a[1], "room": a[2]}), flush=True)
            elif c == "clean" and len(a) == 2:
                print(api("POST", "/clean", json={"room": a[1]}), flush=True)
            elif c == "repair" and len(a) == 2:
                print(api("POST", "/repair", json={"room": a[1]}), flush=True)
            elif c == "block" and len(a) >= 2:
                until = a[-1] if ":" in a[-1] else "23:59"
                rms = [x for x in a[1:] if x.isdigit()]
                block_rooms(rms, until)
            elif c == "unblock" and len(a) == 2:
                blocked.pop(room_key(a[1]), None)
            else:
                print(help_txt, flush=True)
        except Exception as e:
            print("error:", e, flush=True)


def handle_event(ev):
    t, d = ev.get("type"), ev.get("data", {})
    log("EVENT", t, d)
    if t == "booking.created":
        bid = d.get("booking_id")
        if bid is not None:
            bookings.setdefault(bid, {}).update(d)
    elif t == "booking.changed":
        bid = d.get("booking_id")
        if bid is not None:
            b = bookings.setdefault(bid, {})
            ch = d.get("changes") if isinstance(d.get("changes"), dict) else \
                {k: v for k, v in d.items() if k not in ("booking_id", "changes")}
            b.update(ch)
            old_room = reserved.pop(bid, None)   # re-plan with new details
            log("booking changed", bid, ch, "(was room", old_room, ")")
    elif t == "booking.cancelled":
        reserved.pop(d.get("booking_id"), None)
        bookings.pop(d.get("booking_id"), None)
    elif t == "guest.arrived":
        bid = d.get("booking_id")
        refresh_bookings()
        rs = get_rooms()
        b = bookings.setdefault(bid, {"booking_id": bid})
        current = reserved.get(bid) or b.get("room")
        current_state = next((r for r in rs if str(r.get("room")) == str(current)), None)
        current_ok = bool(current_state and current_state.get("clean")
                          and not current_state.get("cleaner_inside")
                          and (not current_state.get("occupied_by") or current_state.get("occupied_by") == bid)
                          and suitable(current, b) and room_key(current) not in blocked)
        if current_ok:
            reserved[bid] = current
            log("ARRIVED with suitable room", bid, current)
        else:
            if current:
                reserved.pop(bid, None)
            log("ARRIVED; checking suitable room", bid, "previous:", current)
            assign_booking(bid, b, rs, "URGENT assign")


    elif t == "guest.checked_out":
        reserved.pop(d.get("booking_id"), None)
    elif t == "cleaning.finished":
        cleaning.discard(d.get("room"))
    elif t == "repair.finished":
        repairing.discard(d.get("room"))
    elif t == "message.received":
        handle_message(ev)
    elif t == "notice":
        text = d.get("text", "")
        notices.append(text)
        print("\n" + "!" * 70 + "\nNOTICE:\n" + text + "\n" + "!" * 70 + "\n", flush=True)
        handle_notice(text)


def main():
    global cursor
    log("starting")
    threading.Thread(target=console, daemon=True).start()
    refresh_bookings()
    tick = 0
    while True:
        st = api("GET", "/status")
        if st.get("error"):
            log("Waiting: no hotel day running. Start the practice day on the website.")
            time.sleep(3)
            continue
        if st.get("finished") or st.get("done") or st.get("day_finished"):
            log("day finished", st)
            break
        while True:
            ev = api("GET", f"/events?after={cursor}")
            events = ev.get("events", [])
            for e in events:
                handle_event(e)
            nxt = ev.get("next", cursor)
            if not events or nxt == cursor:
                break
            cursor = nxt
        if st.get("hotel_time"):
            now_hm[0] = st.get("hotel_time")
        release_blocks()
        # Retry any notice-driven guest moves as soon as a clean suitable room is available.
        if pending_moves:
            for bid, from_room in list(pending_moves.items()):
                move_guest(bid, from_room)
        tick += 1
        if tick % 10 == 0:
            log("running... hotel_time:", st.get("hotel_time"), "| bookings known:", len(bookings),
                "| reserved:", len(reserved), "| cleaning:", len(cleaning))
        if tick % 5 == 0:
            refresh_bookings()
        rooms_state = api("GET", "/rooms")
        rooms_state = rooms_state.get("rooms", rooms_state if isinstance(rooms_state, list) else [])
        if rooms_state:
            assign_all(rooms_state)
            clean_rooms(rooms_state)
        do_repairs()
        time.sleep(0.5)


if __name__ == "__main__":
    main()
