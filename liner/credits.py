"""Who made a record, and where: reading album articles and storing the people and studios.

MusicBrainz credits arrive per song; Wikipedia's infobox and personnel section describe the
album. Both end up in `who` (one row per person or studio) and `album_who` (what they did).
A person is only treated as the same on two albums when MusicBrainz or Wikipedia identifies
them. A bare name stays with its own album.
"""

from __future__ import annotations

import html
import re
import urllib.parse

from .db import norm

OPEN, MID, SHUT = "\x01", "\x02", "\x03"
LINK = re.compile(f"{OPEN}([^{MID}]*){MID}([^{SHUT}]*){SHUT}")
MONTHS = ("January February March April May June July August September October November December").split()
LISTS = {"hlist", "ubl", "unbulleted list", "unbulletedlist", "ublist", "flatlist", "plainlist", "plain list",
         "collapsible list", "cslist", "comma separated entries"}
KEEP = {"nowrap", "small", "nobr", "nobold", "smaller", "big", "lang", "nowrap begin", "no wrap", "sic", "abbr", "music"}
HEAD = re.compile(r"^(=+)\s*(.*?)\s*\1\s*$", re.M)
PERSONNEL = re.compile(r"personnel|credits|musicians|performers|line-?up", re.I)
STORY = re.compile(r"^(background|recording|production|writing|composition|conception|concept|history|legacy|influence"
                   r"|impact|artwork|cover|packaging|album cover|title|development|mixing|equipment|studio|sessions"
                   r"|making|aftermath|music(al)? style|songs|music)\b", re.I)
PLACE = re.compile(r"studio|record|theat|hall\b|venue|auditorium|club|church|house|arena|stadium|castle|ch[aâ]teau"
                   r"|mansion|ballroom|room|building|centre|center", re.I)
TOWN = re.compile(r"\b(city|town|village|capital|state|country|county|borough|neighbou?rhood|district|island|region"
                  r"|municipality|commune|province|suburb)\b", re.I)
KINDS = ("studio", "producer", "engineer", "arranger", "performer", "art")
MB_KINDS = {"instrument": "performer", "vocal": "performer", "performer": "performer", "performing orchestra": "performer",
            "producer": "producer", "engineer": "engineer", "mix": "engineer", "recording": "engineer",
            "mastering": "engineer", "balance": "engineer", "sound": "engineer", "audio": "engineer",
            "remixer": "engineer", "editor": "engineer", "programming": "performer", "arranger": "arranger",
            "instrument arranger": "arranger", "vocal arranger": "arranger", "orchestrator": "arranger",
            "conductor": "arranger", "chorus master": "arranger",
            "recorded at": "studio", "mixed at": "studio", "mastered at": "studio", "engineered at": "studio",
            "produced at": "studio"}
MB_ROLES = {"mix": "mixing", "recording": "recording engineer", "vocal": "vocals", "remixer": "remix",
            "instrument arranger": "arranger", "sound": "sound engineer", "audio": "audio engineer",
            "balance": "balance engineer", "editor": "editing"}


def mb_role(rel: dict) -> tuple[str, str] | None:
    """(kind, role) of a MusicBrainz relationship, or None when it is not a credit."""
    kind = MB_KINDS.get(rel["type"])
    if not kind:
        return None
    attrs = [a for a in rel.get("attributes", []) if a not in ("additional", "guest", "solo")]
    label = MB_ROLES.get(rel["type"], rel["type"])
    if kind == "performer":
        return kind, ", ".join(attrs) or label
    return kind, " ".join([*attrs, label])


# -- wikitext -----------------------------------------------------------------

def _clean(text: str) -> str:
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"<ref[^>]*/>|<ref[^>]*>.*?</ref>|<gallery.*?</gallery>", "", text, flags=re.S | re.I)
    text = re.sub(r"\[\[(?:File|Image):(?:[^\[\]]|\[\[[^\]]*\]\])*\]\]", "", text, flags=re.I)

    def link(m):
        page, _, label = m[1].partition("|")
        page = page.partition("#")[0].replace("_", " ").strip()
        label = label or page
        if not page or ":" in page:
            return label
        return f"{OPEN}{page[0].upper() + page[1:]}{MID}{label}{SHUT}"
    text = re.sub(r"\[\[([^\[\]]*)\]\]", link, text)
    text = re.sub(r"\[https?://\S+ ([^\]]*)\]", r"\1", text)
    return text


