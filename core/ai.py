"""Free AI backends with AUTOMATIC FAILOVER.

Configure in Admin -> AI settings. Put a key for Gemini AND/OR Groq: the 'main' provider is tried first and, if it is
busy (503), rate-limited (429) or down, the other one answers automatically - the student never notices."""
import base64, json, os, re, time, urllib.request, urllib.error


class AIError(Exception):
    pass


def _http(url, payload=None, headers=None, timeout=300):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json",
                                 "User-Agent": "studybuddy", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()[:400]
        err = AIError(f"AI service error {e.code}: {body}")
        err.code = e.code
        raise err
    except (urllib.error.URLError, TimeoutError, OSError):
        e = AIError("Cannot reach the AI service. Check the internet connection (or that Ollama is running).")
        e.code = 0
        raise e


NAMES = {"gemini": "Gemini", "groq": "Groq", "ollama": "Ollama"}


def _keys(*raw):
    """Keys typed one per line (or separated by commas/spaces) -> clean unique list."""
    out = []
    for r in raw:
        for k in re.split(r"[\s,;]+", r or ""):
            if k and k not in out:
                out.append(k)
    return out


def _providers():
    """[(provider, key, model)] in the order they should be tried. Every saved key is its own entry."""
    from .models import AISetting
    s = AISetting.get()
    keys = {"gemini": _keys(s.gemini_key, s.api_key if s.provider == "gemini" else "", os.environ.get("GEMINI_API_KEY", "")),
            "groq": _keys(s.groq_key, s.api_key if s.provider == "groq" else "", os.environ.get("GROQ_API_KEY", ""))}
    order = [s.provider] + [p for p in ("gemini", "groq") if p != s.provider]
    out = []
    for p in order:
        if p == "ollama" and s.provider == "ollama":
            out.append(("ollama", "", s.model_name.strip()))
        elif p in keys:
            out += [(p, k, s.model_name.strip() if p == s.provider else "") for k in keys[p]]
    return out


_COOL = {}          # key -> time until which it is skipped (it just hit its free limit)
_RR = [0]           # round-robin counter: spreads requests over all keys so each key's free quota lasts longer


def _spread(provs):
    """Keep provider order (main first), but rotate the keys inside each provider and put cooling-down keys last."""
    now, groups = time.time(), {}
    for p in provs:
        groups.setdefault(p[0], []).append(p)
    _RR[0] += 1
    out = []
    for name in dict.fromkeys(p[0] for p in provs):
        g = groups[name]
        r = _RR[0] % len(g)
        g = g[r:] + g[:r]
        out += [x for x in g if _COOL.get(x[1], 0) <= now] + [x for x in g if _COOL.get(x[1], 0) > now]
    return out


def _cfg():
    p = _providers()
    return (p[0] if p else ("gemini", "", ""))


def _pick(names, avoid=("lite", "image", "tts", "live", "audio", "embed", "vision", "guard", "whisper", "preview", "exp")):
    def ver(n):
        m = re.search(r"(\d+(?:\.\d+)?)", n)
        return float(m.group(1)) if m else 0
    good = [n for n in names if not any(a in n for a in avoid)] or names
    return sorted(good, key=ver, reverse=True)[0] if good else None


def _gemini_models(key):
    d = _http(f"https://generativelanguage.googleapis.com/v1beta/models?key={key}&pageSize=200")
    return [m["name"].split("/")[-1] for m in d.get("models", [])
            if "generateContent" in m.get("supportedGenerationMethods", []) and "flash" in m["name"]]


TRANSIENT = (400, 404, 429, 500, 502, 503, 504)


