"""Launch the hotel runner with TypeSafe Jev message triage."""
import getpass
import os
import re
import sys
from functools import lru_cache

from hotel import Api, ApiError, classify, log, main

TOPIC_QUESTIONS = {
    "room_problem": "Does the guest report a broken, malfunctioning, or damaged room fixture or amenity that needs maintenance?",
    "noise": "Does the guest report disruptive noise?",
    "late_arrival": "Does the guest say they will arrive late or ask about late check-in?",
    "early_checkin": "Does the guest request or ask about early check-in?",
    "refund": "Does the guest request money back, reimbursement, or a refund?",
    "lost_property": "Does the guest report a lost or left-behind personal item?",
    "safety": "Does the guest report an actual or plausible risk of physical injury to someone?",
    "question": "Does the guest ask for information, beyond simply requesting one of the other actions?",
}


def make_classifier(args):
    key = os.environ.get("TYPESAFE_API_KEY") or getpass.getpass("TypeSafe API key: ")
    if not re.fullmatch(r"[!-~]+", key.strip()):
        raise SystemExit("Enter a TypeSafe API key or set TYPESAFE_API_KEY.")
    api = Api("https://api.typesafe.ai", key.strip(), args.tor_port if args.tor else None, timeout=3)
    model = os.environ.get("TYPESAFE_MODEL", "jev-latest")

    @lru_cache(maxsize=128)
    def decide(message):
        local = classify(message)
        try:
            result = api.call("/v1/systemone", {
                "model": model,
                "state": {"guest_message": message[:2000]},
                "questions": {
                    topic: {"type": "noul", "instructions": question}
                    for topic, question in TOPIC_QUESTIONS.items()
                },
            })
            probabilities = {}
            for topic in TOPIC_QUESTIONS:
                answer = result["answers"][topic]
                value = answer["noul"]
                if answer["type"] != "noul" or type(value) not in (int, float) or not 0 <= value <= 1:
                    raise ValueError("Invalid Jev probability.")
                probabilities[topic] = value
        except (ApiError, OSError, ValueError, KeyError, TypeError):
            log("Jev triage unavailable. Using the local message rules.")
            return tuple(local)

        guarded = {"refund", "safety"}.intersection(local)
        selected = [topic for topic in TOPIC_QUESTIONS
                    if probabilities[topic] >= 0.65 or topic in guarded]
        return tuple(selected or local)

    return lambda message: list(decide(message))


if __name__ == "__main__":
    try:
        sys.exit(main(make_classifier))
    except KeyboardInterrupt:
        log("Hotel runner stopped.")
