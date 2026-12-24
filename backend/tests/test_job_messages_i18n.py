"""0.77 (B6): every job result the jobs dock shows is translated in the Polish UI. Walks (ast) the result format
strings of every ``@handler`` in app/jobs.py and of the service functions those handlers return from (and the
``run``/``_run`` helpers they call), and checks each piece against the patterns of frontend/src/jobMessages.ts: after
the patterns took what they know, only punctuation and the values may be left; a fixed text must be a key of
frontend/src/locales/pl.ts. A new result format fails here until it has a pattern (and its Polish)."""

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "backend" / "app"
FRONT = ROOT / "frontend" / "src"
VALUE = "\x00"  # stands for a formatted value: a number or a text the server puts in

# pieces that are no message (dict keys, setting names, internal markers): lowercase words without spaces are skipped
# by the walk; these are the rest
NOT_MESSAGES = {
    "", ", ", "; ", " (", ")", " ()", "ai:" + VALUE,
    "; switched AI: ", " -> ",  # ai.ProviderChain.summary, then the list: the pattern "switched AI: {list}"
}


def _patterns() -> list[re.Pattern]:
    src = (FRONT / "jobMessages.ts").read_text()
    block = src[src.index("JOB_MESSAGE_PATTERNS = ["):src.index("];", src.index("JOB_MESSAGE_PATTERNS = ["))]
    out = []
    for pattern in re.findall(r'^\s*"((?:[^"\\]|\\.)*)",', block, re.M):
        parts = [p for p in re.split(r"(\{\w+\})", pattern) if p]
        regex = ""
        for i, part in enumerate(parts):
            m = re.fullmatch(r"\{(\w+)\}", part)
            if not m:
                regex += re.escape(part)
            elif len(m.group(1)) == 1:  # a number
                regex += rf"(?:\d+(?:\.\d+)?|{VALUE})"
            else:  # a text
                regex += "(?:.+)$" if i == len(parts) - 1 else "(?:.+?)"
        lead = r"(?<!\w)" if re.match(r"[\w{]", pattern) else ""
        out.append(re.compile(lead + regex))
    assert len(out) > 50, "the patterns of jobMessages.ts were not found"
    return out


def _pl_keys() -> set[str]:
    src = (FRONT / "locales" / "pl.ts").read_text()
    return {m.group(1).replace('\\"', '"') for m in re.finditer(r'^\s*"((?:[^"\\]|\\.)*)"\s*:', src, re.M)}


def _constants(tree: ast.Module) -> dict[str, str]:
    """Module-level string constants (YIELDED, NOT_AVAILABLE, ...): their text goes into the result."""
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                value = ast.literal_eval(node.value)
            except ValueError:
                continue
            if isinstance(value, str):
                out[node.targets[0].id] = value
    return out


def _pieces(node, consts: dict[str, str]) -> list[str]:
    if isinstance(node, ast.JoinedStr):
        text = ""
        for v in node.values:
            if isinstance(v, ast.Constant):
                text += v.value
            else:
                inner = v.value
                name = inner.attr if isinstance(inner, ast.Attribute) else inner.id if isinstance(inner, ast.Name) else None
                text += consts.get(name, VALUE) if name else VALUE
        return [text]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    out = []
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, (ast.Lambda, ast.ListComp, ast.Dict, ast.Subscript)):
            out += _pieces(child, consts)
    return out


def _function_pieces(fn, consts) -> list[str]:
    returned, out = set(), []
    for n in ast.walk(fn):
        if isinstance(n, ast.Return) and n.value is not None:
            out += _pieces(n.value, consts)
            returned |= {x.id for x in ast.walk(n.value) if isinstance(x, ast.Name)}
    for n in ast.walk(fn):
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in returned for t in n.targets):
            out += _pieces(n.value, consts)
        elif isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name) and n.target.id in returned:
            out += _pieces(n.value, consts)
    return out


def _all_pieces() -> list[tuple[str, str]]:
    from app.services import ai, comicvine

    shared = _constants(ast.parse(Path(comicvine.__file__).read_text())) | {"PAUSED_BACKGROUND": "Waiting: background work is paused"}
    jobs_tree = ast.parse((APP / "jobs.py").read_text())
    consts = shared | _constants(jobs_tree)
    found: list[tuple[str, str]] = []
    for fn in ast.walk(jobs_tree):
        if not (isinstance(fn, ast.FunctionDef) and any(
                isinstance(d, ast.Call) and getattr(d.func, "id", "") == "handler" for d in fn.decorator_list)):
            continue
        found += [(f"jobs.{fn.name}", p) for p in _function_pieces(fn, consts)]
        for r in ast.walk(fn):
            if not (isinstance(r, ast.Return) and isinstance(r.value, ast.Call)
                    and isinstance(r.value.func, ast.Attribute) and isinstance(r.value.func.value, ast.Name)):
                continue
            path = APP / "services" / f"{r.value.func.value.id}.py"
            if not path.exists():
                continue
            tree = ast.parse(path.read_text())
            mod_consts = shared | _constants(tree)
            funcs = {f.name: f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)}
            todo, seen = [r.value.func.attr], set()
            while todo:
                name = todo.pop()
                if name in seen or name not in funcs:
                    continue
                seen.add(name)
                found += [(f"{path.stem}.{name}", p) for p in _function_pieces(funcs[name], mod_consts)]
                todo += [c.func.id for c in ast.walk(funcs[name]) if isinstance(c, ast.Call)
                         and isinstance(c.func, ast.Name) and c.func.id.startswith(("run", "_run"))]
    found.append(("jobs._run_claimed_files", f"{consts['DISK_AWAY']}: {VALUE}"))  # added to any job's message
    # the AI chain's stop message and summary end many AI results
    chain = ast.parse(Path(ai.__file__).read_text())
    for fn in ast.walk(chain):
        if isinstance(fn, ast.FunctionDef) and fn.name in ("stop_message", "summary"):
            found += [(f"ai.{fn.name}", p) for p in _function_pieces(fn, {})]
    return found


