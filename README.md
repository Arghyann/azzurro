# Hotel shift runner

The runner uses Python 3. Tor mode also uses the locally installed Tor and curl.
The program reads hotel events as JSON and runs local rules. Guest messages and
notices never become shell commands.

## Connect through Tor

Start Tor in one terminal. Keep it running and wait for “Bootstrapped 100%”.

```sh
tor --SocksPort 127.0.0.1:9050
```

If you already have a Tor SOCKS listener, use its port instead. From the project
directory, try an authenticated read before starting a practice day.

```sh
python3 hotel.py --tor --status-only
```

Enter your key at the hidden prompt. This sends one GET to the status endpoint.
If the service requires an active day, retry during practice. Tor must be able
to reach the hotel's HTTPS service on port 3007. Tor mode uses remote hostname
resolution, verifies the HTTPS certificate and fails if the SOCKS connection
fails. The hotel receives the API key to authenticate your requests.

## Run a practice day

Start a practice day on the challenge page, then run this in an interactive
terminal and enter the key at the hidden prompt.

```sh
python3 hotel.py --tor
```

Use `--tor-port PORT` if your listener uses another port. Keep the terminal
visible and stay at the computer for the mid-day notice. The runner polls for
events and reconciles them with the hourly booking report and current room
inventory. It matches waiting arrivals to available suitable rooms, prioritizes
older dirty rooms and queues maintenance. It classifies messages locally and
escalates refund requests and safety concerns to the manager.

Notices print to the terminal. For the two-room safety inspection wording used
in practice, the runner holds the rooms through the inspection window, moves
guests when suitable destinations are available, and prioritizes cleaning.
Check `rooms` to verify completion. Other notices need your interpretation.
Type `help` for live controls.
For example, `hold-floor 3` excludes floor 3 from new assignments and `rooms`
shows its current occupants. Use `move BOOKING ROOM` when the notice requires
relocating a guest. The destination must satisfy the booking and be clean and
vacant. Other controls include `hold`, `release`, `bookings`, `clean`, `repair`,
`pause` and `resume`. Pause suspends all automated actions while event polling
continues.

After practice, check the score and review any room comments and messages the
rules missed. The same command runs the final once you start it on the challenge
page. Keep the key outside the repository when publishing the code.

## Jev alternative

The [Jev-assisted runner](jev/README.md) uses TypeSafe Jev for guest-message
triage and shares the same hotel controls and scheduling rules.
