#!/usr/bin/env python3
"""Foto da árvore de arquivos e descarte do trabalho de um agente rejeitado.

  take LABEL --scope P [P...]       guarda a foto antes de um agente começar
  changed LABEL                     lista o que mudou desde a foto
  list                              lista as fotos e a aprovação da árvore atual
  discard LABEL                     devolve o escopo registrado ao estado da foto
  fingerprint                       identidade do conteúdo atual
  delivered                         confere se o último commit é igual ao que está no disco

O descarte copia tudo para `.harness/.state/quarantine/` antes de mexer em qualquer arquivo.
O índice e o histórico do git nunca são alterados: a foto usa um índice temporário.
Limites: um arquivo ignorado pelo git só tem a marca do conteúdo guardada, não o conteúdo;
um repositório git dentro deste não é fotografado por dentro nem descartado; uma pasta vazia
que já existia antes da foto é removida se o agente a usou (nenhum conteúdo se perde).
"""
import sys

sys.dont_write_bytecode = True

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from collections import namedtuple
from datetime import datetime, timezone
from pathlib import Path

LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
RESERVED_LABELS = ("tree", "-")
STATE_REL = ".harness/.state"
LEDGER = ".harness/failure-log.jsonl"
FINGERPRINT_EXCLUDE = (".harness/progress.md", LEDGER)
BIG_FILE = 10 * 1024 * 1024
# Files are read exactly as they are, whatever the machine's git settings say.
RAW_CONTENT = [part for setting in (
    "core.autocrlf=false", "core.attributesFile=/dev/null", "core.fileMode=true", "core.symlinks=true",
    "core.fsmonitor=false", "core.splitIndex=false", "core.sparseCheckout=false",
    "core.ignoreStat=false", "advice.addEmbeddedRepo=false",
) for part in ("-c", setting)]
GITLINK = "160000"
SYMLINK = "120000"
EXECUTABLE = "100755"
REGULAR = "100644"
FOLDER = "040000"
NESTED_REPO = "repo"
# Shown by `delivered`, after the paths.
DELIVERED_HINT = """\
O último commit não é igual ao que está no disco nestes arquivos. Causas prováveis:
- arquivo alterado ou novo, ainda sem commit: fazer o commit;
- arquivo marcado com assume-unchanged ou skip-worktree, que esconde a mudança do git status:
  `git update-index --no-assume-unchanged --no-skip-worktree <arquivo>` e um novo commit;
- permissão de execução diferente da que está no commit: `git update-index --chmod=+x <arquivo>` (ou `-x`) e um novo commit;
- arquivo com filtro do git, como LFS: o filtro troca o conteúdo na hora do commit."""

# status: A, M or D. mode and sha describe the version in the snapshot.
Change = namedtuple("Change", "status path mode sha ignored nested")


class HarnessError(Exception):
    """A refusal or a failure with a message for the owner."""


# --- shared helpers (loop_guard.py imports them) ---------------------------------

def repo_root():
    root = Path(__file__).resolve().parents[2]
    if (root / ".harness").is_dir():
        return root
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    if env and (Path(env) / ".harness").is_dir():
        return Path(env).resolve()
    raise HarnessError("não encontrei a pasta .harness do projeto")


def state_dir(root):
    env = os.environ.get("HARNESS_STATE_DIR")
    return Path(env).absolute() if env else Path(root) / STATE_REL


def now():
    env = os.environ.get("HARNESS_NOW")
    try:
        seconds = float(env) if env else datetime.now(timezone.utc).timestamp()
        return datetime.fromtimestamp(int(seconds), timezone.utc)
    except (ValueError, OverflowError, OSError) as error:
        raise HarnessError(f"HARNESS_NOW inválido: {env}") from error


def free_path(path):
    """The path itself, or the first `-2`, `-3`... variant that does not exist."""
    candidate, number = Path(path), 1
    while os.path.lexists(candidate):
        number += 1
        candidate = Path(f"{path}-{number}")
    return candidate


