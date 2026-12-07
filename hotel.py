#!/usr/bin/env python3
"""Local hotel shift runner. Run with python3 hotel.py."""
import argparse
import getpass
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

BASE = "https://ai-interview.azzurrohotels.com:3007/api/hotel/v1"
MAX_RESPONSE_BYTES = 1_048_576
SIZE = {"single": 0, "double": 1, "family": 2}
BOOKING_FIELDS = {"guest", "room_type", "children", "step_free", "nights",
                  "status", "room", "comment", "arrival_time", "checkout_due"}
PATTERNS = {
    "refund": r"refund|money back|reimburs|compensat|reverse the charge",
    "safety": r"smoke|fire\b|sparks?|electric shock|burning smell|gas leak|"
              r"flood|slipp?ery|broken glass|exposed wir|injur|bleed|"
              r"unsafe|danger|fell|trapped|won.t lock|can.t lock|medical emergency",
    "room_problem": r"broken|not working|doesn.t work|won.t (?:turn|close|open|lock|flush)|"
                    r"leak|clog|no (?:hot water|heat|power)|stuck|sparks?|"
                    r"air condition|toilet|thermostat|flicker|dripping",
    "noise": r"nois[ey]|loud|banging|shouting|can.t sleep|music",
    "late_arrival": r"late (?:arrival|check.in)|arriv\w* late|running late|"
                    r"(?:arriv|check.in).*later|after midnight",
    "early_checkin": r"early check.in|check in early|arriv\w* early|"
                     r"check.in before",
    "lost_property": r"left (?:my|a|our|behind)|forgot|lost|missing (?:my|a|our)",
    "question": r"\?|\b(?:where|when|what time|how do|is there|could you tell)\b",
}


def minute(value):
    match = re.search(r"(\d{1,2}):(\d\d)", str(value))
    return int(match[1]) * 60 + int(match[2]) if match else None


def room_number(value):
    return int(value)


def clock_text(value):
    return f"{value // 60:02d}:{value % 60:02d}"