def _gemini(system, messages, max_tokens, json_mode, key, model, temp=None, fast=False):
    def call(m):
        payload = {"system_instruction": {"parts": [{"text": system}]},
                   "contents": [{"role": "user" if x["role"] == "user" else "model",
                                 "parts": [{"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(im).decode()}}
                                           for im in x.get("images", [])] + [{"text": x["content"]}]} for x in messages],
                   "generationConfig": {"maxOutputTokens": min(max(max_tokens, 8192), 16000)}}
        if temp is not None:
            payload["generationConfig"]["temperature"] = temp
        if json_mode:
            payload["generationConfig"]["responseMimeType"] = "application/json"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={key}"
        # "Thinking" makes Gemini 2-5x slower and is not needed here -> switch it off (retry without if unsupported).
        payload["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 0}
        # Some models reject some settings with a vague "invalid argument": retry with the safest settings.
        attempts = [lambda: None,
                    lambda: payload["generationConfig"].pop("thinkingConfig", None),
                    lambda: payload["generationConfig"].update(maxOutputTokens=8192)]
        err = None
        for tweak in attempts:
            tweak()
            try:
                return _http(url, payload, timeout=75)
            except AIError as e:
                err = e
                if getattr(e, "code", 0) != 400 or "API key" in str(e):
                    raise
        raise err

    # Try the chosen model first; if Google says "busy" or the model is unknown, move to the next Gemini model.
    candidates = [model or "gemini-flash-latest", "gemini-flash-latest", "gemini-2.5-flash", "gemini-flash-lite-latest"]
    last, d = None, None
    for attempt in range(1 if fast else 2):
        for m in dict.fromkeys(candidates):
            try:
                d = call(m)
                break
            except AIError as e:
                last, code = e, getattr(e, "code", 0)
                if code in (401, 403) or (code == 400 and "API key" in str(e)):
                    raise
                if code not in TRANSIENT:
                    raise
        if d is not None:
            break
        if attempt == 0 and not fast:                    # discover every other model this key can use
            try:
                names = _gemini_models(key)
            except AIError:
                names = []
            skip = ("image", "tts", "live", "audio", "embed", "exp")
            main = sorted([n for n in names if "lite" not in n and not any(x in n for x in skip)],
                          key=lambda n: -float((re.search(r"(\d+(?:\.\d+)?)", n) or [0, "0"])[1] or 0))
            lite = [n for n in names if "lite" in n and not any(x in n for x in skip)]
            candidates = candidates + main + lite
    if d is None:
        raise last or AIError("No usable Gemini model was found for this key.")
    try:
        parts = d["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts if not p.get("thought"))
    except (KeyError, IndexError):
        raise AIError("Gemini returned no answer (the content may have been blocked). Please try again.")


GROQ_MODELS = ["llama-3.3-70b-versatile", "openai/gpt-oss-120b", "llama-3.1-8b-instant"]
GROQ_VISION = ["meta-llama/llama-4-scout-17b-16e-instruct", "meta-llama/llama-4-maverick-17b-128e-instruct"]


_vision_cache = {}


def _groq_vision_models(key):
    """Groq retires its image models from time to time, so ask Groq which ones this key can use right now."""
    if key not in _vision_cache:
        found = []
        try:
            d = _http("https://api.groq.com/openai/v1/models", None, {"Authorization": "Bearer " + key}, timeout=20)
            ids = [m.get("id", "") for m in d.get("data", [])]
            found = [i for i in ids if re.search(r"llama-4|vision|scout|maverick", i, re.I) and "guard" not in i.lower()]
        except AIError:
            pass
        _vision_cache[key] = found or list(GROQ_VISION)
    return _vision_cache[key]


def _groq_msgs(system, messages):
    out = [{"role": "system", "content": system}]
    for x in messages:
        if x.get("images"):
            out.append({"role": x["role"], "content": [{"type": "text", "text": x["content"]}] + [
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(im).decode()}}
                for im in x["images"][:5]]})
        else:
            out.append({"role": x["role"], "content": x["content"]})
    return out


def _groq(system, messages, max_tokens, json_mode, key, model, temp=None, fast=False):
    def call(m):
        payload = {"model": m, "max_tokens": min(max_tokens, 8000), "messages": _groq_msgs(system, messages)}
        if temp is not None:
            payload["temperature"] = temp
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        d = _http("https://api.groq.com/openai/v1/chat/completions", payload, {"Authorization": "Bearer " + key}, timeout=60)
        return d["choices"][0]["message"]["content"] or ""
    last = None
    has_img = any(x.get("images") for x in messages)
    models = _groq_vision_models(key) if has_img else ([model] + GROQ_MODELS if model else GROQ_MODELS)
    for m in dict.fromkeys(models):                  # each Groq model has its own free limit
        try:
            return call(m)
        except AIError as e:
            last, code = e, getattr(e, "code", 0)
            if code in (401, 403):
                raise
            if code not in TRANSIENT and code != 413:
                raise
        except (KeyError, IndexError):
            last = AIError("Groq returned an unreadable answer.")
    if has_img and getattr(last, "code", 0) == 404:
        _vision_cache.pop(key, None)
        e = AIError("Groq has no model that can read page images for this key.")
        e.code = 404
        raise e
    raise last


def _ollama(system, messages, max_tokens, json_mode, model, temp=None, fast=False):
    payload = {"model": model or "llama3.2", "stream": False,
               "messages": [{"role": "system", "content": system}] + messages,
               "options": {"num_ctx": 8192, "num_predict": max_tokens}}
    if temp is not None:
        payload["options"]["temperature"] = temp
    if json_mode:
        payload["format"] = "json"
    try:
        return _http(os.environ.get("OLLAMA_URL", "http://localhost:11434") + "/api/chat", payload, timeout=900)["message"]["content"]
    except AIError as e:
        if e.code == 0:
            raise AIError("Cannot reach Ollama. Install it from ollama.com and run: ollama pull llama3.2")
        raise


def context_chars():
    provs = [p for p, _, _ in _providers()]
    if provs[:1] == ["ollama"]:
        return 10000
    return 14000 if "groq" in provs else 20000       # Groq's free tier accepts less text per minute


def _is_json_problem(e):
    return "unreadable" in str(e)


def ask(system, messages, max_tokens=3000, json_mode=False, temp=None, only=None, only_key=None):
    provs = [p for p in _providers() if only in (None, p[0]) and only_key in (None, p[1])]
    provs = _spread(provs) if only_key is None else provs
    if any(x.get("images") for x in messages):        # page images: Gemini reads scans best, Ollama cannot see images
        provs = sorted([p for p in provs if p[0] != "ollama"], key=lambda p: p[0] != "gemini")
    if not provs:
        raise AIError("The AI is not set up yet. Administrator: open /admin/ -> AI settings and paste a free API key "
                      "(Gemini: aistudio.google.com, Groq: console.groq.com). Adding BOTH makes it much more reliable.")
    errors = []
    for rnd in range(2):                              # round 2 = everything was busy: wait a moment, then try all again
        for i, (prov, key, model) in enumerate(provs):
            fast = len(provs) > 1                     # with a backup available, don't waste time on one provider
            try:
                if prov == "gemini":
                    return _gemini(system, messages, max_tokens, json_mode, key, model, temp, fast)
                if prov == "groq":
                    return _groq(system, messages, max_tokens, json_mode, key, model, temp, fast)
                return _ollama(system, messages, max_tokens, json_mode, model, temp)
            except AIError as e:
                code = getattr(e, "code", 0)
                errors.append((prov, code, str(e)))
                if code == 429:
                    _COOL[key] = time.time() + 65          # this key is used up for a minute: try the others first
                elif code in (401, 403):
                    _COOL[key] = time.time() + 600
        if rnd == 0:
            codes = [c for _, c, _ in errors]
            if not any(c in (429, 500, 502, 503, 504, 0) for c in codes):
                break                                 # nothing temporary about these errors (bad key etc.)
            time.sleep(5)
    # Everything failed: explain it in plain words.
    codes = {p: c for p, c, _ in errors}
    if all(c in (401, 403) for c in codes.values()):
        raise AIError("The AI key was rejected. Administrator: check the key(s) in /admin/ -> AI settings.")
    if any(c == 429 for c in codes.values()) and not any(c in (500, 502, 503, 504) for c in codes.values()):
        raise AIError("The free AI limit was reached for now. Please wait a minute and try again.")
    if any(c in (500, 502, 503, 504, 0) for c in codes.values()):
        tip = "" if len(provs) > 1 else " Tip: add a second free key (Groq) in Admin -> AI settings so it switches automatically."
        raise AIError("The AI service is very busy right now (not a problem with your setup). "
                      "Please try again in a minute." + tip)
    if any(x.get("images") for x in messages):
        first = errors[0][2] if errors else ""
        raise AIError("The AI could not read the page images. " + ("Gemini said: " + first[:230] if errors and errors[0][0] == "gemini"
                      else "Reading page images needs a working Gemini key (Administrator: /admin/ -> AI settings -> add or test the key)."))
    raise AIError(errors[-1][2])


def ask_json(system, prompt, max_tokens=6000, temp=0.8, images=None):
    for _ in range(2):                                # one automatic retry if the AI returns broken JSON
        msg = {"role": "user", "content": prompt}
        if images:
            msg["images"] = images
        raw = ask(system + "\nReturn ONLY valid JSON, no markdown fences, no commentary.",
                  [msg], max_tokens, json_mode=True, temp=temp).strip()
        a, b = raw.find("{"), raw.rfind("}")
        if a == -1:
            continue
        try:
            return json.loads(raw[a:b + 1])
        except json.JSONDecodeError:
            continue
    raise AIError("The AI returned an unreadable response. Please try again.")


def has_gemini():
    return any(p[0] == "gemini" for p in _providers())


def ask_web(system, prompt, max_tokens=6000):
    """Gemini answers using live Google Search. Returns (text, [(title, url)]). Needs a Gemini key."""
    keys = [k for p, k, _ in _spread([x for x in _providers() if x[0] == "gemini"])]
    if not keys:
        raise AIError("Searching past papers on the internet needs a Gemini key. Administrator: add one in /admin/ -> AI settings "
                      "(free at aistudio.google.com).")
    last = None
    for key, m in [(k, m) for k in keys for m in ("gemini-flash-latest", "gemini-2.5-flash")]:
        payload = {"system_instruction": {"parts": [{"text": system}]},
                   "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                   "tools": [{"google_search": {}}],
                   "generationConfig": {"maxOutputTokens": max(max_tokens, 8192), "temperature": 0.1}}
        for attempt in range(2):
            try:
                d = _http(f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={key}", payload, timeout=150)
                cand = d["candidates"][0]
                text = "".join(p.get("text", "") for p in cand["content"]["parts"] if not p.get("thought"))
                seen, src = set(), []
                for c in (cand.get("groundingMetadata") or {}).get("groundingChunks", []):
                    w = c.get("web") or {}
                    if w.get("uri") and w["uri"] not in seen:
                        seen.add(w["uri"])
                        src.append((w.get("title") or w["uri"], w["uri"]))
                if text.strip():
                    return text, src
                last = AIError("The web search returned no answer.")
            except (KeyError, IndexError):
                last = AIError("The web search returned no answer.")
            except AIError as e:
                last = e
                if getattr(e, "code", 0) in (401, 403):
                    if len(keys) == 1:
                        raise AIError("The Gemini key was rejected. Administrator: check it in /admin/ -> AI settings.")
                    break                                   # try the next key
                if getattr(e, "code", 0) not in TRANSIENT:
                    raise
                if len(keys) == 1:
                    time.sleep(3)
                else:
                    break
    code = getattr(last, "code", 0)
    if code == 429:
        raise AIError("The free Gemini limit was reached for now. Please wait a minute and try again.")
    raise AIError("The internet search did not work (" + str(last)[:220] + "). It is often busy or limited on free keys. More reliable: "
                  "Administrator, add the paper links in /admin/ -> Past papers -> Add.")
