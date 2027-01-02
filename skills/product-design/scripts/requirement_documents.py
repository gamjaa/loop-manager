"""Standalone document rules for the product-design skill."""

from __future__ import annotations

import re
from collections import defaultdict
from graphlib import TopologicalSorter, CycleError
from itertools import chain


def prose_lines(lines):
    """Keep original line positions while skipping fenced examples and comments."""
    fence = None
    comment = False
    for index, line in enumerate(lines):
        if fence:
            closing = line.strip(" \t")
            if not line.startswith("    ") and closing.startswith(fence) and not closing.strip(fence[0]):
                fence = None
            continue
        if comment or line.lstrip().startswith("<!--"):
            comment = "-->" not in line
            continue
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if marker and (marker[1][0] != "`" or "`" not in marker[2]):
            fence = marker[1]
            continue
        yield index, line


def document_headings(lines):
    for index, line in prose_lines(lines):
        heading = re.match(r"^ {0,3}(#{1,6})(?:[ \t]+(.*)|[ \t]*)$", line)
        if heading:
            title = re.sub(r"[ \t]+#+[ \t]*$", "", heading[2] or "").strip()
            yield index, len(heading[1]), title


ID = r"[RT]-(?:00[1-9]|0[1-9][0-9]|[1-9][0-9]{2,})"
AC = re.compile(r"(?<![A-Za-z0-9_-])AC-[0-9]+(?![A-Za-z0-9_-])")
REQUIRED = {
    "PRODUCT": ("Summary",), "ARCHITECTURE": ("Summary",), "DOMAIN": ("Summary",),
    "REQUIREMENT": ("Summary", "Background", "Requirements", "Acceptance Criteria"),
    "SPEC": ("Summary", "Key Decisions", "Detailed Behavior"),
    "TASK": ("Objective", "Acceptance Criteria", "Implementation", "Validation"),
}
LEVELS = {"complexity": {"low", "medium", "high"},
          "risk": {"low", "medium", "high", "critical"},
          "priority": {"low", "normal", "high", "critical"}}


def identity(name, prefix):
    match = re.fullmatch(rf"\[({ID})\] (\S(?:.*\S)?)", name)
    if not match or match[1][0] != prefix:
        raise ValueError(f"invalid {prefix} name: {name}")
    return match.groups()


def location(path):
    """Return kind, owner, document ID and expected heading for a repo path."""
    if path in ("docs/PRODUCT.md", "docs/ARCHITECTURE.md"):
        return path[5:-3], None, None, None
    if re.fullmatch(r"docs/domains/[^/]+\.md", path):
        return "DOMAIN", None, None, None
    match = re.fullmatch(r"docs/changes/(?:archive/)?([^/]+)/(requirement\.md|spec\.md|tasks/([^/]+)\.md)", path)
    if not match or ".." in path.split("/"):
        raise ValueError(f"invalid path: {path}")
    owner, _ = identity(match[1], "R")
    if match[3]:
        return "TASK", owner, identity(match[3], "T")[0], match[3]
    if match[2] == "spec.md":
        return "SPEC", owner, None, None
    return "REQUIREMENT", owner, owner, match[1]


def task_fields(text):
    lines = text.splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("missing Task frontmatter")
    fields = {}
    i = 1
    while lines[i] != "---":
        key, sep, value = lines[i].partition(":")
        i += 1
        if not sep or key in fields:
            raise ValueError(f"invalid or duplicate field: {key}")
        value = value.strip()
        if key == "depends_on":
            deps = []
            if value != "[]":
                while lines[i].startswith("  - "):
                    dep = lines[i][4:].strip()
                    if not re.fullmatch(ID, dep) or dep in deps:
                        raise ValueError(f"invalid or duplicate dependency: {dep}")
                    deps.append(dep)
                    i += 1
                if value or not deps:
                    raise ValueError("expected indented depends_on list or []")
            fields[key] = deps
        elif value in LEVELS.get(key, ()):
            fields[key] = value
        else:
            raise ValueError(f"invalid {key}")
    if len(fields) != 4:
        raise ValueError("expected depends_on, complexity, risk, priority")
    return fields


