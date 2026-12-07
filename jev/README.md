# Jev-assisted hotel runner

Run from the project root with Python 3.

```sh
python3 -m jev --tor
```

Enter the hotel and TypeSafe API keys at the separate hidden prompts. You can
also supply them through `HOTEL_API_KEY` and `TYPESAFE_API_KEY`. The default
model is `jev-latest`. Set `TYPESAFE_MODEL` to choose a different model available
to your TypeSafe account. With `--tor`, both services use the local Tor SOCKS
listener. `--status-only` only checks the hotel connection.

Jev evaluates eight yes/no questions together, one for each hotel message
topic, and returns a probability for each. The runner uses a threshold of
0.65 as a starting point for practice. It preserves locally detected safety
and refund topics, and falls back to local rules when Jev fails or returns
unusable results. Room assignments, staffing, deadlines, and reply text use
the original runner's rules. Jev cannot dispatch staff or call the hotel API.

This mode sends up to the first 2,000 characters of each guest message to
TypeSafe. Message text may contain personal information. The request excludes
hotel credentials, booking records, and room inventories.

The rules-based runner at the repository root was used in the hotel challenge.
This variant is an alternative implementation and was verified with mocked Jev
responses. Live testing requires a TypeSafe key and an active practice day.

[TypeSafe API reference](https://api.typesafe.ai/redoc)
