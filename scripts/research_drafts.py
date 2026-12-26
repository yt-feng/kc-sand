"""WeChat official account drafts only. The caller holds the delivery lock."""
import base64
import hashlib
import html
import json
import os
import re
import time
import uuid

import requests
from bs4 import BeautifulSoup


class DraftError(RuntimeError):
    """Never include request URLs, upstream message text, credentials or draft data."""

    def __init__(self, code):
        self.code = code
        super().__init__(f"draft_error={code}")


class _API:
    def __init__(self, session):
        self.session = session
        self.token = ""
        appid = os.getenv("SAND_MP_APPID", "").strip()
        secret = os.getenv("SAND_MP_APPSECRET", "").strip()
        if not appid or not secret:
            raise DraftError("missing_credentials")
        auth = self.post("stable_token", dict(grant_type="client_credential", appid=appid,
                                             secret=secret, force_refresh=False))
        self.token = _required(auth, "access_token")

    def post(self, endpoint, payload=None, *, image=None):
        params = {"access_token": self.token} if self.token else {}
        if image is not None:
            params["type"] = "image"
            opts = {"files": {"media": ("cover.jpg", image, "image/jpeg")}}
        else:
            opts = {"headers": {"Content-Type": "application/json; charset=utf-8"},
                    "data": json.dumps(payload, ensure_ascii=False).encode()}
        # Only reads and stable_token can be repeated after a lost response.
        retryable = endpoint in {"stable_token", "draft/get", "draft/batchget"}
        for attempt in range(3):
            try:
                r = self.session.post("https://api.weixin.qq.com/cgi-bin/" + endpoint,
                                      params=params, timeout=(10, 60), allow_redirects=False, **opts)
                if r.status_code != 200:
                    raise DraftError("http_" + str(int(r.status_code)))
                data = json.loads(r.content.decode("utf-8"))
                if not isinstance(data, dict):
                    raise DraftError("malformed_response")
                if data.get("errcode", 0) not in (0, "0"):
                    code = str(data["errcode"])
                    raise DraftError(int(code) if re.fullmatch(r"-?\d{1,8}", code) else "bad_code")
                return data
            except (requests.RequestException, ValueError, DraftError) as exc:
                code = exc.code if isinstance(exc, DraftError) else "response_unknown"
                if not retryable or attempt == 2 or (isinstance(code, int) and code != -1):
                    raise DraftError(code) from None
                time.sleep(2 ** attempt)


def _required(data, field):
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise DraftError("missing_" + field)
    return value


def _fingerprint(article):
    # The platform may rewrite HTML and spaces. Preserve every visible word,
    # the entire title (including part number) and the source URL.
    text = BeautifulSoup(_required(article, "content"), "html.parser").get_text()
    parts = [html.unescape(_required(article, "content_source_url")).strip(),
             " ".join(html.unescape(_required(article, "title")).split()),
             re.sub(r"[\s\u200b\ufeff]+", "", text)]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def _news(data):
    obj = data.get("content")
    if not isinstance(obj, dict):
        obj = data
    rows = obj.get("news_item") or obj.get("articles")
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        raise DraftError("incomplete_readback")
    return rows


def _recent(api, wanted):
    """Locate candidate drafts, then verify through draft/get before trusting them."""
    found = {}
    offset = 0
    while offset < 100:
        page = api.post("draft/batchget", {"offset": offset, "count": 20, "no_content": 0})
        items = page.get("item")
        if items is None and page.get("total_count") == 0:
            items = []
        if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
            raise DraftError("invalid_inventory")
        total = page.get("total_count")
        if not items:
            if isinstance(total, int) and offset < total:
                raise DraftError("incomplete_inventory")
            break
        for item in items:
            media = _required(item, "media_id")
            for index, row in enumerate(_news(item)):
                if not row.get("content_source_url"):
                    continue
                fingerprint = _fingerprint(row)
                if fingerprint in wanted:
                    found.setdefault(fingerprint, (media, index))
        offset += len(items)
        if (wanted <= found.keys() or (isinstance(total, int) and offset >= total)
                or (total is None and len(items) < 20)):
            break
    return found