def parse_document(path, text, *, strict=True):
    kind, owner, key, expected = location(path)
    text = text.removeprefix("\ufeff")
    lines = re.sub(r"<!--.*?-->", "", text, flags=re.S).splitlines()
    headings = [(i, level, name) for i, level, name in document_headings(lines) if level <= 2]
    title = next((name for _, level, name in headings if level == 1), "")
    if expected and title != expected:
        raise ValueError(f"expected # {expected}")
    result = dict(kind=kind, path=path, owner=owner, id=key, title=title,
                  archived=path.startswith("docs/changes/archive/"))
    sections = {}
    for (start, level, name), (end, _, _) in zip(headings, headings[1:] + [(len(lines), 0, "")]):
        if level == 2:
            if name in sections and name in REQUIRED[kind]:
                raise ValueError(f"duplicate {name}")
            sections[name] = "\n".join(lines[start+1:end]).strip()
    if strict:
        if not title or headings[0][1] != 1 or sum(h[1] == 1 for h in headings) != 1:
            raise ValueError("expected one title")
        for name in REQUIRED[kind]:
            if not sections.get(name):
                raise ValueError(f"missing {name}")
    if kind == "TASK":
        result.update(task_fields(text))
        result["implementation"] = sections.get("Implementation", "")
        if strict:
            for name in ("Progress", "Decision Log"):
                if name in sections:
                    raise ValueError(f"unexpected Task section: {name}")
        result["objective"] = re.split(r"\n\s*\n", sections.get("Objective", ""))[0]
    else:
        result["summary"] = sections.get("Summary", "")
    if strict and kind in ("REQUIREMENT", "TASK"):
        ids = []
        for _, line in prose_lines(sections["Acceptance Criteria"].splitlines()):
            refs = AC.findall(line)
            if re.match(r"^(?:[-*+]|\d+[.)])\s", line) and not refs:
                raise ValueError(f"missing AC: {line}")
            ids.extend(refs)
        if not ids or any(not re.fullmatch(r"AC-(?:0[1-9]|[1-9][0-9]+)", item) for item in ids):
            raise ValueError("invalid AC")
        if kind == "REQUIREMENT" and len(set(ids)) != len(ids):
            raise ValueError("duplicate AC")
        result["ac"] = ids
    return result


def catalog(files, *, strict=True):
    """Parse a snapshot supplied by a filesystem or remote reader."""
    docs = {}
    for path, text in sorted(files.items()):
        try:
            doc = parse_document(path, text, strict=strict)
        except ValueError as exc:
            raise ValueError(f"{path}: {exc}") from exc
        key = doc["id"] or path
        if key in docs:
            raise ValueError(f"duplicate {key}: {docs[key]['path']}, {path}")
        docs[key] = doc
    for doc in docs.values():
        if doc["kind"] in ("SPEC", "TASK"):
            folder = doc["path"].rsplit("/", 2 if doc["kind"] == "TASK" else 1)[0]
            if docs.get(doc["owner"], {}).get("path") != folder + "/requirement.md":
                raise ValueError(f"missing requirement: {doc['path']}")
    return docs


def path_ids(paths):
    """Include owners even when only a Task or Spec remains."""
    for path in paths:
        if not path.startswith("docs/changes/") or not path.endswith(".md"):
            continue
        _, owner, key, _ = location(path)
        yield owner, owner
        if key and key != owner:
            yield key, owner


def candidates(paths, history):
    # Colliding local IDs still need a replacement candidate.
    highest = {"R": 0, "T": 0}
    for key, _ in path_ids(chain(paths, history)):
        highest[key[0]] = max(highest[key[0]], int(key[2:]))
    return {kind: f"{kind}-{number + 1:03d}" for kind, number in highest.items()}