def read_state(path, valid):
    """The JSON object, or None when it is missing, unreadable or fails `valid`."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) and valid(data) else None


def write_state(path, data, valid):
    """Replace a state file in one step; a corrupt one is kept beside it first."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(path) and read_state(path, valid) is None:
        os.replace(path, free_path(f"{path}.corrupt-{now():%Y%m%dT%H%M%SZ}"))
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=1)
            stream.write("\n")
        os.replace(temp, path)
    except BaseException:
        os.unlink(temp)
        raise


# --- git and files ---------------------------------------------------------------

def git(root, *args, stdin=None, settings=RAW_CONTENT, **extra_env):
    """Output bytes of a git command that ignores the caller's GIT_DIR, index and the like."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GIT_") or k.startswith("GIT_CONFIG")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env.update(extra_env)
    done = subprocess.run(["git", "-C", str(root), *settings, *args], input=stdin or b"",
                          capture_output=True, env=env)
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip()
        raise HarnessError(f"git {args[0]} falhou: {detail or done.returncode}")
    return done.stdout


def require_toplevel(root):
    top = os.fsdecode(git(root, "rev-parse", "--show-toplevel").rstrip(b"\n"))
    if os.path.realpath(top) != os.path.realpath(root):
        raise HarnessError("a pasta do harness não está na raiz do repositório git")


def inside(path, parent):
    return path == parent or path.startswith(parent + "/")


def state_paths(root):
    """State locations inside the repository, relative to its root."""
    relative = os.path.relpath(os.path.realpath(state_dir(root)), os.path.realpath(root))
    outside = relative == "." or relative == ".." or relative.startswith("../")
    return [STATE_REL] if outside or relative == STATE_REL else [STATE_REL, relative]


def is_excluded(path, states):
    return "__pycache__" in path.split("/") or any(inside(path, s) for s in states)


def exclusion(path):
    """Pathspec that leaves a folder out of `git add`.

    The first letter goes in brackets because git refuses the whole command when a
    pathspec, even an exclusion, literally names an ignored folder.
    """
    rest = re.sub(r"([*?\[\\])", r"\\\1", path[1:])
    return f":(exclude,glob)[{path[0]}]{rest}/**"


def names(listing, states):
    """Paths of a NUL-separated git listing, without the harness state and bytecode."""
    paths = (os.fsdecode(name).rstrip("/") for name in listing.split(b"\0"))
    return {path for path in paths if path and not is_excluded(path, states)}


def file_mark(path):
    """Identity of an ignored file, or None when it is gone."""
    try:
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode):
            return "link:" + hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
        if stat.S_ISDIR(info.st_mode):
            return NESTED_REPO
        if info.st_size > BIG_FILE:
            return f"{info.st_size}:{info.st_mtime_ns}"
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def scan(root, base):
    """(tree id, {ignored path: mark}) of the files on disk now.

    `base` fills the temporary index first, so what it tracks stays visible even when a
    later .gitignore hides it. Contents go in byte for byte: attributes and line-ending
    conversion are off, or the restored file could differ from the one photographed. The one
    exception is a rule in .git/info/attributes, which git offers no way to turn off.
    """
    state = state_dir(root)
    state.mkdir(parents=True, exist_ok=True)
    states = state_paths(root)
    empty_tree = git(root, "hash-object", "-t", "tree", "--stdin").decode().strip()
    skip = [":(exclude,glob)**/__pycache__/**", *map(exclusion, states)]
    with tempfile.TemporaryDirectory(dir=state, prefix="index-") as folder:
        env = {"GIT_INDEX_FILE": os.path.join(folder, "index"), "GIT_ATTR_SOURCE": empty_tree,
               "GIT_ATTR_NOSYSTEM": "1"}
        list_ignored = ("ls-files", "--others", "--ignored", "--exclude-standard", "-z")
        if base:
            git(root, "read-tree", base, **env)
        git(root, "add", "-A", "--", ".", *skip, **env)
        listed = names(git(root, *list_ignored, **env), states)
        # Ignored but added by force to the real index: the owner's work, keep its content too.
        forced = listed & names(git(root, "ls-files", "-z"), states)
        if forced:
            git(root, "add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul",
                stdin=b"\0".join(map(os.fsencode, forced)), GIT_LITERAL_PATHSPECS="1", **env)
        tree = git(root, "write-tree", **env).decode().strip()
    marks = {}
    for path in listed - forced:
        mark = file_mark(root / path)
        if mark:
            marks[path] = mark
    return tree, marks


def changes_since(root, record):
    """Every difference between the snapshot and the disk, sorted by path."""
    tree, marks = scan(root, record["tree"])
    states = state_paths(root)
    before = record["ignored"]
    found = []
    fields = git(root, "diff-tree", "-r", "-z", "--no-renames", "--ignore-submodules=none",
                 record["tree"], tree).split(b"\0")
    for meta, name in zip(fields[::2], fields[1::2]):
        old_mode, new_mode, old_sha, _, status = meta.decode().lstrip(":").split(" ")
        path = os.fsdecode(name)
        if is_excluded(path, states):
            continue
        if status == "A" and path in before:
            # Ignored at the time of the snapshot, visible now: not a new file.
            marks[path] = file_mark(root / path)
            continue
        found.append(Change("M" if status == "T" else status, path, old_mode, old_sha,
                            False, GITLINK in (old_mode, new_mode)))
    for path, mark in marks.items():
        if before.get(path) != mark:
            found.append(Change("M" if path in before else "A", path, None, None,
                                True, mark == NESTED_REPO))
    return sorted(found, key=lambda change: change.path)


def visible_paths(root):
    """({tracked path: (mode, id) in the index}, {new non-ignored paths}), paths in bytes.

    A tracked path counts wherever it is. Among the new ones the harness state is left out:
    it changes with every verdict and is never delivered.
    """
    tracked = {}
    for entry in git(root, "ls-files", "-s", "-z").split(b"\0"):
        if entry:
            meta, path = entry.split(b"\t", 1)
            mode, identity, _ = meta.decode().split(" ")
            tracked[path] = (mode, identity)
    state = os.fsencode(STATE_REL) + b"/"
    listed = git(root, "ls-files", "-o", "--exclude-standard", "-z").split(b"\0")
    return tracked, {path for path in listed if path and not path.startswith(state)}


def disk_reader(root):
    """A function from a path in bytes to its (git mode, content) on disk, or None.

    The content comes straight from the disk: no index flag, attribute or filter applies.
    """
    base = os.fsencode(os.path.realpath(root))
    links = {}

    def through_link(path):
        """True when a folder of the path is a symlink: git does not see files behind it."""
        parent = os.path.dirname(path)
        if not parent:
            return False
        if parent not in links:
            links[parent] = os.path.islink(os.path.join(base, parent)) or through_link(parent)
        return links[parent]

    def read(path):
        full = os.path.join(base, path)
        try:
            mode = os.lstat(full).st_mode
            if through_link(path):
                return None
            if stat.S_ISLNK(mode):
                return SYMLINK, os.readlink(full)
            if stat.S_ISDIR(mode):
                return FOLDER, b""
            if stat.S_ISREG(mode):
                return EXECUTABLE if mode & stat.S_IXUSR else REGULAR, Path(os.fsdecode(full)).read_bytes()
        except (FileNotFoundError, NotADirectoryError):
            pass
        return None

    return read


def content_fingerprint(root):
    """64 hex characters that depend only on the files on disk, not on commits or the index.

    Covers every tracked file and the new non-ignored ones, except the two ledgers in
    FINGERPRINT_EXCLUDE. A submodule counts by its recorded commit.
    """
    tracked, new = visible_paths(root)
    read = disk_reader(root)
    kinds = {SYMLINK: b"l", EXECUTABLE: b"x", REGULAR: b"f"}
    total = hashlib.sha256()
    for path in sorted({*tracked, *new} - {os.fsencode(name) for name in FINGERPRINT_EXCLUDE}):
        mode, content = read(path) or (None, b"")
        recorded_mode, recorded = tracked.get(path, (None, ""))
        if mode == FOLDER and recorded_mode == GITLINK:
            total.update(b"g " + recorded.encode() + b" " + path + b"\n")
        elif mode in kinds:
            digest = hashlib.sha256(content).hexdigest().encode()
            total.update(kinds[mode] + b" " + digest + b" " + path + b"\n")
    return total.hexdigest()


def submodule_differs(folder, commit):
    """Paths that make a submodule on disk differ from its recorded commit; "" is the folder itself."""
    if not os.path.lexists(os.path.join(folder, ".git")):
        return [""] if os.listdir(folder) else []
    if git(folder, "rev-parse", "HEAD").decode().strip() != commit:
        return [""]
    return ["/" + path for path in delivered_differs(folder)]


def equal_after_conversion(root, expected):
    """The paths of {path: id in HEAD} that git's own conversion of the disk file turns into that id.

    Line endings, `ident` and `working-tree-encoding` are normal git features. A path with a
    `filter` attribute never counts: the filter is an outside program and could hide anything.
    Both commands use the repository's real settings, so they see the same attributes.
    """
    if not expected:
        return set()
    fields = git(root, "check-attr", "-z", "--stdin", "filter", settings=(),
                 stdin=b"".join(path + b"\0" for path in expected)).split(b"\0")
    plain = [path for path, value in zip(fields[::3], fields[2::3]) if value == b"unspecified"]
    if not plain:
        return set()
    quoted = [path.replace(b"\\", b"\\\\").replace(b'"', b'\\"').replace(b"\n", b"\\n") for path in plain]
    found = git(root, "hash-object", "--stdin-paths", settings=(),
                stdin=b"".join(b'"' + path + b'"\n' for path in quoted)).decode().split()
    return {path for path, identity in zip(plain, found) if identity == expected[path]}


def delivered_differs(root):
    """Paths, at most 20, where the commit HEAD is not what is on disk; empty when equal.

    `git status` can be empty while they differ: index flags, filters and core.fileMode hide it.
    A difference that comes only from git's built-in conversion (such as CRLF) does not count.
    """
    require_toplevel(root)
    try:
        head = git(root, "rev-parse", "--verify", "--quiet", "HEAD^{tree}").decode().strip()
    except HarnessError:
        return ["<sem commit>"]
    delivered = {}
    for entry in git(root, "ls-tree", "-r", "-z", "--full-tree", head).split(b"\0"):
        if entry:
            meta, path = entry.split(b"\t", 1)
            mode, _, identity = meta.decode().split(" ")
            delivered[path] = (mode, identity)
    algorithm = hashlib.sha256 if len(head) == 64 else hashlib.sha1
    tracked, new = visible_paths(root)
    read = disk_reader(root)
    differing, only_content = [], {}
    for path in sorted({*delivered, *tracked, *new}):
        found, expected, name = read(path), delivered.get(path), os.fsdecode(path)
        if found and found[0] == FOLDER and expected and expected[0] == GITLINK:
            differing += [name + rest for rest in submodule_differs(os.path.join(root, name), expected[1])]
            continue
        if found:
            mode, content = found
            found = (mode, algorithm(b"blob %d\0" % len(content) + content).hexdigest())
        if found != expected:
            differing.append(name)
            if found and expected and found[0] == expected[0] and found[0] in (REGULAR, EXECUTABLE):
                only_content[path] = expected[1]
    converted = {os.fsdecode(path) for path in equal_after_conversion(root, only_content)}
    return [name for name in differing if name not in converted][:20]


# --- records and verdicts --------------------------------------------------------

def valid_record(data):
    scope, ignored = data.get("scope"), data.get("ignored")
    return (isinstance(data.get("label"), str)
            and isinstance(data.get("takenAt"), str)
            and isinstance(data.get("tree"), str)
            and re.fullmatch(r"[0-9a-f]{40,64}", data["tree"]) is not None
            and isinstance(scope, list) and bool(scope)
            and all(isinstance(p, str) and p and not p.startswith("/")
                    and not {"", ".", ".."} & set(p.split("/")) for p in scope)
            and isinstance(ignored, dict)
            and (data.get("discardedAt") is None or isinstance(data["discardedAt"], str)))


def valid_verdicts(data):
    entries = data.get("verdicts")
    return isinstance(entries, list) and all(
        isinstance(e, dict) and isinstance(e.get("label"), str) and isinstance(e.get("verdict"), str)
        for e in entries)


def record_path(root, label):
    return state_dir(root) / "snapshots" / f"{label}.json"


def load_record(root, label):
    record = read_state(record_path(root, label), valid_record)
    if record is None:
        raise HarnessError(f"foto desconhecida ou ilegível: {label}")
    return record


def verdicts_path(root):
    return state_dir(root) / "verdicts.json"


def load_verdicts(root):
    data = read_state(verdicts_path(root), valid_verdicts)
    return data["verdicts"] if data else []


def latest_verdict(verdicts, label):
    return next((e for e in reversed(verdicts) if e["label"] == label), None)


def is_tree_pass(entry):
    return entry["label"] == "tree" and entry["verdict"] == "PASS"


def approval_problem(root, verdicts):
    """Why the supervisor's approval does not hold for the current content, or None when it holds.

    (kind, entry): `pending`, a REJECT not discarded yet; `missing`, no PASS for `tree`;
    `contradicted`, a later verdict that is not PASS; `changed`, other content than the approved.
    """
    for entry in {e["label"]: e for e in verdicts}.values():
        if entry["verdict"] == "REJECT" and entry.get("discarded") is not True:
            return "pending", entry
    newest = max((i for i, e in enumerate(verdicts) if is_tree_pass(e)), default=None)
    if newest is None:
        return "missing", None
    for entry in verdicts[newest + 1:]:
        if entry["verdict"] != "PASS":
            return "contradicted", entry
    if verdicts[newest].get("fingerprint") != content_fingerprint(root):
        return "changed", verdicts[newest]
    return None


def tree_approval(root, verdicts):
    """The state of the supervisor's approval, in three words."""
    if not any(map(is_tree_pass, verdicts)):
        return "sem aprovação"
    return "aprovação vencida" if approval_problem(root, verdicts) else "aprovado para o conteúdo atual"