def _pipes(text: str) -> list[str]:
    return text.split("|")  # links no longer contain any


def _expand(text: str, boxes: list[dict]) -> str:
    """Resolve templates from the inside out; infoboxes are collected on the way."""
    def one(m):
        name, *args = _pipes(m[1])
        name = name.strip().lower().replace("_", " ")
        if name.startswith("infobox"):
            box = {"": name}
            for a in args:
                k, eq, v = a.partition("=")
                if eq:
                    box[k.strip().lower()] = v.strip()
            boxes.append(box)
            return ""
        if name in LISTS:
            return "\n" + "\n".join(a if a.lstrip().startswith("*") else f"* {a.strip()}" for a in args
                                    if not re.match(r"\s*\w+\s*=", a)) + "\n"
        if name in KEEP:
            return args[-1].partition("=")[2] or args[-1] if args else ""
        if name in ("start date", "startdate"):
            n = [int(a) for a in args if a.strip().isdigit()][:3]
            return " ".join([*(str(x) for x in n[2:3]), *(MONTHS[x - 1] for x in n[1:2] if 0 < x < 13), *map(str, n[:1])])
        if name in ("snd", "spnd", "spaced ndash", "ndash", "dash"):
            return " – "
        return ""
    for _ in range(12):
        new = re.sub(r"\{\{([^{}]*)\}\}", one, text)
        if new == text:
            break
        text = new
    return text


def _text(s: str) -> str:
    """Readable text without markup; links become their labels."""
    s = LINK.sub(lambda m: m[2], s)
    s = html.unescape(re.sub(r"<[^>]*>", "", s)).replace("\xa0", " ")
    s = re.sub(r"'{2,}", "", s)
    return re.sub(r"\s+", " ", s).strip(" ,;*:")


def _items(value: str) -> list[str]:
    return [x for x in re.split(r"\n\s*\*?|<br\s*/?>|^\*", value, flags=re.I) if x and _text(x)]


def _outside(pattern: str, text: str) -> list[str]:
    """Split on a pattern, but never inside a link or brackets."""
    held: list[str] = []

    def hold(m):
        held.append(m[0])
        return f"\x04{len(held) - 1}\x05"
    text = re.sub(f"{OPEN}[^{SHUT}]*{SHUT}", hold, text)
    text = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", hold, text)

    def back(s):
        while "\x04" in s:
            s = re.sub("\x04(\\d+)\x05", lambda m: held[int(m[1])], s)
        return s
    return [back(x) for x in re.split(pattern, text)]


def _names(text: str) -> list[tuple[str, str | None]]:
    out, away = [], False
    text = re.sub(r",\s+(Jr|Sr)\b", r" \1", text)
    for part in _outside(r",|;|\n|\s+and\s+|\s+&\s+|\s+with\s+|/", text):
        m = LINK.search(part)
        page = m[1] if m else None
        plain = _text(re.sub(r"\([^()]*\)", "", part))
        name = _text(m[2]) if m else re.split(r"\s+at\s+", plain)[0]
        name = re.sub(r"^[\"“]([^\"“”]*)[\"”]$", r"\1", name)
        if away and not m:
            continue  # "Mike Reese at The Mastering Lab, Los Angeles": the rest is an address
        away = away or bool(re.search(r"\bat\b", plain))
        if re.match(r"(the )?[A-Z0-9\"'“À-ÞŁŚŽ]", name) and 1 < len(name) <= 60 and len(name.split()) <= 6 \
                and not re.search(r"\d{2}|^(track|all|additional|various|unknown|disc|side)\b", name, re.I):
            out.append((name, page))
    return out


def _kind(role: str, usual: str) -> str:
    r = re.sub(r"\([^()]*\)", "", role).lower()
    if re.search(r"\bproduc(er|ers|ed|tion|ing)\b", r) and not re.search(r"cover|video", r):
        return "producer"
    if re.search(r"photo|design|artwork|\bcover\b|illustrat|liner|sleeve|art dire|painting|layout|packag|typograph"
                 r"|\bimage|management|a&r|co-?ordinat|supervis", r):
        return "art"
    if re.search(r"engineer|\bmix|remix|master|tape op|recorded|recording|technician|editing|transfer", r):
        return "engineer"
    if re.search(r"arrange|orchestrat|conduct", r):
        return "arranger"
    return usual


