"""Submit an already collected batch to the sole GateX destination and verify its receipt."""

import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


URL = "https://gatex.fund/api/newsfeed/mena/ingest"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def exchange(token, payload=None):
    request = Request(URL, data=payload, headers={
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "User-Agent": "KC-Sand-GateX/1.0",
        "Cache-Control": "no-store",
    })
    with build_opener(NoRedirect()).open(request, timeout=45) as response:
        return json.loads(response.read(65536))


def publish(raw, token, send=exchange, sleep=time.sleep):
    if not token:
        raise ValueError("Missing MENA_IMPORT_TOKEN")
    submitted = json.loads(raw)
    # Compare exact timestamps, allowing both seconds and millisecond ISO syntax.
    from datetime import datetime
    stamp = datetime.fromisoformat(submitted["generatedAt"])
    for attempt in range(3):
        if attempt:
            sleep(5 * attempt)
        try:
            receipt = None
            if attempt:
                # A lost response may follow a successful write. Read before resending.
                try:
                    receipt = send(token)
                except HTTPError as exc:
                    if exc.code != 404:
                        raise
            if not receipt or not receipt.get("generatedAt") or datetime.fromisoformat(receipt["generatedAt"]) < stamp:
                send(token, raw)
                receipt = send(token)
            if receipt.get("ok") and datetime.fromisoformat(receipt["generatedAt"]) == stamp:
                if receipt.get("total", 0) < 20 or receipt.get("english", 0) < 5:
                    raise ValueError("Invalid stored counts")
                return receipt
            if receipt.get("generatedAt") and datetime.fromisoformat(receipt["generatedAt"]) > stamp:
                raise ValueError("Another intake is newer. Refusing to overwrite.")
        except HTTPError as exc:
            if exc.code not in (408, 429, 500, 502, 503, 504):
                raise
        except (OSError, json.JSONDecodeError):
            pass
    raise RuntimeError("Could not verify GateX intake after three attempts")


if __name__ == "__main__":
    result = publish(Path(sys.argv[1]).read_bytes(), os.environ["MENA_IMPORT_TOKEN"])
    # Keep all stories, publisher URLs and authentication material out of public logs.
    print(json.dumps({k: result[k] for k in (
        "generatedAt", "feedsOk", "total", "english", "withImage", "byLanguage",
        "eligible", "monitorAdded", "monitorVisible", "editionDay", "editionMatches",
    ) if k in result}))