# --- scope -----------------------------------------------------------------------

def normalize_scope(root, paths):
    """Paths relative to the root, or a refusal."""
    root = Path(root).resolve()
    forbidden = [".git", *state_paths(root)]
    result = set()
    for raw in paths:
        if not raw.strip() or "\0" in raw:
            raise HarnessError("escopo recusado: caminho vazio")
        full = root / raw
        real = full.resolve()
        # Only the parent is resolved: a symlink in the scope means the link, not its target.
        place = real if full.name in ("", "..") else full.parent.resolve() / full.name
        for candidate in (place, real):
            if candidate == root:
                raise HarnessError(f"escopo recusado, é a raiz do repositório: {raw}")
            if root not in candidate.parents:
                raise HarnessError(f"escopo recusado, fica fora do repositório: {raw}")
            relative = candidate.relative_to(root).as_posix()
            if any(inside(relative, path) for path in forbidden):
                raise HarnessError(f"escopo recusado, é área interna do git ou do harness: {raw}")
        result.add(place.relative_to(root).as_posix())
    return sorted(result)


def in_scope(path, scope):
    return any(inside(path, item) for item in scope)


# --- commands --------------------------------------------------------------------

def shown(path):
    """The path on one line, whatever its name has."""
    return path.replace("\\", "\\\\").replace("\n", "\\n").replace("\t", "\\t").replace("\r", "\\r")