def _groups(articles):
    if not articles:
        return
    count = min(len(articles), max(3, (len(articles) + 7) // 8))
    base, extra = divmod(len(articles), count)
    start = 0
    for i in range(count):
        end = start + base + int(i < extra)
        yield articles[start:end]
        start = end


def _payload(api, store, article, *, replace=False):
    image = base64.b64decode(article["cover_b64"], validate=True)
    if not image.startswith(b"\xff\xd8") or len(image) > 10 * 1024 * 1024:
        raise DraftError("invalid_cover")
    path = "covers/" + hashlib.sha256(image).hexdigest() + ".json"
    saved = None if replace else store.get(path)
    if not saved:
        result = api.post("material/add_material", image=image)
        saved = {"media_id": _required(result, "media_id")}
        store.put(path, saved)
    data = {k: article[k] for k in ("title", "author", "digest", "content", "content_source_url")}
    return dict(data, article_type="news", thumb_media_id=_required(saved, "media_id"),
                pic_crop_235_1="0_0_1_1", pic_crop_1_1="0.287234_0_0.712766_1",
                need_open_comment=0, only_fans_can_comment=0)


def _receipt(store, key, media, index):
    store.put(f"receipts/{key}.json", {"media_id": media, "index": index, "verified": True})


def _confirm(api, store, path, state):
    """Reconcile the original group, even if a new run would regroup the articles."""
    expected = state["entries"]
    if state["status"] == "sending":
        wanted = {e["fingerprint"] for e in expected}
        for delay in (0, 2, 5):
            if delay:
                time.sleep(delay)
            candidates = _recent(api, wanted)
            matches = [candidates.get(e["fingerprint"]) for e in expected]
            if matches[0] and all(hit == (matches[0][0], i) for i, hit in enumerate(matches)):
                state = dict(state, status="accepted", media_id=matches[0][0])
                store.put(path, state)
                break
        else:
            # Absence in a bounded search is never proof that an add failed.
            raise DraftError("add_unconfirmed")
    media = _required(state, "media_id")
    if state["status"] == "accepted":
        for delay in (0, 2, 5):
            if delay:
                time.sleep(delay)
            try:
                rows = _news(api.post("draft/get", {"media_id": media}))
            except DraftError as exc:
                if exc.code in {40007, "incomplete_readback"} and delay < 5:
                    continue
                raise
            if len(rows) == len(expected) and all(
                    _fingerprint(row) == entry["fingerprint"] and row.get("thumb_media_id") == entry["thumb"]
                    for row, entry in zip(rows, expected)):
                break
        else:
            raise DraftError("readback_mismatch")
        state = dict(state, status="verified")
        store.put(path, state)
    if state["status"] != "verified":
        raise DraftError("invalid_checkpoint")
    for i, entry in enumerate(expected):
        _receipt(store, entry["key"], media, i)


def _submit(api, store, group):
    payload = [_payload(api, store, a) for a in group]
    path = "submissions/" + uuid.uuid4().hex + ".json"
    entries = [{"key": row["key"], "fingerprint": _fingerprint(row), "thumb": data["thumb_media_id"]}
               for row, data in zip(group, payload)]
    # First write all references, then arm the group. A crash while writing
    # references cannot leave a remotely accepted draft with untracked parts.
    for entry in entries:
        store.put("pending/" + entry["key"] + ".json", {"submission": path})
    state = {"status": "sending", "entries": entries}
    store.put(path, state)
    for attempt in range(2):
        try:
            response = api.post("draft/add", {"articles": payload})
            media = _required(response, "media_id")
        except DraftError as exc:
            if not isinstance(exc.code, int):
                return _confirm(api, store, path, state)
            # Retry explicit platform rejections only. Transport failures are
            # ambiguous even when the response happens to be an HTTP error.
            if attempt == 0 and exc.code == 40007:
                # A manually removed permanent cover invalidates its cache.
                store.put(path, dict(state, status="rejected", code=exc.code))
                refreshed = set()
                for i, row in enumerate(group):
                    image = row["cover_b64"]
                    payload[i] = _payload(api, store, row, replace=image not in refreshed)
                    refreshed.add(image)
                    entries[i]["thumb"] = payload[i]["thumb_media_id"]
                store.put(path, state)
                continue
            if attempt == 0 and exc.code in {53401, 53402, -1}:
                if exc.code == -1:
                    time.sleep(2)
                else:
                    for data in payload:
                        data.pop("pic_crop_235_1")
                        data.pop("pic_crop_1_1")
                continue
            store.put(path, dict(state, status="rejected", code=exc.code))
            raise
        state = dict(state, status="accepted", media_id=media)
        store.put(path, state)
        return _confirm(api, store, path, state)


def _deliver(articles, store, session):
    result = dict(total=len(articles), skipped=0, created=0, recovered=0, groups=0)
    todo = {}
    for article in articles:
        key = article["key"]
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", key):
            raise DraftError("invalid_key")
        if key in todo or store.get(f"receipts/{key}.json"):
            result["skipped"] += 1
        else:
            todo[key] = article
    if not todo:
        return result
    api = _API(session)
    pending = {}
    for key in todo:
        ref = store.get(f"pending/{key}.json")
        if ref and ref["submission"] not in pending:
            state = store.get(ref["submission"])
            if state and state["status"] != "rejected":
                pending[ref["submission"]] = state
    unresolved = None
    for path, state in pending.items():
        keys = set(todo).intersection(e["key"] for e in state["entries"])
        try:
            _confirm(api, store, path, state)
            result["recovered"] += len(keys)
        except DraftError as exc:
            unresolved = exc
        for key in keys:
            todo.pop(key)
    # Also reconcile matching drafts when migrating a backlog without receipts.
    ids = {key: _fingerprint(a) for key, a in todo.items()}
    candidates = _recent(api, set(ids.values())) if ids else {}
    checked = {}
    for key, fingerprint in ids.items():
        if fingerprint not in candidates:
            continue
        media, index = candidates[fingerprint]
        if media not in checked:
            checked[media] = _news(api.post("draft/get", {"media_id": media}))
        rows = checked[media]
        if index >= len(rows) or _fingerprint(rows[index]) != fingerprint or not rows[index].get("thumb_media_id"):
            raise DraftError("readback_mismatch")
        _receipt(store, key, media, index)
        result["recovered"] += 1
        todo.pop(key)
    for group in _groups(list(todo.values())):
        _submit(api, store, group)
        result["created"] += len(group)
        result["groups"] += 1
    if unresolved:
        raise unresolved
    return result


def deliver(articles, store):
    """Return only counts. The store must provide durable get(path) and put(path, dict)."""
    try:
        with requests.Session() as session:
            return _deliver(articles, store, session)
    except DraftError:
        raise
    except Exception:
        # Third-party exceptions can contain signed URLs or credential-bearing headers.
        raise DraftError("delivery_failed") from None
