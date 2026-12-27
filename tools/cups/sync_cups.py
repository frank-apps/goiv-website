#!/usr/bin/env python3
"""Build `cups/v1/active_cups.json`: the GO Battle League cups that are running or start within 7 days,
each with its rules and the top of its PvPoke rankings.

Source: PvPoke (https://github.com/pvpoke/pvpoke, MIT License), read from GitHub at the newest commit of
`master`. PvPoke has no dates and lists community tournaments next to the official cups, so the cups and
their dates come from `schedule.json`, kept by hand.

    python3 -I tools/cups/sync_cups.py                 fetch, build, validate, write when the cups changed
    python3 -I tools/cups/sync_cups.py --check         same, but write nothing
    python3 -I tools/cups/sync_cups.py --pvpoke DIR    read PvPoke from a local checkout (src/data/...)
    python3 -I tools/cups/sync_cups.py --now 2026-12-20T00:00:00Z
    python3 -I tools/cups/sync_cups.py --build-manifest path/to/battle-gamemaster.json

Any failure exits non-zero before the published file is touched.

Cup status:
    ready        rules and at least MIN_META opponents the app can simulate
    rules_only   rules, but PvPoke has no rankings for the cup yet (or too few usable rows)
    unsupported  a filter type the app does not understand

`engine-manifest.json` lists the species and move pools of the battle data bundled in the app
(`--build-manifest`, from the app's `battle-gamemaster.json`). Ranking rows the app could not simulate are
left out and named in `skipped`.
"""

import argparse
import datetime as dt
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SCHEDULE = HERE / "schedule.json"
SCHEMA = HERE / "active_cups.schema.json"
MANIFEST = HERE / "engine-manifest.json"
OUT = ROOT / "cups" / "v1" / "active_cups.json"

FORMAT_VERSION = 1
LOOKAHEAD = dt.timedelta(days=7)
META_SIZE = 20
MIN_META = 10
SUPPORTED_FILTERS = {"type", "tag", "id", "dex", "move"}
SHADOW = "_shadow"
RAW = "https://raw.githubusercontent.com/pvpoke/pvpoke/{commit}/src/data/{path}"
COMMIT_API = "https://api.github.com/repos/pvpoke/pvpoke/commits/master"
USER_AGENT = "cup-sync"


def fail(message: str):
    sys.exit(f"error: {message}")


def parse_time(text: str) -> dt.datetime:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", text):
        fail(f"time must look like 2026-12-15T21:00:00Z, got {text!r}")
    return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)


def stamp(time: dt.datetime) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ")


# MARK: PvPoke


class Source:
    """PvPoke data from GitHub at one commit, or from a local checkout."""

    def __init__(self, local):
        self.local = Path(local) if local else None
        self.commit = "local" if local else self._newest_commit()

    def _get(self, url: str) -> bytes:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        token = os.environ.get("GITHUB_TOKEN")
        if token and url.startswith("https://api.github.com/"):
            request.add_header("Authorization", f"Bearer {token}")
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read()

    def _newest_commit(self) -> str:
        sha = json.loads(self._get(COMMIT_API))["sha"]
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            fail(f"unexpected commit id {sha!r}")
        return sha

    def json(self, path: str):
        """`None` when the file does not exist; any other failure stops the run."""
        if self.local:
            file = self.local / "src" / "data" / path
            return json.loads(file.read_text(encoding="utf-8")) if file.exists() else None
        try:
            return json.loads(self._get(RAW.format(commit=self.commit, path=path)))
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return None
            raise


# MARK: Build


def rule_for(entry: dict, gamemaster: dict):
    """The cup's filters for its CP limit. The schedule's own filters win over PvPoke's."""
    if "include" in entry or "exclude" in entry:
        cup = {"include": entry.get("include", []), "exclude": entry.get("exclude", [])}
    else:
        cup = next((c for c in gamemaster["cups"] if c["name"] == entry["cup"]), None)
        if cup is None:
            return None
    result = {}
    for side in ("include", "exclude"):
        kept = []
        for raw in cup.get(side, []):
            leagues = raw.get("leagues")
            if leagues and entry["cp"] not in leagues:
                continue
            item = {"filterType": raw["filterType"], "values": [str(v) if isinstance(v, int) else v for v in raw.get("values", [])]}
            if raw.get("includeShadows"):
                item["includeShadows"] = True
            kept.append(item)
        result[side] = kept
    return result


def simulable(row: dict, manifest: dict):
    """The row as the app needs it, or the reason the app could not simulate it."""
    species = manifest["species"].get(row["speciesId"])
    if species is None:
        return None, "species not in the app's battle data"
    moves = row.get("moveset") or []
    if len(moves) < 2:
        return None, "no moveset"
    fast, charged = moves[0], moves[1:]
    if fast not in species["fast"] or any(move not in species["charged"] for move in charged):
        return None, "moveset not in the app's battle data"
    return {"speciesId": row["speciesId"], "moves": moves}, None


def top_meta(rankings: list, manifest: dict):
    meta, skipped, seen = [], [], set()
    for row in rankings:
        if len(meta) == META_SIZE:
            break
        plain = row["speciesId"].removesuffix(SHADOW)
        if plain in seen:  # a species and its Shadow form count once; the better-ranked one stays
            continue
        entry, reason = simulable(row, manifest)
        if entry is None:
            skipped.append({"speciesId": row["speciesId"], "reason": reason})
            continue
        seen.add(plain)
        meta.append(entry)
    return meta, skipped