def take(root, label, paths):
    scope = normalize_scope(root, paths)
    require_toplevel(root)
    target = record_path(root, label)
    if read_state(target, valid_record) is not None:
        raise HarnessError(f"a etiqueta {label} já tem uma foto; use outra etiqueta")
    try:
        head = git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}").decode().strip()
    except HarnessError:
        head = None
    tree, ignored = scan(root, head)
    write_state(target, {
        "version": 1, "label": label, "tree": tree, "head": head, "scope": scope,
        "takenAt": f"{now():%Y-%m-%dT%H:%M:%SZ}", "ignored": ignored, "discardedAt": None,
    }, valid_record)
    print(f"foto {label}: {tree}")


def changed(root, label):
    record = load_record(root, label)
    require_toplevel(root)
    found = changes_since(root, record)
    for change in found:
        status = f"ignored:{change.status}" if change.ignored else change.status
        place = "dentro" if in_scope(change.path, record["scope"]) else "fora"
        print(f"{status}\t{place}\t{shown(change.path)}")
    if not found:
        print("sem mudanças")


def list_snapshots(root):
    verdicts = load_verdicts(root)
    records = []
    for path in (state_dir(root) / "snapshots").glob("*.json"):
        record = read_state(path, valid_record)
        if record is None:
            print(f"aviso: foto ilegível, tratada como inexistente: {path.name}", file=sys.stderr)
        else:
            records.append(record)
    if not records:
        print("sem fotos")
    for record in sorted(records, key=lambda r: (r["takenAt"], r["label"])):
        verdict = latest_verdict(verdicts, record["label"])
        print("\t".join([
            record["label"], record["takenAt"], ",".join(shown(p) for p in record["scope"]),
            verdict["verdict"] if verdict else "-",
            "descartado" if record["discardedAt"] else "ativo"]))
    whole = latest_verdict(verdicts, "tree")
    print("\t".join(["tree", "-", "-", whole["verdict"] if whole else "-",
                     tree_approval(root, verdicts)]))


