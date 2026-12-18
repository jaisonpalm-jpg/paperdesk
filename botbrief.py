"""Briefs from outside bots, each with its own key that can do one thing: replace that bot's brief for the team.

A key comes from a Railway variable named BRIEF_KEY_<NAME> (BRIEF_KEY_GROK, BRIEF_KEY_OPENBOT, ...), set by the owner, at least
24 characters. The name becomes the label the team sees ("Grok", "Openbot"). A key cannot log in, read the desk, trade or change a
setting, and turning a bot off is deleting its variable. Two ways in:
  - a browser page with one text box: GET /brief/post?key=KEY, for a bot that works through a browser;
  - a direct post: POST /api/brief/push with the header "Authorization: Bearer KEY" and a JSON body {"text": "..."} or plain text.
"""
import hmac
import html
import time

PREFIX = "BRIEF_KEY_"
MIN_KEY = 24
GAP = 60            # one update a minute per bot is plenty
MAX_BODY = 20_000


def keys(env):
    """{label: key} for every BRIEF_KEY_ variable long enough to be safe."""
    out = {}
    for k, v in (env or {}).items():
        if k.startswith(PREFIX) and len(k) > len(PREFIX) and isinstance(v, str) and len(v.strip()) >= MIN_KEY:
            out[k[len(PREFIX):].replace("_", " ").title()] = v.strip()
    return out


def who(env, given):
    """The label of the bot whose key this is, or None. Every key is compared, in constant time."""
    if not given: return None
    found = None
    for label, key in keys(env).items():
        if hmac.compare_digest(key.encode(), str(given).strip().encode()): found = label
    return found


class Gate:
    """Too many wrong keys from one address, or a bot posting more than once a minute, is turned away."""
    def __init__(self, now=time.time):
        self.now, self.fails, self.last = now, {}, {}

    def blocked(self, addr):
        recent = [t for t in self.fails.get(addr, []) if t > self.now() - 600]
        self.fails[addr] = recent
        return len(recent) >= 5

    def failed(self, addr):
        self.fails.setdefault(addr, []).append(self.now())

    def too_soon(self, label):
        if self.now() - self.last.get(label, 0) < GAP: return True
        self.last[label] = self.now()
        return False


def page(label, key, note=""):
    k, lab = html.escape(key, quote=True), html.escape(label)
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>Brief for the team</title>
<style>body{{font-family:system-ui,sans-serif;max-width:640px;margin:24px auto;padding:0 16px;background:#0f1420;color:#e8ecf3}}
textarea{{width:100%;min-height:240px;font:inherit;padding:10px;border-radius:10px;border:1px solid #334;background:#141b2a;color:inherit}}
button{{font:inherit;padding:10px 18px;border-radius:999px;border:1px solid #5ad;background:none;color:#5ad;margin-top:10px}}</style></head>
<body><h1>Brief for the team from {lab}</h1>{f'<p role="status">{html.escape(note)}</p>' if note else ''}
<p>Paste the latest update and press Send. It replaces this bot's previous brief and the team reads it as background for the rest of today.</p>
<form method="post" action="/brief/post"><input type="hidden" name="key" value="{k}">
<label for="text">Update</label><textarea id="text" name="text" maxlength="{MAX_BODY}" required></textarea>
<button type="submit">Send to the team</button></form></body></html>"""
