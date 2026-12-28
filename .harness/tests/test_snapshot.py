#!/usr/bin/env python3
"""Testes de .harness/bin/snapshot.py em repositórios temporários."""
import sys

sys.dont_write_bytecode = True

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "snapshot.py"
sys.path.insert(0, str(SCRIPT.parent))

import snapshot

NOW = 1_767_225_600  # 2026-01-01T00:00:00Z
QUARANTINE = "quarantine/20260101T000000Z-x"


def clean_env():
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("HARNESS_", "GIT_")) and k != "CLAUDE_PROJECT_DIR"}
    for who in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{who}_NAME"], env[f"GIT_{who}_EMAIL"] = "Teste", "teste@example.invalid"
    # The machine's own git settings (signing, hooks, filters) stay out of the tests.
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return env


class SnapshotTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """One committed repository, copied for each test: they all change it."""
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        maker = cls()
        maker.base = Path(folder.name).resolve()
        cls.model = maker.make_repo("model")

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.state = self.base / "state"
        self.root = self.base / "repo"
        shutil.copytree(self.model, self.root, symlinks=True)

    def make_repo(self, name, commit=True):
        root = self.base / name
        (root / ".harness/bin").mkdir(parents=True)
        shutil.copy2(SCRIPT, root / ".harness/bin/snapshot.py")
        self.root = root
        self.write(".gitignore", "*.log\n__pycache__/\n")
        self.write(".harness/progress.md", "agora\n")
        self.write(".harness/failure-log.jsonl", "")
        self.write("src/a.txt", "a1\n")
        self.write("src/b.txt", "b1\n")
        self.write("docs/d.txt", "d1\n")
        self.git("init", "-q", "--template=", "-b", "claude/x")
        if commit:
            self.git("add", "-A")
            self.git("commit", "-q", "-m", "base")
        return root

    def write(self, path, content):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="")
        return target

    def read(self, path):
        return (self.root / path).read_bytes().decode("utf-8")

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True,
                              text=True, env=clean_env()).stdout

    def snap(self, *args, state=None, now=NOW, **extra):
        """One command, run by the script's own main() in this process: a new Python each time is slow."""
        env = {**clean_env(), "HARNESS_STATE_DIR": str(state or self.state), "HARNESS_NOW": str(now), **extra}
        out, err = (io.TextIOWrapper(io.BytesIO(), encoding="utf-8") for _ in range(2))
        with (mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out),
              contextlib.redirect_stderr(err), mock.patch.object(snapshot, "repo_root", return_value=self.root)):
            try:
                code = snapshot.main(args)
            except SystemExit as stop:
                code = stop.code
        texts = []
        for stream in (out, err):
            stream.flush()
            texts.append(stream.buffer.getvalue().decode("utf-8", "surrogateescape"))
        return subprocess.CompletedProcess(args, code, *texts)

    def ok(self, *args, **kwargs):
        done = self.snap(*args, **kwargs)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines()

    def refused(self, *args, **kwargs):
        done = self.snap(*args, **kwargs)
        self.assertEqual((done.returncode, done.stdout), (1, ""), done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        return done.stderr

    def fingerprint(self):
        (value,) = self.ok("fingerprint")
        self.assertRegex(value, r"^[0-9a-f]{64}$")
        return value

    def write_verdicts(self, *entries):
        self.state.mkdir(exist_ok=True)
        path = self.state / "verdicts.json"
        path.write_text(json.dumps({"version": 1, "verdicts": [
            {"label": label, "verdict": verdict, "layer": "none", "reason": "r", "at": "t",
             "discarded": False, "agentId": "a", "fingerprint": mark} for label, verdict, mark in entries]}),
            encoding="utf-8")
        return path

    def files(self):
        """Every file of the repository outside .git, with its content."""
        return {p.relative_to(self.root).as_posix(): os.readlink(p) if p.is_symlink() else p.read_bytes()
                for p in self.root.rglob("*")
                if (p.is_symlink() or p.is_file()) and ".git" not in p.relative_to(self.root).parts}

    def test_script_finds_its_own_repository(self):
        """The real script, as a command, from another folder and with the default state folder."""
        def command(*args):
            return subprocess.run([sys.executable, str(self.root / ".harness/bin/snapshot.py"), *args],
                                  capture_output=True, text=True, env=clean_env(), cwd=self.base)
        done = command("take", "x", "--scope", "src")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertTrue((self.root / ".harness/.state/snapshots/x.json").is_file())
        self.write("src/a.txt", "a2\n")
        self.assertEqual(command("changed", "x").stdout, "M\tdentro\tsrc/a.txt\n")
        done = command("take", "x", "--scope", "src")
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("já tem uma foto", done.stderr)
        self.assertEqual(command("take", "x").returncode, 2)

    # --- take, changed, list ---

    def test_take_does_not_touch_real_index(self):
        self.write("src/a.txt", "staged\n")
        self.git("add", "src/a.txt")
        self.write("src/a.txt", "staged and edited\n")
        self.write("src/new.txt", "n\n")
        status = self.git("status", "--porcelain")
        index = (self.root / ".git/index").read_bytes()
        (line,) = self.ok("take", "x", "--scope", "src")
        self.assertRegex(line, r"^foto x: [0-9a-f]{40}$")
        self.write("src/new.txt", "changed\n")
        self.ok("changed", "x")
        self.ok("discard", "x")
        self.ok("fingerprint")
        self.assertEqual((self.root / ".git/index").read_bytes(), index)
        self.assertEqual(self.git("status", "--porcelain"), status)
        self.assertEqual([p.name for p in self.state.glob("index-*")], [])

    def test_caller_git_variables_are_ignored(self):
        other = self.base / "other-index"
        self.ok("take", "x", "--scope", "src", GIT_INDEX_FILE=str(other), GIT_DIR=str(self.base / "nada"))
        self.assertFalse(other.exists())

    def test_changed_lists_add_modify_delete_and_marks_scope(self):
        self.ok("take", "x", "--scope", "src")
        self.assertEqual(self.ok("changed", "x"), ["sem mudanças"])
        self.write("src/a.txt", "a2\n")
        (self.root / "src/b.txt").unlink()
        self.write("src/c.txt", "c\n")
        self.write("srcfile.txt", "prefixo igual, fora\n")
        self.write("docs/d.txt", "d2\n")
        self.write("docs/x.log", "log\n")
        self.assertEqual(self.ok("changed", "x"), [
            "M\tfora\tdocs/d.txt", "ignored:A\tfora\tdocs/x.log", "M\tdentro\tsrc/a.txt",
            "D\tdentro\tsrc/b.txt", "A\tdentro\tsrc/c.txt", "A\tfora\tsrcfile.txt"])

    def test_changed_sees_work_already_committed(self):
        self.ok("take", "x", "--scope", "src")
        self.write("src/a.txt", "a2\n")
        self.git("commit", "-qam", "agente")
        self.assertEqual(self.ok("changed", "x"), ["M\tdentro\tsrc/a.txt"])
        self.ok("discard", "x")
        self.assertEqual(self.read("src/a.txt"), "a1\n")

    def test_list_shows_labels_verdicts_and_tree_line(self):
        self.assertEqual(self.ok("list"), ["sem fotos", "tree\t-\t-\t-\tsem aprovação"])
        self.ok("take", "b", "--scope", "src")
        self.ok("take", "a", "--scope", "src", "docs/d.txt", now=NOW + 60)
        self.ok("discard", "b")
        self.write_verdicts(("a", "FAIL", ""), ("a", "PASS", ""))
        self.assertEqual(self.ok("list"), [
            "b\t2026-01-01T00:00:00Z\tsrc\t-\tdescartado",
            "a\t2026-01-01T00:01:00Z\tdocs/d.txt,src\tPASS\tativo",
            "tree\t-\t-\t-\tsem aprovação"])

    def test_list_tree_approval(self):
        mark = self.fingerprint()
        approved = "tree\t-\t-\tPASS\taprovado para o conteúdo atual"
        expired = "tree\t-\t-\tPASS\taprovação vencida"
        for entries, line in (
                ([("tree", "PASS", mark)], approved),
                ([("tree", "FAIL", mark), ("a", "FAIL", mark), ("tree", "PASS", mark)], approved),
                ([("tree", "PASS", mark), ("a", "PASS", mark)], approved),
                ([("tree", "PASS", "0" * 64)], expired),
                ([("tree", "PASS", mark), ("tree", "PASS", "0" * 64)], expired),
                ([("tree", "PASS", mark), ("a", "FAIL", mark)], expired),
                ([("tree", "PASS", mark), ("-", "UNKNOWN", mark)], expired),
                ([("a", "REJECT", mark), ("tree", "PASS", mark)], expired),
                ([("tree", "PASS", mark), ("tree", "FAIL", mark)], "tree\t-\t-\tFAIL\taprovação vencida"),
                ([("tree", "FAIL", mark)], "tree\t-\t-\tFAIL\tsem aprovação")):
            with self.subTest(entries=[entry[:2] for entry in entries]):
                self.write_verdicts(*entries)
                self.assertEqual(self.ok("list"), ["sem fotos", line])
        self.write_verdicts(("tree", "PASS", mark))
        self.write("src/a.txt", "a2\n")
        self.assertEqual(self.ok("list")[-1], expired)

    # --- discard ---

    def test_discard_restores_modified_removes_added_recovers_deleted(self):
        self.ok("take", "x", "--scope", "src")
        before = self.files()
        self.write("src/a.txt", "a2\n")
        (self.root / "src/b.txt").unlink()
        self.write("src/novo/fundo/c.txt", "c\n")
        self.assertEqual(self.ok("discard", "x"), [
            "removido: src/novo/fundo/c.txt", "restaurado: src/a.txt", "restaurado: src/b.txt",
            f"descartado: 3 arquivo(s), cópia em {self.state / QUARANTINE}"])
        self.assertEqual(self.files(), before)
        self.assertFalse((self.root / "src/novo").exists())

    def test_discard_keeps_uncommitted_work_from_before_the_snapshot(self):
        self.write("src/a.txt", "trabalho do dono\n")
        self.write("src/dono.txt", "arquivo novo do dono\n")
        self.write("src/dono.log", "ignorado do dono\n")
        self.write("src/parado.txt", "o agente não toca\n")
        (self.root / "src/b.txt").unlink()
        self.ok("take", "x", "--scope", "src")
        before = self.files()
        self.write("src/a.txt", "agente\n")
        self.write("src/dono.txt", "agente\n")
        self.write("src/b.txt", "agente recriou\n")
        self.ok("discard", "x")
        self.assertEqual(self.files(), before)

    def test_discard_keeps_earlier_files_when_the_ignore_list_changes(self):
        self.write("src/dono.log", "ignorado do dono\n")
        self.write("src/dono.txt", "não ignorado do dono\n")
        self.ok("take", "x", "--scope", "src", ".gitignore")
        before = self.files()
        self.write(".gitignore", "*.txt\n__pycache__/\n")
        self.write("src/escondido.txt", "do agente\n")
        self.assertEqual(self.ok("changed", "x"), ["M\tdentro\t.gitignore", "ignored:A\tdentro\tsrc/escondido.txt"])
        self.ok("discard", "x")
        self.assertEqual(self.files(), before)

    def test_discard_keeps_earlier_ignored_file_that_was_committed_by_force(self):
        self.write("src/dono.log", "do dono\n")
        self.ok("take", "x", "--scope", "src")
        self.git("add", "-f", "src/dono.log")
        self.git("commit", "-qm", "agente")
        self.assertEqual(self.ok("changed", "x"), ["sem mudanças"])
        self.ok("discard", "x")
        self.assertEqual(self.read("src/dono.log"), "do dono\n")

    def test_discard_recovers_ignored_file_staged_by_force(self):
        self.write("src/dono.log", "do dono\n")
        self.git("add", "-f", "src/dono.log")
        self.ok("take", "x", "--scope", "src")
        self.write("src/dono.log", "agente\n")
        self.ok("discard", "x")
        self.assertEqual(self.read("src/dono.log"), "do dono\n")

    def test_discard_restores_exact_bytes_despite_git_attributes(self):
        self.write(".gitattributes", "* text=auto\n")
        self.write("src/windows.txt", "um\r\ndois\r\n")
        self.ok("take", "x", "--scope", "src")
        self.write("src/windows.txt", "agente\n")
        self.ok("discard", "x")
        self.assertEqual(self.read("src/windows.txt"), "um\r\ndois\r\n")

    def test_discard_leaves_out_of_scope_paths(self):
        self.ok("take", "x", "--scope", "src/a.txt")
        self.write("src/a.txt", "a2\n")
        self.write("src/a.txt.bak", "vizinho\n")
        self.write("docs/d.txt", "d2\n")
        self.write("docs/novo.txt", "n\n")
        self.write("docs/novo.log", "n\n")
        (self.root / "src/b.txt").unlink()
        lines = self.ok("discard", "x")
        self.assertEqual(lines[:-1], ["restaurado: src/a.txt"] + [f"fora do escopo, intacto: {path}" for path in (
            "docs/d.txt", "docs/novo.log", "docs/novo.txt", "src/a.txt.bak", "src/b.txt")])
        self.assertEqual((self.read("src/a.txt"), self.read("docs/d.txt")), ("a1\n", "d2\n"))
        self.assertTrue((self.root / "docs/novo.txt").exists() and (self.root / "docs/novo.log").exists())
        self.assertTrue((self.root / "src/a.txt.bak").exists())
        self.assertFalse((self.root / "src/b.txt").exists())

    def test_quarantine_has_copy_and_manifest(self):
        self.ok("take", "x", "--scope", "src", "manifest.json")
        self.write("src/a.txt", "a2\n")
        self.write("src/sub/c.txt", "c\n")
        (self.root / "src/b.txt").unlink()
        self.write("manifest.json", "do agente\n")
        self.ok("discard", "x")
        folder = self.state / QUARANTINE
        self.assertEqual((folder / "src/a.txt").read_text(), "a2\n")
        self.assertEqual((folder / "src/sub/c.txt").read_text(), "c\n")
        self.assertEqual((folder / "manifest.json").read_text(), "do agente\n")
        self.assertEqual(json.loads((folder / "manifest.json-2").read_text()), {
            "label": "x", "at": "2026-01-01T00:00:00Z",
            "paths": ["manifest.json", "src/a.txt", "src/b.txt", "src/sub/c.txt"]})
        self.ok("take", "y", "--scope", "src")
        self.ok("discard", "y")
        self.assertEqual(json.loads((self.state / "quarantine/20260101T000000Z-y/manifest.json").read_text())["paths"], [])

    def test_ignored_new_file_reported_and_quarantined(self):
        self.write("src/velho.log", "antes\n")
        self.write("src/parado.log", "igual\n")
        self.ok("take", "x", "--scope", "src")
        self.write("src/novo.log", "n\n")
        self.write("src/velho.log", "depois\n")
        self.assertEqual(self.ok("changed", "x"),
                         ["ignored:A\tdentro\tsrc/novo.log", "ignored:M\tdentro\tsrc/velho.log"])
        self.assertEqual(self.ok("discard", "x")[:-1], [
            "quarentena (ignorado): src/novo.log", "quarentena (ignorado): src/velho.log",
            "sem versão anterior guardada: src/velho.log"])
        self.assertEqual((self.state / QUARANTINE / "src/velho.log").read_text(), "depois\n")
        self.assertEqual((self.state / QUARANTINE / "src/novo.log").read_text(), "n\n")
        self.assertFalse((self.root / "src/novo.log").exists() or (self.root / "src/velho.log").exists())
        self.assertEqual(self.read("src/parado.log"), "igual\n")

    def test_state_and_pycache_excluded(self):
        for ignore in ("*.log\n", "*.log\n.harness/.state/\noutro*/\n__pycache__/\n", ".harness/\n"):
            for state in (self.root / ".harness/.state", self.root / ".harness/outro-[estado]"):
                with self.subTest(ignore=ignore, state=state.name):
                    self.write(".gitignore", ignore)
                    self.ok("take", "x", "--scope", ".harness", "src", state=state)
                    self.write("src/__pycache__/a.pyc", "bytecode")
                    (state / "loop-r.json").write_text("{}")
                    self.assertEqual(self.ok("changed", "x", state=state), ["sem mudanças"])
                    self.write("src/a.txt", "a2\n")
                    self.assertIn("descartado: 1 arquivo(s), cópia em .harness/",
                                  self.ok("discard", "x", state=state)[-1])
                    self.assertEqual(self.read("src/a.txt"), "a1\n")
                    self.assertTrue((state / "loop-r.json").exists())
                    self.assertTrue((self.root / "src/__pycache__/a.pyc").exists())
                    shutil.rmtree(state)
                    shutil.rmtree(self.root / "src/__pycache__")

    def test_exec_bit_and_symlink_restored(self):
        script = self.write("src/run.sh", "echo\n")
        script.chmod(0o755)
        link = self.root / "src/link"
        link.symlink_to("a.txt")
        self.ok("take", "x", "--scope", "src")
        script.chmod(0o644)
        (self.root / "src/a.txt").chmod(0o755)
        link.unlink()
        link.write_text("virou arquivo\n")
        self.ok("discard", "x")
        self.assertTrue(os.access(script, os.X_OK))
        self.assertFalse((self.root / "src/a.txt").stat().st_mode & 0o111)
        self.assertEqual(os.readlink(link), "a.txt")
        self.assertEqual(self.read("src/a.txt"), "a1\n")

    def test_file_and_folder_swapped_are_restored(self):
        self.write("src/pasta/x.txt", "x\n")
        self.ok("take", "x", "--scope", "src")
        before = self.files()
        (self.root / "src/a.txt").unlink()
        self.write("src/a.txt/dentro.txt", "agente\n")
        (self.root / "src/a.txt/vazia").mkdir()
        shutil.rmtree(self.root / "src/pasta")
        (self.root / "src/pasta").symlink_to(self.base)
        self.ok("discard", "x")
        self.assertEqual(self.files(), before)
        self.assertFalse((self.root / "src/pasta").is_symlink())

    def test_discard_never_writes_through_a_symlink(self):
        self.write("src/pasta/x.txt", "x\n")
        self.ok("take", "x", "--scope", "src/pasta/x.txt")
        target = self.base / "alheio"
        target.mkdir()
        (target / "x.txt").write_text("de outra pessoa\n")
        shutil.rmtree(self.root / "src/pasta")
        (self.root / "src/pasta").symlink_to(target)
        self.assertIn("descarte recusado", self.refused("discard", "x"))
        self.assertEqual((target / "x.txt").read_text(), "de outra pessoa\n")
        self.assertEqual(self.ok("list")[0].split("\t")[-1], "ativo")

    def test_nested_repository_is_left_alone(self):
        self.ok("take", "x", "--scope", "src")
        env = clean_env()
        for name in ("src/interno", "src/interno.log"):
            self.write(f"{name}/f.txt", "f\n")
            for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "i"]):
                subprocess.run(["git", "-C", str(self.root / name), *args], check=True, env=env)
        self.assertEqual(self.ok("discard", "x")[:-1], [
            "repositório git interno, intacto: src/interno", "repositório git interno, intacto: src/interno.log"])
        self.assertEqual(self.read("src/interno/f.txt"), "f\n")

    def test_path_with_space_and_accent(self):
        names = ["src/relatório final.txt", "src/pasta com espaço/ção.txt", "src/[a]*.txt", "src/quebra\nde linha.txt"]
        for name in names[:3]:
            self.write(name, "antes\n")
        self.ok("take", "x", "--scope", "src/relatório final.txt", "src/pasta com espaço", "src/[a]*.txt", names[3])
        for name in names:
            self.write(name, "depois\n")
        self.assertIn("M\tdentro\tsrc/relatório final.txt", self.ok("changed", "x"))
        lines = self.ok("discard", "x")
        self.assertIn("removido: src/quebra\\nde linha.txt", lines)
        self.assertIn("restaurado: src/pasta com espaço/ção.txt", lines)
        for name in names[:3]:
            self.assertEqual(self.read(name), "antes\n")
            self.assertEqual((self.state / QUARANTINE / name).read_text(), "depois\n")
        self.assertFalse((self.root / names[3]).exists())

    def test_scope_refused(self):
        (self.root / "sai").symlink_to(self.base)
        (self.root / "gitlink").symlink_to(".git")
        for path in ("", " ", ".", "./", "src/..", "..", "../fora", "/etc", "/", str(self.root), ".git", ".git/hooks",
                     ".harness/.state", ".harness/.state/snapshots", "sai", "sai/x", "gitlink/hooks",
                     "src/../../repo2", "src/../.git"):
            with self.subTest(path=path):
                self.assertIn("escopo recusado", self.refused("take", "x", "--scope", "src", path))
        self.assertFalse(self.state.exists())

    def test_discard_takes_no_scope_option(self):
        self.ok("take", "x", "--scope", "src")
        self.write("src/a.txt", "a2\n")
        self.write_verdicts(("x", "REJECT", "f"))
        self.assertEqual(self.snap("discard", "x", "--scope", "src/b.txt").returncode, 2)
        self.assertEqual(self.read("src/a.txt"), "a2\n")
        self.assertEqual(self.ok("list")[0].split("\t")[-2:], ["REJECT", "ativo"])
        verdicts = json.loads((self.state / "verdicts.json").read_text())["verdicts"]
        self.assertFalse(verdicts[0]["discarded"])

    def test_second_discard_refused(self):
        self.ok("take", "x", "--scope", "src")
        self.write("src/a.txt", "a2\n")
        self.ok("discard", "x")
        self.write("src/a.txt", "trabalho posterior\n")
        self.write("src/depois.txt", "trabalho posterior\n")
        before = self.files()
        self.assertIn("já foi descartado", self.refused("discard", "x"))
        self.assertEqual(self.files(), before)
        self.assertEqual(len(list((self.state / "quarantine").iterdir())), 1)

    def test_unknown_label_refused(self):
        self.assertIn("foto desconhecida", self.refused("discard", "nada"))
        self.assertIn("foto desconhecida", self.refused("changed", "nada"))

    def test_existing_label_refused(self):
        self.ok("take", "x", "--scope", "src")
        record = (self.state / "snapshots/x.json").read_bytes()
        self.write("src/a.txt", "a2\n")
        self.assertIn("já tem uma foto", self.refused("take", "x", "--scope", "docs"))
        self.assertEqual((self.state / "snapshots/x.json").read_bytes(), record)

    def test_reserved_labels_refused(self):
        for label in ("tree", "-"):
            self.assertEqual(self.refused("take", label, "--scope", "src"), "etiqueta reservada\n")
        for label in ("../x", ".x", "a/b", "x" * 65, "x\n"):
            self.assertIn("etiqueta inválida", self.refused("take", label, "--scope", "src"))
        self.assertFalse(self.state.exists())

    def test_missing_objects_refuse_before_touching(self):
        self.write("src/dono.txt", "só existe na foto\n")
        self.ok("take", "x", "--scope", "src")
        sha = self.git("hash-object", "src/dono.txt").strip()
        (self.root / ".git/objects" / sha[:2] / sha[2:]).unlink()
        self.write("src/dono.txt", "agente\n")
        self.write("src/novo.txt", "agente\n")
        self.assertIn("descarte recusado", self.refused("discard", "x"))
        self.assertTrue((self.root / "src/novo.txt").exists())
        self.assertFalse((self.state / "quarantine").exists())

    def test_discard_marks_verdict(self):
        self.ok("take", "x", "--scope", "src")
        self.ok("take", "y", "--scope", "docs")
        path = self.write_verdicts(("x", "REJECT", "f"), ("y", "REJECT", "f"), ("x", "REJECT", "f"))
        self.ok("discard", "x")
        entries = json.loads(path.read_text())["verdicts"]
        self.assertEqual([entry["discarded"] for entry in entries], [False, False, True])
        self.assertEqual(entries[2]["fingerprint"], "f")
        path = self.write_verdicts(("y", "REJECT", "f"), ("y", "PASS", "f"))
        self.ok("discard", "y")
        self.assertEqual([e["discarded"] for e in json.loads(path.read_text())["verdicts"]], [False, False])

    def test_ledger_never_discarded(self):
        self.ok("take", "x", "--scope", ".harness")
        self.write(".harness/failure-log.jsonl", '{"linha": 1}\n')
        self.write(".harness/progress.md", "agente\n")
        lines = self.ok("discard", "x")
        self.assertEqual(lines[:-1], ["restaurado: .harness/progress.md",
                                      "diário de falhas, intacto: .harness/failure-log.jsonl"])
        self.assertEqual(self.read(".harness/failure-log.jsonl"), '{"linha": 1}\n')
        self.assertEqual(self.read(".harness/progress.md"), "agora\n")

    def test_repo_without_commit(self):
        self.make_repo("vazio", commit=False)
        self.ok("take", "x", "--scope", "src")
        self.assertIsNone(json.loads((self.state / "snapshots/x.json").read_text())["head"])
        before = self.files()
        self.write("src/a.txt", "a2\n")
        self.write("src/c.txt", "c\n")
        self.assertEqual(self.ok("changed", "x"), ["M\tdentro\tsrc/a.txt", "A\tdentro\tsrc/c.txt"])
        self.ok("discard", "x")
        self.assertEqual(self.files(), before)

    def test_corrupt_snapshot_counts_as_missing_and_is_kept_aside(self):
        path = self.state / "snapshots/x.json"
        path.parent.mkdir(parents=True)
        path.write_text('{"label": "x", "tr')
        self.assertIn("foto desconhecida", self.refused("discard", "x"))
        self.assertEqual(self.ok("list")[0], "sem fotos")
        self.ok("take", "x", "--scope", "src")
        self.assertEqual((path.parent / "x.json.corrupt-20260101T000000Z").read_text(), '{"label": "x", "tr')
        self.assertEqual(self.ok("changed", "x"), ["sem mudanças"])

    def test_corrupt_verdicts_count_as_empty(self):
        self.ok("take", "x", "--scope", "src")
        path = self.state / "verdicts.json"
        for content in ("{quebrado", '{"verdicts": "x"}', '{"verdicts": [1]}'):
            path.write_text(content)
            self.assertEqual(self.ok("list")[-1], "tree\t-\t-\t-\tsem aprovação")
        self.ok("discard", "x")
        self.assertEqual(path.read_text(), content)

    def test_no_dangerous_git_command_in_the_script(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"""["' ](reset|clean|checkout|stash)["' ]""", text))

    # --- fingerprint ---

    def test_fingerprint_same_before_and_after_commit(self):
        for folder in ("src", "docs"):
            self.write(f"{folder}/fundo/e.txt", "e\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "pastas")
        self.write("src/a.txt", "a2\n")
        self.write("src/novo ção.txt", "n\n")
        (self.root / "src/b.txt").unlink()
        shutil.rmtree(self.root / "docs")
        (self.root / "docs").symlink_to("src")
        before = self.fingerprint()
        self.git("add", "-A")
        self.assertEqual(self.fingerprint(), before)
        self.git("commit", "-qm", "c")
        self.assertEqual(self.fingerprint(), before)

    def test_fingerprint_changes_with_content(self):
        values = [self.fingerprint()]
        self.write("src/a.txt", "a2\n")
        values.append(self.fingerprint())
        (self.root / "src/a.txt").rename(self.root / "src/z.txt")
        values.append(self.fingerprint())
        (self.root / "src/z.txt").unlink()
        values.append(self.fingerprint())
        self.assertEqual(len(set(values)), 4)

    def test_fingerprint_changes_with_exec_bit(self):
        before = self.fingerprint()
        (self.root / "src/a.txt").chmod(0o755)
        self.assertNotEqual(self.fingerprint(), before)
        (self.root / "src/a.txt").chmod(0o644)
        self.assertEqual(self.fingerprint(), before)

    def test_fingerprint_ignores_the_two_ledgers(self):
        before = self.fingerprint()
        self.write(".harness/progress.md", "outro\n")
        self.write(".harness/failure-log.jsonl", "{}\n")
        self.assertEqual(self.fingerprint(), before)

    def test_fingerprint_ignores_gitignored_and_state(self):
        before = self.fingerprint()
        self.write("src/x.log", "log\n")
        self.write(".harness/.state/verdicts.json", "{}")
        self.assertEqual(self.fingerprint(), before)

    def test_fingerprint_counts_untracked_file(self):
        before = self.fingerprint()
        self.write("src/novo.txt", "")
        self.assertNotEqual(self.fingerprint(), before)

    def test_fingerprint_repo_without_commit(self):
        committed = self.fingerprint()
        self.make_repo("vazio", commit=False)
        self.assertEqual(self.fingerprint(), committed)
    def test_fingerprint_counts_tracked_file_wherever_it_is(self):
        for path in ("src/forcado.log", ".harness/.state/forcado.json"):
            with self.subTest(path=path):
                self.write(path, "1")
                self.git("add", "-f", path)
                before = self.fingerprint()
                self.git("commit", "-qm", "f")
                self.assertEqual(self.fingerprint(), before)
                self.write(path, "2")
                self.assertNotEqual(self.fingerprint(), before)

    # --- submodules and delivered ---

    def add_submodule(self):
        self.write("modulo/f.txt", "f\n")
        self.commit_in("modulo")
        self.git("add", "-A")
        self.git("commit", "-qm", "modulo")

    def commit_in(self, folder):
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "i"]):
            subprocess.run(["git", "-C", str(self.root / folder), *args], check=True, env=clean_env(), capture_output=True)

    def test_fingerprint_counts_recorded_submodule_commit(self):
        self.add_submodule()
        before = self.fingerprint()
        self.write("modulo/f.txt", "outro\n")
        self.commit_in("modulo")
        self.assertEqual(self.fingerprint(), before)
        self.git("add", "modulo")
        after = self.fingerprint()
        self.assertNotEqual(after, before)
        self.git("commit", "-qm", "sobe o módulo")
        self.assertEqual(self.fingerprint(), after)

    def assert_delivered(self, *paths, hidden=True):
        """The command names exactly these paths; `hidden` = git status shows nothing."""
        if hidden:
            self.assertEqual(self.git("status", "--porcelain"), "")
        done = self.snap("delivered")
        expected = [*paths, *snapshot.DELIVERED_HINT.splitlines()] if paths else ["entrega igual ao disco"]
        self.assertEqual(done.stdout.splitlines(), expected, done.stderr)
        self.assertEqual(done.returncode, 1 if paths else 0)

    def test_delivered_clean_repository(self):
        script = self.write("src/run ção.sh", "echo\n")
        script.chmod(0o755)
        (self.root / "src/link").symlink_to("a.txt")
        self.write("src/x.log", "ignorado não conta\n")
        self.write("vazio.txt", "")
        self.add_submodule()
        objects = sorted((self.root / ".git/objects").rglob("*"))
        self.assert_delivered()
        self.assertEqual(sorted((self.root / ".git/objects").rglob("*")), objects)
        self.assertFalse(self.state.exists())

    def test_delivered_sees_assume_unchanged(self):
        self.git("update-index", "--assume-unchanged", "src/a.txt")
        self.write("src/a.txt", "escondido\n")
        self.assert_delivered("src/a.txt")

    def test_delivered_sees_skip_worktree(self):
        self.git("update-index", "--skip-worktree", "src/a.txt", "src/b.txt")
        self.write("src/a.txt", "escondido\n")
        (self.root / "src/b.txt").unlink()
        self.assert_delivered("src/a.txt", "src/b.txt")

    def test_delivered_sees_clean_filter(self):
        self.git("config", "filter.troca.clean", "sed s/a2/a1/")
        for attributes in (".gitattributes", ".git/info/attributes"):
            with self.subTest(attributes=attributes):
                self.write(attributes, "*.txt filter=troca\n")
                self.git("add", "-A")
                self.write("src/a.txt", "a2\n")
                self.git("add", "-A")
                self.git("commit", "-qm", "f", "--allow-empty")
                self.assert_delivered("src/a.txt")

    def test_delivered_sees_filter_set_for_the_whole_machine(self):
        attributes = self.base / "attributes"
        attributes.write_text("*.txt filter=troca\n")
        self.git("config", "core.attributesFile", str(attributes))
        self.git("config", "filter.troca.clean", "sed s/a2/a1/")
        self.write("src/a.txt", "a2\n")
        self.git("add", "-A")
        self.assert_delivered("src/a.txt")

    def test_delivered_accepts_eol_crlf_in_a_fresh_clone(self):
        self.write(".gitattributes", "*.bat text eol=crlf\n")
        names = ("roda.bat", 'src/com "aspas"\\ção\n2.bat')
        for name in names:
            self.write(name, "um\ndois\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "bat")
        self.git("clone", "-q", str(self.root), str(self.base / "clone"))
        self.root = self.base / "clone"
        for name in names:
            self.assertEqual(self.read(name), "um\r\ndois\r\n")
        self.assert_delivered()
        self.git("update-index", "--assume-unchanged", "roda.bat")
        self.write("roda.bat", "um\r\ntrês\r\n")
        self.assert_delivered("roda.bat")
        self.write("roda.bat", "um\r\ndois\r\n")
        (self.root / "roda.bat").chmod(0o755)
        self.assert_delivered("roda.bat")

    def test_delivered_accepts_crlf_with_text_auto(self):
        self.write(".gitattributes", "* text=auto\n")
        self.write("src/windows.txt", "um\r\ndois\r\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "crlf")
        self.assert_delivered()

    def test_delivered_accepts_autocrlf_setting(self):
        self.git("config", "core.autocrlf", "input")
        self.write("src/windows.txt", "um\r\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "crlf")
        self.assert_delivered()

    def test_delivered_hint_names_causes_and_fixes(self):
        for text in ("git update-index --no-assume-unchanged --no-skip-worktree <arquivo>", "sem commit", "LFS"):
            self.assertIn(text, snapshot.DELIVERED_HINT)

    def test_delivered_sees_hidden_exec_bit(self):
        self.git("config", "core.fileMode", "false")
        self.git("update-index", "--chmod=+x", "src/a.txt")
        self.git("commit", "-qm", "modo")
        self.assert_delivered("src/a.txt")

    def test_delivered_sees_untracked_file(self):
        self.write("src/novo.txt", "n\n")
        self.assert_delivered("src/novo.txt", hidden=False)

    def test_delivered_sees_staged_and_changed_submodule(self):
        self.add_submodule()
        self.git("config", "submodule.modulo.ignore", "all")
        self.write(".gitmodules", '[submodule "modulo"]\n\tpath = modulo\n\turl = ./x\n\tignore = all\n')
        self.git("add", ".gitmodules")
        self.assert_delivered(".gitmodules", hidden=False)
        self.git("commit", "-qm", "gitmodules")
        self.write("modulo/f.txt", "outro\n")
        self.assert_delivered("modulo/f.txt")
        self.commit_in("modulo")
        self.assert_delivered("modulo")

    def test_delivered_lists_at_most_20_paths(self):
        for number in range(25):
            self.write(f"src/n{number:02}.txt", "")
        self.assert_delivered(*[f"src/n{number:02}.txt" for number in range(20)], hidden=False)

    def test_delivered_repo_without_commit(self):
        self.make_repo("vazio", commit=False)
        self.assert_delivered("<sem commit>", hidden=False)


if __name__ == "__main__":
    unittest.main()