def check_history(paths, history, base, new=()):
    past = {}
    for key, owner in path_ids(history):
        if past.setdefault(key, owner) != owner:
            raise ValueError(f"{key}: changed owner")
    current = dict(path_ids(base))
    local = dict(path_ids(paths))
    errors = []
    for key in new:
        if key not in local:
            errors.append(f"{key}: missing new document")
        elif key in current:
            errors.append(f"{key}: base collision")
    for key, owner in local.items():
        if key in past and key not in current:
            errors.append(f"{key}: retired ID")
        elif key in past and past[key] != owner:
            errors.append(f"{key}: changed owner")
    return errors


def dependency_graph(docs, completed=(), cancelled=()):
    """Edges point from waiter to prerequisite. Completion needs external evidence."""
    done, removed = set(completed), set(cancelled)
    if done & removed:
        raise ValueError("contradictory evidence")
    inactive = done | removed
    graph = {k: [] for k, d in docs.items() if d["id"] and k not in inactive}
    errors = []
    for key, doc in docs.items():
        if doc["kind"] != "TASK" or key not in graph:
            continue
        owner = doc["owner"]
        if owner in graph:
            graph[owner].append(key)
        for dep in doc["depends_on"]:
            if dep in (key, owner):
                errors.append(f"{key}: self dependency {dep}")
            elif dep in removed:
                errors.append(f"{key}: cancelled {dep}")
            elif dep not in done and dep not in graph:
                errors.append(f"{key}: missing {dep}")
            if dep not in done:
                graph[key].append(dep)
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        cycle = exc.args[1][::-1][:-1]
        start = min(range(len(cycle)), key=lambda i: (cycle[i][0] != "T", cycle[i]))
        errors.append(" → ".join(cycle[start:] + cycle[:start+1]))
    return graph, errors


def coverage(docs, satisfied=(), cancelled=()):
    """satisfied contains (R-ID, AC-ID) pairs with independently checked evidence."""
    covered = set(satisfied)
    errors = []
    for key, doc in docs.items():
        if doc["kind"] != "TASK" or doc["archived"] or key in cancelled:
            continue
        owner = doc["owner"]
        for ac in doc["ac"]:
            if ac not in docs[owner]["ac"]:
                errors.append(f"{key}: unknown {owner}/{ac}")
            covered.add((owner, ac))
    gaps = [f"{key}/{ac}" for key, doc in docs.items()
            if doc["kind"] == "REQUIREMENT" and not doc["archived"] and key not in cancelled
            for ac in doc["ac"] if (key, ac) not in covered]
    return gaps, errors


def reachable(graph, roots):
    seen = set(roots)
    todo = list(seen)
    while todo:
        for key in graph.get(todo.pop(), ()):
            if key not in seen:
                seen.add(key)
                todo.append(key)
    return seen - set(roots)


def impact(docs, key, completed=(), cancelled=()):
    graph, _ = dependency_graph(docs, completed, cancelled)
    if key not in docs and key not in completed and key not in cancelled:
        raise ValueError(f"unknown {key}")
    reverse = defaultdict(set)
    for waiter, deps in graph.items():
        for dep in deps:
            reverse[dep].add(waiter)
    members = {k for k, d in docs.items() if d["kind"] == "TASK" and d["owner"] == key}
    targets = members | {key}
    downstream = reachable(reverse, targets)
    direct = {k for t in targets for k in reverse[t]} - targets
    satisfied = targets.intersection(completed)
    unaffected = {k for k in graph if satisfied.intersection(docs[k].get("depends_on", []))}
    return dict(depends_on=docs.get(key, {}).get("depends_on", []),
                prerequisites=sorted(reachable(graph, {key})),
                members=sorted(members),
                direct=sorted(k for k in direct if k.startswith("T-")),
                indirect=sorted(k for k in downstream - direct if k.startswith("T-")),
                unaffected=sorted(unaffected - downstream - targets))