VERBS = {"produced": "producer", "engineered": "engineer", "mixed": "mixing", "mastered": "mastering",
         "recorded": "recording engineer", "arranged": "arranger"}


def _person(line: str, usual: str) -> list[tuple]:
    line = line.lstrip("*#: ")
    if m := re.match(r"(produced|engineered|mixed|mastered|recorded|arranged) by:?\s+(.+)", line, re.I):
        role = VERBS[m[1].lower()]
        return [(n, p, role, _kind(role, usual)) for n, p in _names(m[2])]
    parts = _outside(r"\s+[–—-]\s*|\s*[–—]\s+", line)
    if len(parts) > 1:
        who, what = parts[0], ", ".join(parts[1:])
    else:
        parts = _outside(r":\s+", line)
        if len(parts) != 2:
            return []
        who, what = parts
        if _kind(_text(who), "") and not LINK.search(who):  # "Producer: George Martin"
            who, what = what, who
    roles: dict[str, list[str]] = {}
    last = None
    for r in _outside(r",|;|\s+and\s+|\s+&\s+", what):
        r = re.sub(r"\boperators\b", "operator", _text(r))
        if r:
            last = _kind(r, last if last in ("performer", None) and usual == "performer" else usual) or usual
            roles.setdefault(last, []).append(r)
    return [(n, p, ", ".join(rs)[:200], k) for n, p in _names(who) for k, rs in roles.items()]


def parse(wikitext: str) -> dict:
    """What an album article says about its making. Studios keep every link; see `settle`."""
    boxes: list[dict] = []
    text = _expand(_clean(wikitext), boxes)
    box = next((b for b in boxes if "album" in b[""]), None)
    out = {"album": box is not None, "recorded": None, "studios": [], "people": []}
    if not box:
        return out
    when = "; ".join(_text(x) for x in _items(box.get("recorded", "")))
    if re.search(r"\d{4}", when) and len(when) <= 160:
        out["recorded"] = when
    for item in _items(box.get("studio", "") or box.get("venue", "")):
        links = LINK.findall(item)
        out["studios"].append({"links": links, "text": _text(re.sub(r"\([^()]*\)", "", item))})
    for item in _items(box.get("producer", "")):
        out["people"] += [(n, p, "producer", "producer") for n, p in _names(item)]
    heads = list(HEAD.finditer(text))
    for i, h in enumerate(heads):
        if len(h[1]) != 2 or not PERSONNEL.search(h[2]):
            continue
        end = next((x.start() for x in heads[i + 1:] if len(x[1]) <= 2), len(text))
        usual = "performer"
        for line in text[h.end():end].splitlines():
            line = line.strip()
            if line.startswith("*"):
                out["people"] += _person(line, usual)
            elif line and (line[0] in ";=" or line.startswith("'''")):
                usual = _kind(_text(line), "") or (
                    "engineer" if re.search(r"technical|crew|staff", line, re.I) else "performer")
        break
    return out


def stories(extract: str) -> list[dict]:
    """The sections of an article that tell how the record came about."""
    out, heads = [], list(re.finditer(r"^== ([^=\n]+?) ==$", extract, re.M))
    for i, h in enumerate(heads):
        if not STORY.match(h[1]):
            continue
        body = extract[h.end():heads[i + 1].start() if i + 1 < len(heads) else len(extract)]
        paras, size = [], 0
        for p in re.sub(r"^=+ .*? =+$", "", body, flags=re.M).split("\n"):
            if p := p.strip():
                if size and size + len(p) > 4000:
                    break
                paras.append(p)
                size += len(p)
        if size > 120:
            out.append({"title": h[1], "text": "\n".join(paras)})
    return out[:6]


# -- identities ------------------------------------------------------------------