def build(schedule: dict, source: Source, manifest: dict, now: dt.datetime) -> dict:
    gamemaster = source.json("gamemaster.json")
    if gamemaster is None:
        fail("PvPoke gamemaster.json not found")
    cups = []
    for entry in schedule["cups"]:
        start, end = parse_time(entry["start"]), parse_time(entry["end"])
        if end <= start:
            fail(f"{entry['cup']}: end is not after start")
        if end <= now or start > now + LOOKAHEAD:
            continue
        rule = rule_for(entry, gamemaster)
        if rule is None:
            # PvPoke adds a cup shortly before it opens. Until then it is left out; the other cups still publish.
            print(f"warning: {entry['cup']} is not in PvPoke's cups and the schedule gives no filters; left out")
            continue
        cup = {
            "id": f"{entry['cup']}-{entry['cp']}",
            "cup": entry["cup"],
            "cp": entry["cp"],
            "nameZH": entry["nameZH"],
            "nameEN": entry["nameEN"],
            "start": stamp(start),
            "end": stamp(end),
            "include": rule["include"],
            "exclude": rule["exclude"],
            "top_meta": [],
            "skipped": [],
        }
        types = {f["filterType"] for f in rule["include"] + rule["exclude"]}
        if not types <= SUPPORTED_FILTERS:
            cup["status"] = "unsupported"
        else:
            rankings = source.json(f"rankings/{entry['cup']}/overall/rankings-{entry['cp']}.json")
            if rankings:
                cup["top_meta"], cup["skipped"] = top_meta(rankings, manifest)
            cup["status"] = "ready" if len(cup["top_meta"]) >= MIN_META else "rules_only"
            if cup["status"] != "ready":
                cup["top_meta"] = []
        cups.append(cup)
    ids = [cup["id"] for cup in cups]
    if len(ids) != len(set(ids)):
        fail(f"the same cup is listed twice in the window: {ids}")
    return {
        "version": FORMAT_VERSION,
        "generated": stamp(now),
        "source": {"name": "PvPoke", "license": "MIT", "commit": source.commit},
        "cups": cups,
    }


# MARK: Schema


def validate(value, schema: dict, path: str = "$") -> None:
    """The part of JSON Schema that `active_cups.schema.json` uses."""
    kinds = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}
    kind = schema.get("type")
    if kind:
        if not isinstance(value, kinds[kind]) or (kind == "integer" and isinstance(value, bool)):
            fail(f"schema: {path} is not {kind}")
    if "enum" in schema and value not in schema["enum"]:
        fail(f"schema: {path} = {value!r} is not one of {schema['enum']}")
    if "pattern" in schema and not re.search(schema["pattern"], value):
        fail(f"schema: {path} = {value!r} does not match {schema['pattern']}")
    if "minLength" in schema and len(value) < schema["minLength"]:
        fail(f"schema: {path} is shorter than {schema['minLength']}")
    if kind == "array":
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", len(value)):
            fail(f"schema: {path} has {len(value)} items")
        for index, item in enumerate(value):
            validate(item, schema.get("items", {}), f"{path}[{index}]")
    if kind == "object":
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                fail(f"schema: {path}.{key} is missing")
        for key, item in value.items():
            if key in properties:
                validate(item, properties[key], f"{path}.{key}")
            elif schema.get("additionalProperties") is False:
                fail(f"schema: {path}.{key} is not allowed")


# MARK: Files


def build_manifest(gamemaster_path: str) -> None:
    gamemaster = json.loads(Path(gamemaster_path).read_text(encoding="utf-8"))
    species = {}
    for row in gamemaster["pokemon"]:
        tags = row.get("tags", [])
        charged = list(row["chargedMoves"])
        # The engine adds these itself.
        if "shadow" in tags:
            charged.append("FRUSTRATION")
        elif "shadoweligible" in tags:
            charged.append("RETURN")
        species[row["speciesId"]] = {"fast": sorted(row["fastMoves"]), "charged": sorted(charged)}
    data = {"timestamp": gamemaster.get("timestamp", ""), "species": dict(sorted(species.items()))}
    write_atomic(MANIFEST, json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n")
    print(f"wrote {MANIFEST.relative_to(ROOT)}: {len(species)} species")


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
        os.chmod(name, 0o644)
        os.replace(name, path)
    except BaseException:
        if os.path.exists(name):
            os.unlink(name)
        raise


def same_cups(old: dict, new: dict) -> bool:
    """The time of the run and PvPoke's commit change every time; only the cups decide a rewrite."""
    return old.get("version") == new["version"] and old.get("cups") == new["cups"]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--pvpoke")
    parser.add_argument("--now")
    parser.add_argument("--build-manifest")
    args = parser.parse_args()
    if args.build_manifest:
        build_manifest(args.build_manifest)
        return

    now = parse_time(args.now) if args.now else dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    schedule = json.loads(SCHEDULE.read_text(encoding="utf-8"))
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))

    data = build(schedule, Source(args.pvpoke), manifest, now)
    validate(data, schema)
    text = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
    if "http" in text.lower():
        fail("the output must not carry links")

    for cup in data["cups"]:
        print(f"{cup['id']}: {cup['status']}, {len(cup['top_meta'])} opponents, {len(cup['skipped'])} skipped, "
              f"{cup['start']} to {cup['end']}")
    if not data["cups"]:
        print("no cup is running or starts within 7 days")

    old = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    if same_cups(old, data):
        print("unchanged")
    elif args.check:
        print("changed (not written: --check)")
    else:
        write_atomic(OUT, text)
        print(f"wrote {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