def _is_message(piece: str) -> bool:
    if piece in NOT_MESSAGES:
        return False
    if " " not in piece.strip() and (piece[:1].islower() or piece[:1] in "_" or not piece.strip()):
        return False  # a key, a setting or a job name ("comic_ids", "from_cv", "ai_fill")
    return True


def _untranslated(piece: str, patterns: list[re.Pattern], keys: set[str]) -> str:
    """What is left of ``piece`` after every pattern took its part ("" = all of it is translated)."""
    if piece in keys:
        return ""
    rest = piece
    for p in patterns:
        rest = p.sub("\x01", rest)
    rest = rest.replace(VALUE, "").replace("\x01", "")
    # jobMessage translates each "; " part that is a known sentence (failed items' reasons)
    rest = "; ".join("" if part in keys else part for part in rest.split("; "))
    return "" if re.fullmatch(r"[\s,.;:()—\-]*", rest) else rest


def test_the_walk_finds_the_results():
    pieces = {p for _, p in _all_pieces()}
    for known in ("Proposals: \x00", "New duplicate groups: \x00", ". \x00 file(s) still being copied",
                  "Dump book types: \x00 books asked, \x00 got a type from the AI"):
        assert known in pieces, known
    assert any(p.startswith("Book names: ") for p in pieces)


def test_every_job_result_is_translated():
    patterns, keys = _patterns(), _pl_keys()
    missing = sorted({f"{where}: {piece!r} -> left {rest!r}" for where, piece in _all_pieces() if _is_message(piece)
                      for rest in [_untranslated(piece, patterns, keys)] if rest})
    assert not missing, "job results without a pattern in jobMessages.ts or a key in pl.ts:\n" + "\n".join(missing)


@pytest.mark.parametrize("message", [
    "Files: 12, new/changed: 0, missing: 0, errors: 0. 2 file(s) still being copied",
    "Detected 0 of 0",
    "Book names: 5 books asked, 2 got a name from the AI (1 in the Dump, 1 renamed in the library), 1 failed",
])
def test_sample_job_results(message):
    assert _untranslated(message, _patterns(), _pl_keys()) == ""


def _unzip_reasons() -> list[str]:
    """Why a Dump ZIP was not unpacked (``unzip.UnzipError`` and the job's own reasons): its failed items."""
    tree = ast.parse((APP / "services" / "unzip.py").read_text())
    consts = _constants(tree)
    out = [p for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "UnzipError"
           for a in n.args for p in _pieces(a, consts)]
    jobs_tree = ast.parse((APP / "jobs.py").read_text())
    fn = next(f for f in ast.walk(jobs_tree) if isinstance(f, ast.FunctionDef) and f.name == "_dump_unzip")
    out += [p for n in ast.walk(fn) if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "error"
                                                                          for t in n.targets)
            for p in _pieces(n.value, consts) if p]
    return out


def test_the_reasons_a_zip_was_not_unpacked_are_translated_also_joined():
    """The failed items of the Dump ZIP job, shown as reasons joined with "; ", stayed English."""
    patterns, keys = _patterns(), _pl_keys()
    reasons = _unzip_reasons()
    assert "The ZIP is password-protected" in reasons and len(reasons) >= 10
    missing = sorted({r for r in reasons if _untranslated(r, patterns, keys)})
    assert not missing, "ZIP reasons without Polish:\n" + "\n".join(missing)
    joined = "The ZIP is password-protected; Not enough free space on the disk to unpack it (10 GB always stay free)"
    assert _untranslated(joined, patterns, keys) == ""
    # 0.90: the Admin sections live in pages/admin/ (lazy chunks) next to AdminPage.tsx
    admin = [FRONT / "pages" / "AdminPage.tsx", *sorted((FRONT / "pages" / "admin").glob("*.tsx"))]
    assert sum(p.read_text().count('.slice(0, 2).join("; "), t, serverText)}') for p in admin) == 1  # through jobMessage


def test_the_names_of_the_jobs_are_translated():
    from app import jobs

    # a name of one word is a key without quotes there ("Backup")
    missing = sorted({name for name in jobs.JOB_LABELS.values() if " " in name} - _pl_keys())
    assert not missing, "job names without Polish:\n" + "\n".join(missing)