def is_real_dir(path):
    return os.path.isdir(path) and not os.path.islink(path)


def check_safe(root, removals, restores):
    """Refuse, before anything is touched, a discard that would write outside its paths."""
    gone = set(removals)
    for path in removals + [change.path for change in restores]:
        parent = os.path.dirname(path)
        while parent:
            if os.path.lexists(root / parent) and not is_real_dir(root / parent) and parent not in gone:
                raise HarnessError(f"descarte recusado, {shown(parent)} deixou de ser uma pasta: {shown(path)}")
            parent = os.path.dirname(parent)
    for change in restores:
        if not is_real_dir(root / change.path):
            continue
        for folder, names, files in os.walk(root / change.path):
            links = [name for name in names if os.path.islink(os.path.join(folder, name))]
            for name in files + links:
                path = os.path.relpath(os.path.join(folder, name), root)
                if path not in gone:
                    raise HarnessError(f"descarte recusado, {shown(change.path)} virou uma pasta "
                                       f"com arquivo que não pode sair: {shown(path)}")
    if restores:
        wanted = "\n".join(change.sha for change in restores).encode() + b"\n"
        if b" missing" in git(root, "cat-file", "--batch-check", stdin=wanted):
            raise HarnessError("descarte recusado: o git já não tem o conteúdo guardado nesta foto")