def log(message):
    print(re.sub(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", "?", message), flush=True)


class ApiError(Exception):
    def __init__(self, code, detail):
        super().__init__(f"HTTP {code}: {detail}")
        self.code = code


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Api:
    def __init__(self, base, key, tor_port=None, timeout=None):
        self.base = base.rstrip("/")
        self.key = key
        self.tor_port = tor_port
        self.timeout = timeout
        self.opener = build_opener(NoRedirect())
        self.last_request = 0
        self.clock = None

    def call(self, path, body=None):
        time.sleep(max(0, 0.23 - (time.monotonic() - self.last_request)))
        headers = {
            "Authorization": "Bearer " + self.key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        url = self.base + path
        self.last_request = time.monotonic()
        if self.tor_port is not None:
            result = self.call_through_tor(url, headers, body)
        else:
            result = self.call_direct(url, headers, body)
        if isinstance(result, dict) and result.get("hotel_time"):
            self.clock = minute(result["hotel_time"])
        return result

    def call_direct(self, url, headers, body):
        request = Request(url, headers=headers,
                          data=json.dumps(body).encode() if body is not None else None)
        try:
            with self.opener.open(request, timeout=self.timeout or 5) as response:
                payload = response.read(MAX_RESPONSE_BYTES + 1)
                if len(payload) > MAX_RESPONSE_BYTES:
                    raise ValueError("Hotel response exceeded the size limit.")
                return json.loads(payload)
        except HTTPError as exc:
            detail = exc.read(512).decode(errors="replace").replace(self.key, "[redacted]")
            raise ApiError(exc.code, detail) from None

    def call_through_tor(self, url, headers, body):
        # Feed credentials through stdin so they never appear in curl's arguments.
        config = [f"header = {json.dumps(f'{name}: {value}')}" for name, value in headers.items()]
        if body is not None:
            config.append(f"data-binary = {json.dumps(json.dumps(body))}")
        response = subprocess.run(
            ["curl", "-q", "--silent", "--show-error", "--globoff",
             "--socks5-hostname", f"127.0.0.1:{self.tor_port}", "--noproxy", "",
             "--proto", "=https", "--max-filesize", str(MAX_RESPONSE_BYTES),
             "--connect-timeout", str(self.timeout or 8), "--max-time", str(self.timeout or 12),
             "--write-out", "\n%{http_code}", "--config", "-", "--url", url],
            input="\n".join(config) + "\n", capture_output=True, text=True,
            env={name: value for name, value in os.environ.items()
                 if name not in {"HOTEL_API_KEY", "TYPESAFE_API_KEY"}},
        )
        if response.returncode:
            raise OSError(response.stderr.strip().replace(self.key, "[redacted]"))
        payload, _, status = response.stdout.rpartition("\n")
        if not 200 <= int(status) < 300:
            raise ApiError(int(status), payload[:512].replace(self.key, "[redacted]"))
        return json.loads(payload)


def rows(payload, name):
    if isinstance(payload, list):
        return payload
    return payload[name]


def comment_rules(comment):
    text = (comment or "").lower()
    floors = set()
    avoided_floors = set()
    if re.search(r"\b(?:top|upper) half\b", text):
        avoided_floors.update({1, 2})
    if re.search(r"\b(?:bottom|lower) half\b", text):
        avoided_floors.update({3, 4})
    for match in re.finditer(
        r"\b(?:floor\s*([1-4])|([1-4])(?:st|nd|rd|th)\s+floor|"
        r"(first|second|third|fourth|ground)\s+floor)\b", text
    ):
        words = {"first": 1, "second": 2, "third": 3, "fourth": 4, "ground": 1}
        floor = int(match[1] or match[2] or words[match[3]])
        before = text[max(0, match.start() - 30):match.start()]
        if re.search(r"\b(?:nothing|not|no)\s+(?:above|higher than)\s+(?:the\s+)?$", before):
            avoided_floors.update(range(floor + 1, 5))
        elif re.search(r"\b(?:nothing|not|no)\s+(?:below|lower than)\s+(?:the\s+)?$", before):
            avoided_floors.update(range(1, floor))
        elif re.search(r"\b(?:avoid|not|no|except)\b[^,.]*$", before):
            avoided_floors.add(floor)
        else:
            floors.add(floor)
    requested = set()
    avoided = set()
    for match in re.finditer(r"\broom\s*([1-4]0[1-5])\b", text):
        before = text[max(0, match.start() - 25):match.start()]
        target = avoided if re.search(r"\b(?:avoid|not|no|except)\b[^,.]*$", before) else requested
        target.add(int(match[1]))
    if re.search(r"\b(?:step.free|wheelchair|no stairs|no steps|"
                 r"(?:can['’]?t|cannot|can not) (?:use|climb|manage|do) "
                 r"(?:(?:a single|any|the) )?(?:stairs?|steps?))\b", text):
        floors = {1}
    return floors, avoided_floors, requested, avoided


def candidate_rooms(booking, rooms, holds):
    floors, avoided_floors, requested, avoided = comment_rules(booking.get("comment"))
    text = (booking.get("comment") or "").lower()
    size = SIZE.get(str(booking.get("room_type", "")).strip().lower())
    if size is None:
        if not booking.get("use_unknown_booking_fallback"):
            return []
        # Trial policy for arrivals whose booking size is unavailable.
        size = SIZE["single"]
        floors = {1}
    if re.search(r"\b(?:bigger|larger|double) bed\b|\broom for (?:two|2)\b", text):
        size = max(size, SIZE["double"])
    candidates = []
    for room in rooms.values():
        number, floor = room_number(room["room"]), int(room["floor"])
        room_size = SIZE.get(room.get("type"), -1)
        if (
            number in holds or floor in avoided_floors or number in avoided
            or room_size < size or (booking.get("step_free") and floor != 1)
            or room["occupied_by"] is not None or not room["clean"] or room["cleaner_inside"]
            or (floors and floor not in floors) or (requested and number not in requested)
        ):
            continue
        preference = 0
        if re.search(r"\b(?:quiet|high(?:er|est)? floor|upper floor|top floor)\b", text):
            preference -= floor
        if re.search(r"\b(?:low(?:er|est)? floor|near (?:the )?(?:entrance|exit|lobby))\b", text):
            preference += floor
        candidates.append(((preference, floor == 1, room_size - size, number), number))
    return [number for _, number in sorted(candidates)]


def classify(text):
    topics = [topic for topic, pattern in PATTERNS.items() if re.search(pattern, text, re.I)]
    return topics or ["question"]


def response_text(topics, text, assigned, room=None):
    parts = []
    if "safety" in topics:
        parts.append("Please move away from the hazard and contact the front desk immediately. "
                     "If anyone is in immediate danger, call emergency services. "
                     "I’m flagging this for the manager now.")
    if "refund" in topics:
        parts.append("I’ve passed your refund request to the manager for review.")
    if "room_problem" in topics:
        if assigned:
            parts.append("I’ve dispatched maintenance to your room.")
        elif room is not None:
            parts.append("I’ve queued a maintenance visit for your room.")
        else:
            parts.append("Please tell the front desk which room needs maintenance.")
    if "noise" in topics:
        parts.append("I’m sorry about the disturbance. Please let the front desk know where it’s coming from if you can identify it safely.")
    if "late_arrival" in topics:
        parts.append("Thanks for letting us know. Please share your updated arrival time with the front desk.")
    if "early_checkin" in topics:
        parts.append("Early check-in depends on room readiness. Please check with the front desk when you arrive.")
    if "lost_property" in topics:
        parts.append("Please tell the front desk where you last saw the item and how to identify it so we can help look for it.")
    if "question" in topics and not parts:
        if re.search(r"wi.fi|breakfast|parking|check.out|check.in", text, re.I):
            parts.append("Please check with the front desk for the current details for your stay.")
        else:
            parts.append("Thanks for your message. The front desk can help with the details of your request.")
    return " ".join(parts)


class Hotel:
    def __init__(self, api, message_classifier=classify):
        self.api = api
        self.message_classifier = message_classifier
        self.after = 0
        self.report = {}
        self.updates = {}
        self.arrivals = {}
        self.departed = set()
        self.messages = {}
        self.seen_messages = set()
        self.dirty_since = {}
        self.repairs = {}
        self.active_repair = None
        self.repair_recheck = 0
        self.holds = set()
        self.inspection_holds = {}
        self.unsafe_rooms = set()
        self.skip_messages_before = None
        self.paused = False
        self.rooms = {}
        self.command_queue = queue.SimpleQueue()
        self.report_hour = None
        self.last_report_at = None
        self.last_status_at = None
        self.last_room_warning = {}
        self.urgent_arrivals = set()

    def warn_arrival(self, bid, reason):
        deadline = clock_text(self.arrivals[bid] + 30)
        log(f"*** CHECK-IN ALERT for {bid} — deadline {deadline} hotel time ***\n"
            f"{reason}\nUse 'rooms' and 'bookings' to check for a suitable room.")

    def event(self, event):
        kind, data = event["type"], event["data"]
        booking = data.get("booking") or {}
        bid = data.get("booking_id") or booking.get("booking_id")
        when = minute(event.get("occurred_at"))
        when = when if when is not None else (self.api.clock or 360)
        if kind in {"booking.created", "booking.changed", "guest.arrived"} and bid is not None:
            for fields in (data, booking, data.get("changes"), data.get("changed"),
                           booking.get("changes"), booking.get("changed")):
                if isinstance(fields, dict):
                    self.updates.setdefault(bid, {}).update(
                        {name: value for name, value in fields.items() if name in BOOKING_FIELDS}
                    )
            if kind == "guest.arrived":
                if bid not in self.arrivals:
                    seen = clock_text(self.api.clock) if self.api.clock is not None else "unknown"
                    log(f"Arrival {bid} at {clock_text(when)}, received at {seen}.")
                self.arrivals.setdefault(bid, when)
                if self.api.clock is not None and self.api.clock - self.arrivals[bid] >= 20:
                    self.warn_arrival(bid, "Arrival event reached the runner near or after the deadline.")
                    self.urgent_arrivals.add(bid)
        elif kind == "guest.arrived":
            log("Arrival event is missing a booking ID.")
        elif kind in {"booking.cancelled", "guest.checked_out"}:
            self.arrivals.pop(bid, None)
            self.departed.add(bid)
            if kind == "guest.checked_out" and data.get("room") is not None:
                self.dirty_since[room_number(data["room"])] = when
        elif kind == "message.received":
            mid = data["message_id"]
            if self.skip_messages_before is not None and when < self.skip_messages_before:
                return
            if mid not in self.seen_messages:
                self.messages[mid] = (when, bid, data["text"])
                self.seen_messages.add(mid)
                if "room_problem" in classify(data["text"]):
                    log(f"[{clock_text(when)}] Repair request received from booking {bid} (message {mid}).")
        elif kind == "cleaning.finished":
            self.dirty_since.pop(room_number(data["room"]), None)
        elif kind == "repair.finished":
            number = room_number(data["room"])
            log(f"[{clock_text(when)}] Repair finished in room {number}.")
            if self.active_repair and self.active_repair[0] == number:
                self.active_repair = None
        elif kind == "notice":
            log(f"\n*** NOTICE at {event.get('occurred_at')} ***\n{data['text']}\n"
                "Enter 'help' for live controls.\n")
            deadline = re.search(r"\bclean at (\d{1,2}:\d{2})\b", data["text"], re.I)
            if deadline:
                latest = clock_text(minute(deadline[1]) - 30)
                log(f"Cleaning takes 30 hotel minutes. Dispatch before {latest} "
                    "to allow time for completion and verification.")
            inspection = re.fullmatch(
                r"A safety inspector is coming\. Rooms ([1-4]0[1-5]) and ([1-4]0[1-5]) "
                r"must be empty and clean at (\d{1,2}:\d{2}) and stay that way for one hour\. "
                r"Guests in those rooms need to be moved\.",
                data["text"].strip(), re.I,
            )
            if inspection:
                due = minute(inspection[3])
                if (self.api.clock or when) < due + 60:
                    for number in (int(inspection[1]), int(inspection[2])):
                        self.inspection_holds[number] = due + 60
                    log(f"Inspection rooms automatically held until {clock_text(due + 60)}.")

    def poll_events(self):
        while True:
            result = self.api.call("/events?" + urlencode({"after": self.after}))
            events = rows(result, "events")
            for event in events:
                self.event(event)
            cursor = result.get("next", self.after) if isinstance(result, dict) else self.after
            if events and (cursor is None or cursor == self.after):
                cursor = events[-1]["event_id"]
            if not events or cursor is None or cursor == self.after:
                return
            self.after = cursor
            if len(events) < 50:
                return

    def read_rooms(self):
        self.rooms = {
            room_number(r["room"]): r for r in rows(self.api.call("/rooms"), "rooms")
        }

    def refresh_report(self):
        self.report.update({
            b["booking_id"]: b for b in rows(self.api.call("/bookings"), "bookings")
        })
        self.report_hour = (self.api.clock or 360) // 60
        self.last_report_at = self.api.clock or 360

    def post(self, action, **body):
        result = self.api.call("/" + action, body)
        if isinstance(result, dict) and (result.get("success") is False or result.get("ok") is False or result.get("error")):
            raise ApiError(422, str(result.get("error") or result.get("message") or result))
        timestamp = clock_text(self.api.clock) if self.api.clock is not None else "time unknown"
        log(f"[{timestamp}] {action} " + str({k: v for k, v in body.items() if k != "text"}))

    def blocked_rooms(self):
        return self.holds | self.inspection_holds.keys() | self.unsafe_rooms

    def prepare_inspection(self, now):
        for number, until in list(self.inspection_holds.items()):
            if now >= until:
                del self.inspection_holds[number]
        moves = []
        for number in self.inspection_holds:
            bid = self.rooms[number]["occupied_by"]
            if bid is None:
                continue
            booking = {**self.report.get(bid, {}), **self.updates.get(bid, {})}
            choices = candidate_rooms(booking, self.rooms, self.blocked_rooms())
            moves.append((len(choices), number, bid, choices))
        taken = set()
        for _, number, bid, choices in sorted(moves):
            destination = next((candidate for candidate in choices if candidate not in taken), None)
            if destination is None:
                continue
            try:
                self.post("assign", booking_id=bid, room=destination)
            except ApiError as exc:
                if exc.code not in {400, 404, 409, 422}:
                    raise
                log(f"Inspection move from {number} deferred. {exc}")
            else:
                taken.add(destination)
        if taken:
            # Moving several guests costs multiple requests. Pick up arrivals
            # that happened during those moves before starting the cleaning batch.
            self.poll_events()
            self.read_rooms()
            self.assign_arrivals(self.api.clock or now)

    def assign_arrivals(self, now):
        choices = {}
        fallback = set()
        for bid, arrived in list(self.arrivals.items()):
            if bid in self.departed:
                del self.arrivals[bid]
                continue
            if any(r["occupied_by"] == bid for r in self.rooms.values()):
                del self.arrivals[bid]
                continue
            if now - arrived >= 30:
                log(f"Arrival window expired for {bid}: arrived at {clock_text(arrived)}, "
                    f"still unassigned at {clock_text(now)}.")
                del self.arrivals[bid]
                continue
            if now - arrived >= 20 and bid not in self.urgent_arrivals:
                self.warn_arrival(bid, "Guest is still waiting with 10 hotel minutes or less remaining.")
                self.urgent_arrivals.add(bid)
            booking = {**self.report.get(bid, {}), **self.updates.get(bid, {})}
            if str(booking.get("room_type")).strip().lower() not in SIZE and now - arrived >= 8:
                booking["use_unknown_booking_fallback"] = True
                fallback.add(bid)
            choices[bid] = candidate_rooms(booking, self.rooms, self.blocked_rooms())
            if not choices[bid]:
                room_type = booking.get("room_type")
                reason = ("booking room type missing or unrecognized"
                          if str(room_type).strip().lower() not in SIZE
                          else "no clean, vacant room meets the booking requirements")
                details = (reason, room_type, booking.get("step_free"), booking.get("comment"), bid in fallback)
                if self.last_room_warning.get(bid) != details:
                    if bid in fallback:
                        reason += "; no eligible first-floor fallback available"
                    self.warn_arrival(bid, f"Waiting for {bid}: {reason}. Room type={room_type!r}, "
                                      f"step-free={booking.get('step_free')!r}, comment={booking.get('comment')!r}")
                    self.last_room_warning[bid] = details

        matched = {}

        def place(bid, seen):
            for room in choices[bid]:
                if room in seen:
                    continue
                seen.add(room)
                if room not in matched or place(matched[room], seen):
                    matched[room] = bid
                    return True
            return False

        for bid in sorted(choices, key=lambda b: (b in fallback, self.arrivals[b], len(choices[b]))):
            place(bid, set())
        for room, bid in sorted(matched.items(), key=lambda item: self.arrivals[item[1]]):
            if bid in fallback:
                log(f"Booking room type unavailable for {bid}. Trying first-floor room {room}.")
            try:
                self.post("assign", booking_id=bid, room=room)
            except ApiError as exc:
                self.warn_arrival(bid, f"Assignment to room {room} did not confirm. {exc}")
                if exc.code not in {400, 404, 409, 422}:
                    raise
            else:
                self.rooms[room]["occupied_by"] = bid
                del self.arrivals[bid]

    def dispatch_repair(self, now):
        if self.active_repair and now - self.active_repair[1] >= 45:
            self.active_repair = None
        if not self.repairs or self.active_repair or now < self.repair_recheck:
            return
        room = min(self.repairs, key=lambda number: self.repairs[number][0])
        try:
            self.post("repair", room=room)
        except ApiError as exc:
            if exc.code not in {400, 409, 422}:
                raise
            self.repair_recheck = now + 5
            log(f"Repair for {room} deferred. {exc}")
        else:
            self.active_repair = (room, self.api.clock if self.api.clock is not None else now)
            del self.repairs[room]

    def reply_to_messages(self, now):
        occupants = {r["occupied_by"]: n for n, r in self.rooms.items() if r["occupied_by"] is not None}
        pending = []
        for mid, (when, bid, text) in self.messages.items():
            topics = self.message_classifier(text)
            safety = "safety" in topics
            room = occupants.get(bid)
            pending.append((when + (30 if safety else 120), mid, topics, room, text))
            if "room_problem" in topics and room is not None and room not in self.unsafe_rooms and (
                not self.active_repair or self.active_repair[0] != room
            ):
                priority = (when + (30 if safety else 120), when)
                self.repairs[room] = min(priority, self.repairs.get(room, priority))
        self.dispatch_repair(now)
        for _, mid, topics, room, text in sorted(pending, key=lambda item: item[0]):
            active = self.active_repair is not None and self.active_repair[0] == room
            try:
                self.post("reply", message_id=mid, text=response_text(topics, text, active, room),
                          topics=topics, escalate=bool({"refund", "safety"}.intersection(topics)))
            except ApiError as exc:
                if exc.code == 409 and re.search(r"already|duplicate", str(exc), re.I):
                    del self.messages[mid]
                    continue
                raise
            del self.messages[mid]

    def clean_rooms(self, now, held_only=False):
        available = 2 - sum(bool(r["cleaner_inside"]) for r in self.rooms.values())
        if available <= 0:
            return
        dirty = []
        for number, room in self.rooms.items():
            if number in self.unsafe_rooms:
                continue
            if room["clean"]:
                self.dirty_since.pop(number, None)
            elif room["occupied_by"] is None and not room["cleaner_inside"]:
                held = number in self.blocked_rooms()
                if held or not held_only:
                    dirty.append((not held, self.dirty_since.setdefault(number, now), number))
        for _, _, number in sorted(dirty):
            if not available:
                break
            try:
                self.post("clean", room=number)
            except ApiError as exc:
                if exc.code not in {400, 409, 422}:
                    raise
                log(f"Cleaning for {number} deferred. {exc}")
            else:
                room = self.rooms[number]
                room["cleaner_inside"] = True
                available -= 1

    def command(self, line):
        args = line.split()
        if not args:
            return
        command, *params = args
        if command == "help":
            log("Commands: rooms | bookings | hold ROOM... | release ROOM... | "
                "hold-floor FLOOR | pause | resume | move BOOKING ROOM | "
                "clean ROOM | repair ROOM")
        elif command == "rooms":
            self.read_rooms()
            for number, room in sorted(self.rooms.items()):
                log(f"{number} {room['type']} guest={room['occupied_by']} "
                    f"clean={room['clean']} cleaning={room['cleaner_inside']} held={number in self.blocked_rooms()}")
        elif command == "bookings":
            self.refresh_report()
            for bid in self.report.keys() | self.updates.keys():
                if bid not in self.departed:
                    log(str({"booking_id": bid, **self.report.get(bid, {}), **self.updates.get(bid, {})}))
        elif command == "hold":
            self.holds.update(map(int, params))
            log(f"Held rooms {', '.join(params)}.")
        elif command == "release":
            self.holds.difference_update(map(int, params))
        elif command == "hold-floor":
            self.holds.update(number for number in self.rooms if number // 100 == int(params[0]))
        elif command in {"pause", "resume"}:
            self.paused = command == "pause"
            log("Automation paused." if self.paused else "Automation resumed.")
        elif command == "move":
            identifier, number = params
            bid = next((bid for bid in self.report.keys() | self.updates.keys() | self.arrivals.keys()
                        if str(bid) == identifier), identifier)
            self.read_rooms()
            booking = {**self.report.get(bid, {}), **self.updates.get(bid, {})}
            number = int(number)
            if number not in candidate_rooms(booking, self.rooms, self.blocked_rooms()):
                raise ValueError("Destination is unavailable or fails the booking's room requirements.")
            source = next((n for n, room in self.rooms.items() if room["occupied_by"] == bid), None)
            self.post("assign", booking_id=bid, room=number)
            if source in self.blocked_rooms() and not self.paused:
                self.read_rooms()
                self.clean_rooms(self.api.clock or 360, held_only=True)
        elif command == "clean":
            number = int(params[0])
            if number in self.unsafe_rooms:
                raise ValueError("Room is unsafe.")
            self.read_rooms()
            room = self.rooms[number]
            if room["occupied_by"] is not None or room["clean"] or room["cleaner_inside"]:
                raise ValueError("Room must be vacant, dirty and have no cleaner inside.")
            self.post("clean", room=number)
        elif command == "repair":
            number = int(params[0])
            if number in self.unsafe_rooms:
                raise ValueError("Room is unsafe.")
            now = self.api.clock or 360
            if not self.active_repair or self.active_repair[0] != number:
                self.repairs[number] = (now, now)
            self.dispatch_repair(now)
        else:
            log("Unknown command. Enter 'help'.")

    def tick(self):
        if self.last_status_at is None or (self.api.clock or 360) - self.last_status_at >= 15:
            status = self.api.call("/status")
            self.last_status_at = self.api.clock or 360
            state = str(status.get("status", status.get("state", ""))).lower()
            if any(status.get(key) is True for key in ("finished", "day_finished", "day_complete", "is_finished")) or state in {
                "finished", "complete", "completed", "ended", "day_finished"
            }:
                self.poll_events()
                return False
        self.poll_events()
        now = self.api.clock or 360
        self.read_rooms()
        missing_booking = any(
            not (self.updates.get(b, {}).get("room_type") or self.report.get(b, {}).get("room_type"))
            for b in self.arrivals
        )
        if self.report_hour != now // 60 or (
            missing_booking and now - self.last_report_at >= 5
        ):
            self.refresh_report()
        while not self.command_queue.empty():
            try:
                self.command(self.command_queue.get_nowait())
            except (ApiError, ValueError, KeyError, IndexError) as exc:
                log(f"Command failed. {exc}")
        if not self.paused:
            self.assign_arrivals(self.api.clock or now)
            self.prepare_inspection(self.api.clock or now)
            self.clean_rooms(self.api.clock or now, held_only=True)
            self.reply_to_messages(self.api.clock or now)
            self.clean_rooms(now)
        return True


def main(classifier_factory=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=BASE, help="Override the API base for local testing.")
    parser.add_argument("--tor", action="store_true", help="Connect only through local Tor over HTTPS.")
    parser.add_argument("--tor-port", type=int, default=9050, help="Local SOCKS port for --tor.")
    parser.add_argument("--status-only", action="store_true", help="Check connectivity without writing to the hotel.")
    parser.add_argument("--unsafe-rooms", type=int, nargs="+", default=[],
                        help="Keep these rooms closed to guests, cleaners, and maintenance.")
    parser.add_argument("--skip-messages-before", metavar="HH:MM",
                        help="On restart, skip message events before this hotel time.")
    args = parser.parse_args()
    base = urlsplit(args.base_url)
    local_http = (not args.tor and base.scheme == "http"
                  and base.hostname in {"127.0.0.1", "::1"})
    if (not base.hostname or base.username is not None or base.query or base.fragment
            or (base.scheme != "https" and not local_http)):
        parser.error("Use an HTTPS API URL or an HTTP loopback URL for local testing.")
    key = os.environ.get("HOTEL_API_KEY") or getpass.getpass("Hotel API key: ")
    if not re.fullmatch(r"[!-~]+", key.strip()):
        parser.error("Enter a hotel API key or set HOTEL_API_KEY.")
    if args.tor and not 1 <= args.tor_port <= 65535:
        parser.error("Enter a valid local Tor port.")
    api = Api(args.base_url, key.strip(), args.tor_port if args.tor else None)
    if args.status_only:
        try:
            api.call("/status")
            log("Status request succeeded.")
            return 0
        except (ApiError, OSError, ValueError) as exc:
            log(f"Status request failed. {exc}")
            return 1
    message_classifier = classifier_factory(args) if classifier_factory else classify
    hotel = Hotel(api, message_classifier)
    hotel.unsafe_rooms.update(args.unsafe_rooms)
    if args.skip_messages_before is not None:
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", args.skip_messages_before):
            parser.error("--skip-messages-before requires HH:MM in hotel time.")
        hotel.skip_messages_before = minute(args.skip_messages_before)

    def read_commands():
        for line in sys.stdin:
            hotel.command_queue.put(line)

    if sys.stdin.isatty():
        threading.Thread(target=read_commands, daemon=True).start()
    log("Hotel runner started. Enter 'help' for live controls.")
    while True:
        try:
            if not hotel.tick():
                log("Hotel day finished.")
                return 0
        except ApiError as exc:
            if exc.code == 410 and "hotel day is over" in str(exc).lower():
                log("Hotel day finished.")
                return 0
            if exc.code in {401, 403}:
                log(f"Authentication rejected. {exc}")
                return 1
            log(f"API request failed. {exc}")
            time.sleep(0.5 if exc.code in {502, 503, 504} else 2)
        except (OSError, URLError, ValueError) as exc:
            log(f"API temporarily unavailable. {exc}")
            time.sleep(2)
        time.sleep(0.35)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("Hotel runner stopped.")