def _identity(page: str, e: dict) -> dict:
    def claim(p):
        return [v for c in e.get("claims", {}).get(p, []) if (v := c["mainsnak"].get("datavalue", {}).get("value"))]
    note = e.get("descriptions", {}).get("en", {}).get("value", "")
    artist, place = claim("P434"), claim("P1004")  # their MusicBrainz identifiers
    return {
        "page": page, "note": note, "artist": artist[0] if artist else None, "place": place[0] if place else None,
        "person": bool(artist) or any(x.get("id") == "Q5" for x in claim("P31")),
        "studio": bool(place) or bool(PLACE.search(note) and not claim("P982") and not TOWN.search(note) and not artist)}


def identities(web, titles: list[str], cache: dict | None = None) -> dict[str, dict]:
    """Which person or place each linked article is about. Wikipedia allows few requests a
    minute, so ask Wikidata first, and Wikipedia only about links that go through a redirect."""
    cache = {} if cache is None else cache
    titles = list(dict.fromkeys(titles))

    def entities(**by):
        got = web.get("https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode({
            "action": "wbgetentities", "props": "claims|descriptions|sitelinks", "sitefilter": "enwiki",
            "languages": "en", "format": "json", **by})) or {}
        return {link: _identity(link, e) for e in got.get("entities", {}).values()
                if (link := e.get("sitelinks", {}).get("enwiki", {}).get("title"))}
    new = [t for t in titles if t not in cache]
    for i in range(0, len(new), 50):
        part = new[i:i + 50]
        found = entities(sites="enwiki", titles="|".join(part))
        left = [t for t in part if t not in found]
        if left:
            got = (web.get("https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
                "action": "query", "prop": "pageprops", "ppprop": "wikibase_item", "redirects": 1, "format": "json",
                "formatversion": 2, "titles": "|".join(left)})) or {}).get("query", {})
            to = {x["from"]: x["to"] for k in ("normalized", "redirects") for x in got.get(k, [])}
            ends = {}
            for t in left:
                end = t
                for _ in range(3):
                    end = to.get(end, end)
                ends[t] = end
            exists = {p["title"] for p in got.get("pages", []) if p.get("pageprops", {}).get("wikibase_item")}
            ask = [t for t in dict.fromkeys(ends.values()) if t in exists and t not in found and t not in cache]
            if ask:
                found |= entities(sites="enwiki", titles="|".join(ask))
            for t, end in ends.items():
                if hit := found.get(end) or cache.get(end):
                    found[t] = hit
        for t in part:
            cache[t] = found.get(t)
    return {t: cache[t] for t in titles if cache.get(t)}


def settle(found: dict, known: dict[str, dict]) -> list[dict]:
    """Parsed names plus identities, ready to store."""
    out = []
    for name, page, role, kind in found["people"]:
        k = known.get(page or "", {})
        ok = k.get("person")
        if k and not ok:
            continue  # the link leads to a city or an instrument, not to a person
        if kind != "performer" and re.match(r"[A-Z][a-z]", role):
            role = role[0].lower() + role[1:]
        out.append({"name": name, "kind": kind, "role": role, "page": k["page"] if ok else None,
                    "mbid": k["artist"] if ok else None, "note": k["note"] if ok else None})
    for s in found["studios"]:
        hits = [k for page, _ in s["links"] if (k := known.get(page)) and k["studio"]]
        for k in hits:
            out.append({"name": re.sub(r"\s*\([^()]*\)$", "", k["page"]), "kind": "studio", "role": "recorded at",
                        "page": k["page"], "mbid": k["place"], "note": k["note"]})
        first = s["text"].partition(",")[0].strip()
        if not hits and 3 < len(first) <= 60 and re.search(r"studio|sound|record|hall|theat|ballroom", first, re.I):
            out.append({"name": first, "kind": "studio", "role": "recorded at", "page": None, "mbid": None, "note": None})
    return out


# -- storage ---------------------------------------------------------------------

def _merge(c, keep: int, other: int):
    gone = c.execute("SELECT mbid, page, note FROM who WHERE id=?", (other,)).fetchone()
    c.execute("UPDATE OR IGNORE album_who SET who_id=? WHERE who_id=?", (keep, other))
    c.execute("DELETE FROM album_who WHERE who_id=?", (other,))
    c.execute("DELETE FROM who WHERE id=?", (other,))
    c.execute("UPDATE who SET mbid=coalesce(mbid,?), page=coalesce(page,?), note=coalesce(note,?) WHERE id=?",
              (*gone, keep))