def remove_empty_parents(root, path, scope):
    parent = os.path.dirname(path)
    while parent and in_scope(parent, scope):
        try:
            os.rmdir(root / parent)
        except OSError:
            return
        parent = os.path.dirname(parent)


def restore(root, change):
    """Write the snapshot version beside the target and move it into place."""
    target = root / change.path
    content = git(root, "cat-file", "blob", change.sha)
    if is_real_dir(target):
        for folder, _, _ in os.walk(target, topdown=False):
            os.rmdir(folder)
    target.parent.mkdir(parents=True, exist_ok=True)
    folder = tempfile.mkdtemp(dir=target.parent, prefix=".harness-restore-")
    try:
        temp = os.path.join(folder, "file")
        if change.mode == SYMLINK:
            os.symlink(os.fsdecode(content), temp)
        else:
            Path(temp).write_bytes(content)
            regular = os.path.lexists(target) and not target.is_symlink()
            mode = stat.S_IMODE(os.lstat(target).st_mode) & ~0o111 if regular else 0o644
            if change.mode == "100755":
                mode |= 0o100 | (mode & 0o044) >> 2
            os.chmod(temp, mode)
        os.replace(temp, target)
    finally:
        shutil.rmtree(folder)


def mark_verdict(root, label):
    data = read_state(verdicts_path(root), valid_verdicts)
    entry = latest_verdict(data["verdicts"], label) if data else None
    if entry and entry["verdict"] == "REJECT" and not entry.get("discarded"):
        entry["discarded"] = True
        write_state(verdicts_path(root), data, valid_verdicts)


def discard(root, label):
    record = load_record(root, label)
    if record["discardedAt"]:
        raise HarnessError(f"{label} já foi descartado em {record['discardedAt']}; "
                           "um segundo descarte apagaria trabalho posterior")
    require_toplevel(root)
    scope = record["scope"]
    untouched, removals, restores = [], [], []
    for change in changes_since(root, record):
        if not in_scope(change.path, scope):
            untouched.append(f"fora do escopo, intacto: {shown(change.path)}")
        elif change.path == LEDGER:
            untouched.append(f"diário de falhas, intacto: {shown(change.path)}")
        elif change.nested:
            untouched.append(f"repositório git interno, intacto: {shown(change.path)}")
        elif change.ignored or change.status == "A":
            removals.append(change)
        else:
            restores.append(change)
    check_safe(root, [change.path for change in removals], restores)

    handled = sorted(removals + restores, key=lambda change: change.path)
    at = now()
    quarantine = free_path(state_dir(root) / "quarantine" / f"{at:%Y%m%dT%H%M%SZ}-{label}")
    quarantine.mkdir(parents=True)
    for change in handled:
        if change.status != "D":
            copy = quarantine / change.path
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / change.path, copy, follow_symlinks=False)
    # A discarded file may itself be called manifest.json: its copy keeps the name.
    manifest = free_path(quarantine / "manifest.json")
    manifest.write_text(json.dumps({
        "label": label, "at": f"{at:%Y-%m-%dT%H:%M:%SZ}",
        "paths": [change.path for change in handled]}, indent=1) + "\n", encoding="utf-8")

    # Printed only at the end: a closed output pipe must not stop a discard halfway.
    lines = []
    try:
        for change in removals:
            os.unlink(root / change.path)
            lines.append(f"{'quarentena (ignorado)' if change.ignored else 'removido'}: {shown(change.path)}")
            if change.ignored and change.status == "M":
                lines.append(f"sem versão anterior guardada: {shown(change.path)}")
        for change in removals:
            remove_empty_parents(root, change.path, scope)
        for change in restores:
            restore(root, change)
            lines.append(f"restaurado: {shown(change.path)}")
    except (OSError, HarnessError) as error:
        raise HarnessError(f"descarte interrompido ({error}); as cópias estão em {quarantine}") from error

    record["discardedAt"] = f"{at:%Y-%m-%dT%H:%M:%SZ}"
    write_state(record_path(root, label), record, valid_record)
    mark_verdict(root, label)
    place = os.path.relpath(quarantine, root) if root in quarantine.parents else quarantine
    print("\n".join(lines + untouched + [f"descartado: {len(handled)} arquivo(s), cópia em {place}"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Foto da árvore de arquivos e descarte por escopo.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("take", "guarda uma foto"), ("changed", "lista o que mudou desde a foto"),
                       ("discard", "devolve o escopo ao estado da foto")):
        command = commands.add_parser(name, help=text)
        command.add_argument("label", help="etiqueta da foto")
        if name == "take":
            command.add_argument("--scope", nargs="+", action="extend", required=True,
                                 metavar="CAMINHO", help="arquivos ou pastas, a partir da raiz")
    commands.add_parser("list", help="lista as fotos e a aprovação atual")
    commands.add_parser("fingerprint", help="mostra a identidade do conteúdo atual")
    commands.add_parser("delivered", help="confere se o último commit é igual ao disco")
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="surrogateescape")
    try:
        label = getattr(args, "label", None)
        if args.command == "take" and label in RESERVED_LABELS:
            raise HarnessError("etiqueta reservada")
        if label is not None and not LABEL_RE.fullmatch(label):
            raise HarnessError(f"etiqueta inválida: {shown(label)}")
        root = repo_root()
        if args.command == "take":
            take(root, label, args.scope)
        elif args.command == "changed":
            changed(root, label)
        elif args.command == "discard":
            discard(root, label)
        elif args.command == "list":
            list_snapshots(root)
        elif args.command == "delivered":
            differing = delivered_differs(root)
            print("\n".join([*map(shown, differing), DELIVERED_HINT]) if differing else "entrega igual ao disco")
            return 1 if differing else 0
        else:
            print(content_fingerprint(root))
    except (HarnessError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