def _alike(kind: str, name: str) -> tuple[bool, str]:
    """What a name comes down to within one album: "A&R Recording Studio" is "A & R Recording"."""
    n = norm(name)
    if kind != "studio":
        return False, n
    return True, re.sub(r"\b(the|studios?|sound|recording|recorders|recordings|inc|ltd)\b", "", n).replace(" ", "") or n


def who_id(c, album_id: int, kind: str, name: str, mbid=None, page=None, note=None) -> int:
    kind = "studio" if kind == "studio" else "person"
    rows = {r["id"]: r for key, v in (("mbid", mbid), ("page", page)) if v
            for r in c.execute(f"SELECT id, mbid, page FROM who WHERE {key}=? AND kind=?", (v, kind))}
    if not mbid and not page:
        key = f"{album_id}:{norm(name)}"
        c.execute("INSERT OR IGNORE INTO who (kind, name, local) VALUES (?,?,?)", (kind, name, key))
        return c.execute("SELECT id FROM who WHERE local=? AND kind=?", (key, kind)).fetchone()[0]
    if not rows:
        return c.execute("INSERT INTO who (kind, name, mbid, page, note) VALUES (?,?,?,?,?)",
                         (kind, name, mbid, page, note)).lastrowid
    keep, *others = sorted(rows)
    for o in others:  # two entries turned out to be the same
        _merge(c, keep, o)
    c.execute("UPDATE who SET mbid=coalesce(mbid,?), page=coalesce(page,?), note=coalesce(note,?) WHERE id=?",
              (mbid, page, note, keep))
    return keep


def save(c, album_id: int, extra: list[dict]):
    """Combine the per-song MusicBrainz credits with what the album article says."""
    c.execute("DELETE FROM album_who WHERE album_id=?", (album_id,))
    total = c.execute("SELECT count(*) FROM tracks WHERE album_id=? AND missing=0", (album_id,)).fetchone()[0]
    names, have = {}, {}
    for r in c.execute("""SELECT person_mbid, person, kind, group_concat(DISTINCT role) AS role,
            count(DISTINCT track_id) AS n FROM credits WHERE track_id IN
            (SELECT id FROM tracks WHERE album_id=? AND missing=0) GROUP BY person_mbid, kind""", (album_id,)).fetchall():
        if r["person"].startswith("["):
            continue  # [unknown], [traditional] and the like
        i = who_id(c, album_id, r["kind"], r["person"], mbid=r["person_mbid"])
        names[_alike(r["kind"], r["person"])] = i
        have[i, r["kind"]] = r["n"]
        role = ", ".join(dict.fromkeys(x.strip() for x in r["role"].split(",")))
        c.execute("INSERT OR REPLACE INTO album_who VALUES (?,?,?,?,?,'MusicBrainz')",
                  (album_id, i, r["kind"], role, r["n"]))
    said: dict[tuple, list[str]] = {}
    # A merge below can only fold a newer entry into one already used on this album.
    for x in sorted(extra, key=lambda x: not (x["mbid"] or x["page"])):  # identified names first
        i = names.get(_alike(x["kind"], x["name"]))
        if not i:
            i = who_id(c, album_id, x["kind"], x["name"], x["mbid"], x["page"], x["note"])
        elif x["mbid"] or x["page"]:  # the same name on the same album
            o = who_id(c, album_id, x["kind"], x["name"], x["mbid"], x["page"], x["note"])
            a, b = (c.execute("SELECT mbid, page FROM who WHERE id=?", (n,)).fetchone() for n in (i, o))
            if o != i and not any(p and q and p != q for p, q in zip(a, b)):
                _merge(c, i, o)
        names.setdefault(_alike(x["kind"], x["name"]), i)
        said.setdefault((i, x["kind"]), []).append(x["role"])
    for (i, kind), roles in said.items():
        if have.get((i, kind), 0) * 2 >= max(total, 1):
            continue  # MusicBrainz already covers most songs
        if len(roles) > 1 and kind == "producer":
            roles = [r for r in roles if r not in ("producer", "production", "record producer")] or ["producer"]
        c.execute("INSERT OR REPLACE INTO album_who VALUES (?,?,?,?,?,'Wikipedia')",
                  (album_id, i, kind, ", ".join(dict.fromkeys(roles)), have.get((i, kind), 0)))
