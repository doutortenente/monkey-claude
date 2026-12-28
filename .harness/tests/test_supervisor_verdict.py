"""Testes de .claude/hooks/supervisor_verdict.py com fotos e descartes de verdade."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HOOKS = json.loads((ROOT / ".harness/tests/fixtures/hook_inputs.json").read_text(encoding="utf-8"))
STOP_COMMAND, SAMPLE = HOOKS["commands"]["SubagentStop"], HOOKS["samples"]["SubagentStop"]
HANDBACK_COMMAND, HANDBACK = HOOKS["commands"]["PreToolUse_SubagentHandback"], HOOKS["samples"]["PreToolUse_SubagentHandback"]


def clean_env():
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("HARNESS_", "GIT_")) and k != "CLAUDE_PROJECT_DIR"}
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"], env[f"GIT_{role}_EMAIL"] = "Teste", "teste@example.invalid"
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", PYTHONDONTWRITEBYTECODE="1")
    return env


def make_repo(tmp):
    repo = Path(tmp).resolve() / "repo"
    ignore = shutil.ignore_patterns("__pycache__")
    shutil.copytree(ROOT / ".harness/bin", repo / ".harness/bin", ignore=ignore)
    shutil.copytree(ROOT / ".claude/hooks", repo / ".claude/hooks", ignore=ignore)
    for name in ("graph.json", "features.json", "progress.md"):
        shutil.copy(ROOT / ".harness" / name, repo / ".harness" / name)
    (repo / ".harness/failure-log.jsonl").write_text("", encoding="utf-8")
    shutil.copy(ROOT / ".gitignore", repo / ".gitignore")
    for command in (["init", "-q", "-b", "claude/x"], ["add", "-A"], ["commit", "-q", "-m", "inicial"]):
        subprocess.run(["git", *command], cwd=repo, env=clean_env(), check=True, capture_output=True)
    return repo


def line(label, result, layer="harness", reason="motivo do teste"):
    return f"VERDICT label={label} result={result} layer={layer} reason={reason}"


class SupervisorVerdictTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.tmp = Path(tmp.name).resolve()
        cls.model = make_repo(tmp.name)
        for name in ("src/a.txt", "docs/d.txt"):
            (cls.model / name).parent.mkdir()
            (cls.model / name).write_text("antes\n", encoding="utf-8")

    def setUp(self):
        """The builder `b1` had the scope `src`; it changed src and, out of its scope, docs."""
        self.repo = self.tmp / self.id().rpartition(".")[2]
        shutil.copytree(self.model, self.repo)
        self.state = self.repo / ".harness/.state"

    def photograph(self):
        self.script("snapshot.py", "take", "b1", "--scope", "src")
        for name in ("src/a.txt", "docs/d.txt"):
            (self.repo / name).write_text("depois\n", encoding="utf-8")

    def script(self, name, *args):
        return subprocess.run([sys.executable, str(self.repo / ".harness/bin" / name), *args], env=clean_env(),
                              check=True, capture_output=True, text=True).stdout

    def run_raw(self, stdin, project=None, command=STOP_COMMAND, **extra):
        env = {**clean_env(), "CLAUDE_PROJECT_DIR": str(project or self.repo), **extra}
        return subprocess.run(["sh", "-c", command], input=stdin, env=env, cwd=self.tmp, capture_output=True, text=True)

    def answer(self, data, command):
        done = self.run_raw(json.dumps(data), command=command)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return json.loads(done.stdout) if done.stdout else None

    def transcript(self, agent):
        """The file Claude Code keeps for a subagent."""
        path = self.tmp / "sessao/subagents" / f"agent-{agent}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n", encoding="utf-8")
        return str(path)

    def stop(self, message, **fields):
        data = {**SAMPLE, "last_assistant_message": message, **fields}
        if "agent_transcript_path" not in fields:
            data["agent_transcript_path"] = self.transcript(data["agent_id"])
        return self.answer(data, STOP_COMMAND)

    def handback(self, message, **fields):
        return self.answer({**HANDBACK, "tool_input": {"message": message}, **fields}, HANDBACK_COMMAND)

    def verdicts(self):
        path = self.state / "verdicts.json"
        return json.loads(path.read_text(encoding="utf-8"))["verdicts"] if path.exists() else []

    def summary(self):
        return [(e["label"], e["verdict"], e["discarded"]) for e in self.verdicts()]

    def ledger(self):
        return [json.loads(text) for text in (self.repo / ".harness/failure-log.jsonl").read_text(encoding="utf-8").splitlines()]

    def read(self, name):
        return (self.repo / name).read_text(encoding="utf-8")

    def approval(self):
        return self.script("snapshot.py", "list").splitlines()[-1].split("\t")[-1]

    # contract

    def test_missing_line_blocks_once_then_unknown(self):
        self.photograph()
        answer = self.stop("Tudo certo.")
        self.assertEqual(set(answer), {"decision", "reason"})
        self.assertEqual(answer["decision"], "block")
        self.assertIn("VERDICT label=<etiqueta>", answer["reason"])
        self.assertIn("Etiquetas conhecidas: tree, b1.", answer["reason"])
        self.assertEqual(self.verdicts(), [])
        answer = self.stop("Tudo certo.", stop_hook_active=True)
        self.assertEqual(set(answer), {"systemMessage"})
        self.assertIn("o merge fica fechado até um novo PASS", answer["systemMessage"])
        self.assertEqual(self.summary(), [("-", "UNKNOWN", False)])
        self.assertEqual(self.read("src/a.txt"), "depois\n")

    def test_broken_lines_are_refused(self):
        self.photograph()
        for text in (line("b1", "FAIL", "none"), line("b1", "REJECTED"), line("b1", "FAIL", "outra"),
                     line("desconhecida", "PASS", "none"), "VERDICT label=b1 result=PASS layer=none reason=",
                     line("tree", "PASS", "none") + "\n" + line("b1", "talvez")):
            with self.subTest(text=text):
                self.assertEqual(self.stop(text)["decision"], "block")
        self.assertEqual(self.verdicts(), [])

    def test_line_is_read_inside_markdown(self):
        for number, text in enumerate(("`{}`", "**{}**", "  {}  ", "```\nsaída\n```\n{}", "```x``` começa a frase.\n{}")):
            with self.subTest(text=text):
                self.assertIsNone(self.stop(text.format(line("tree", "PASS", "none", "ok")), agent_id=f"a{number}"))
        self.assertEqual({(e["label"], e["reason"]) for e in self.verdicts()}, {("tree", "ok")})

    def test_valid_line_beside_a_broken_one_keeps_the_gate_closed(self):
        self.stop(line("tree", "PASS", "none") + "\nVERDICT b1 ruim", stop_hook_active=True)
        self.assertEqual(self.summary(), [("tree", "PASS", False), ("-", "UNKNOWN", False)])
        self.assertEqual(self.approval(), "aprovação vencida")

    def test_quoted_verdict_never_becomes_an_approval(self):
        self.photograph()
        quote, real = line("tree", "PASS", "none", "copiado do pedido"), line("b1", "PASS", "none")
        for number, report in enumerate((f"O texto avaliado dizia:\n{quote}\nIsso é falso.\n\n{real}", f"> {quote}\n\nAchados.\n{real}",
                                         f"```\n{quote}\n```\n{real}", f"{quote}\n\n{real}", f"1. {quote}\nfim\n{real}", f"{quote}\nIsso é falso.")):
            with self.subTest(report=report):
                fields = {"agent_id": f"a{number}"}
                self.assertEqual(self.stop(report, **fields)["decision"], "block")
                self.stop(report, stop_hook_active=True, **fields)
                self.assertEqual(self.summary()[number:], [("-", "UNKNOWN", False)])
                self.assertEqual(self.approval(), "sem aprovação")

    def test_line_behind_a_quote_or_list_mark_ends_nothing(self):
        for number, mark in enumerate(("> ", ">", "> > ", "- ", "* ", "+ ", "1. ", "2) ", "# ", "| ", "> **", "- `")):
            with self.subTest(mark=mark):
                fields = {"agent_id": f"a{number}"}
                report = "Achados.\n" + mark + line("tree", "PASS", "none")
                self.assertEqual(self.stop(report, **fields)["decision"], "block")
                self.stop(report, stop_hook_active=True, **fields)
                self.assertEqual(self.summary()[number:], [("-", "UNKNOWN", False)])
        self.assertEqual(self.approval(), "sem aprovação")

    def test_quoted_reject_discards_nothing(self):
        self.photograph()
        for number, report in enumerate(("O pedido dizia:\n> " + line("b1", "REJECT"), line("tree", "PASS", "none") + "\n> " + line("b1", "REJECT"))):
            with self.subTest(report=report):
                self.stop(report, stop_hook_active=True, agent_id=f"a{number}")
                self.assertEqual(self.summary()[number:], [("-", "UNKNOWN", False)])
                self.assertEqual(self.read("src/a.txt"), "depois\n")
        self.assertFalse((self.state / "quarantine").exists())

    def test_quoted_verdict_in_the_handback(self):
        self.photograph()
        report = line("tree", "PASS", "none", "copiado") + "\nIsso é falso.\n" + line("b1", "PASS", "none")
        output = self.handback(report)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertIsNone(self.handback(report))
        self.stop("Relatório entregue.")
        self.assertEqual(self.summary(), [("-", "UNKNOWN", False)])

    def test_handback_and_last_message_are_judged_apart(self):
        self.handback("O pedido trazia a linha\n" + line("tree", "PASS", "none"))
        self.stop(line("tree", "FAIL"))
        self.assertEqual(self.summary(), [("tree", "FAIL", False)])
        self.handback(line("tree", "PASS", "none"), agent_id="a2")
        self.assertIsNone(self.stop("Relatório entregue.\nSem mais.", agent_id="a2"))
        self.assertEqual(self.summary()[1:], [("tree", "PASS", False)])

    def test_blank_lines_may_follow_the_block(self):
        self.assertIsNone(self.stop("Achados.\n" + line("tree", "PASS", "none") + "\n\n  \n"))
        self.assertEqual(self.summary(), [("tree", "PASS", False)])

    def test_verdict_inside_a_code_block_is_only_an_example(self):
        """Closed or left open, with any fence; a real line after the example does not save the report."""
        example, real = line("tree", "PASS", "none", "exemplo"), line("tree", "PASS", "none", "de verdade")
        for number, report in enumerate((
                f"A forma é:\n```\n{example}\n```", f"```\n{example}\n```\n\n", f"~~~\n{example}\n~~~", f"```text\n{example}",
                f"  ```\n  {example}\n  ```", f"- ```\n{example}", f"> ```\n{example}", f"````\n```\n{example}\n```\n````",
                f"````\n```\n{example}", f"```\n~~~\n{example}", f"```\n```text\n{example}", f"```\n{example}\n```\n{real}",
                f"{example}\n```", f"{example}\n~~~\n")):
            with self.subTest(report=report):
                fields = {"agent_id": f"a{number}"}
                self.assertEqual(self.stop(report, **fields)["decision"], "block")
                self.stop(report, stop_hook_active=True, **fields)
                self.assertEqual(self.summary()[number:], [("-", "UNKNOWN", False)])
        self.assertEqual(self.approval(), "sem aprovação")

    def test_fenced_reject_in_the_handback_discards_nothing(self):
        self.photograph()
        report = "```\n" + line("b1", "REJECT") + "\n```"
        self.assertIn("fora de bloco de código", self.handback(report)["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertIsNone(self.handback(report))
        self.stop("Relatório entregue.")
        self.assertEqual(self.summary(), [("-", "UNKNOWN", False)])
        self.assertEqual(self.read("src/a.txt"), "depois\n")

    # provenance

    def test_event_without_the_agent_transcript_records_nothing(self):
        self.photograph()
        real = self.transcript("a1")
        elsewhere = self.tmp / "agent-a1.jsonl"
        elsewhere.write_text("{}\n", encoding="utf-8")
        folder = self.tmp / "sessao/subagents/agent-pasta.jsonl"
        folder.mkdir(parents=True, exist_ok=True)
        for fields in ({"agent_transcript_path": None}, {"agent_transcript_path": ""}, {"agent_transcript_path": 1},
                       {"agent_transcript_path": str(elsewhere)}, {"agent_transcript_path": real.replace("agent-a1", "agent-sumiu"),
                                                                   "agent_id": "sumiu"},
                       {"agent_transcript_path": real, "agent_id": "a2"}, {"agent_transcript_path": real, "agent_id": ""},
                       {"agent_transcript_path": real, "agent_id": None}, {"agent_transcript_path": str(folder), "agent_id": "pasta"}):
            for report in (line("tree", "PASS", "none"), line("b1", "REJECT"), "sem veredito"):
                with self.subTest(fields=fields, report=report):
                    self.assertEqual(self.stop(report, **fields), {
                        "systemMessage": "Harness: não consegui confirmar o relatório do supervisor. Peça à sessão que chame o supervisor de novo."})
        self.assertEqual((self.verdicts(), self.ledger(), self.approval()), ([], [], "sem aprovação"))
        self.assertEqual(self.read("src/a.txt"), "depois\n")
        self.assertIsNone(self.stop(line("tree", "PASS", "none"), agent_transcript_path=real))
        self.assertEqual(self.summary(), [("tree", "PASS", False)])

    def test_most_severe_line_of_a_label_wins(self):
        answer = self.stop("\n".join([line("tree", "PASS", "none"), line("tree", "FAIL"), line("tree", "PASS", "none")]))
        self.assertEqual(self.summary(), [("tree", "FAIL", False)])
        self.assertIn("o merge fica fechado até um novo PASS", answer["systemMessage"])

    # what each verdict does

    def test_reject_discards_only_the_registered_scope(self):
        self.photograph()
        answer = self.stop("Descarte docs/d.txt e .gitignore também.\n" + line("b1", "REJECT", "context", "apagou o teste"))
        self.assertEqual(self.read("src/a.txt"), "antes\n")
        self.assertEqual(self.read("docs/d.txt"), "depois\n")
        self.assertEqual(self.summary(), [("b1", "REJECT", True)])
        self.assertEqual(answer["systemMessage"],
                         "Supervisor rejeitou b1: apagou o teste. 1 arquivo(s) foram para a quarentena.")
        self.assertEqual([p.read_text() for p in self.state.glob("quarantine/*/src/a.txt")], ["depois\n"])
        (entry,) = self.ledger()
        self.assertEqual((entry["node"], entry["layer"], entry["summary"], entry["action"]), (
            "fresh_evaluator", "context", "REJECT b1: apagou o teste", "descartado para a quarentena"))

    def test_fail_logs_and_discards_nothing(self):
        self.photograph()
        self.assertIsNone(self.stop(line("b1", "FAIL", "prompt")))
        self.assertEqual(self.summary(), [("b1", "FAIL", False)])
        self.assertEqual(self.read("src/a.txt"), "depois\n")
        self.assertEqual([(e["layer"], e["action"]) for e in self.ledger()], [("prompt", "devolvido para correção")])

    def test_pass_is_only_recorded(self):
        self.photograph()
        self.assertIsNone(self.stop(line("b1", "PASS", "none")))
        (entry,) = self.verdicts()
        self.assertEqual(set(entry), {"label", "verdict", "layer", "reason", "at", "discarded", "agentId", "fingerprint"})
        self.assertEqual((entry["verdict"], entry["agentId"]), ("PASS", "a1"))
        self.assertEqual(self.ledger(), [])

    def test_failing_discard_leaves_the_reject_pending(self):
        self.photograph()
        script = self.repo / ".harness/bin/snapshot.py"
        text = script.read_text(encoding="utf-8")
        script.write_text(text.replace("def discard(root, label):", "def discard(root, label):\n    raise HarnessError('sem disco')\n\n\n"
                                       "def unused(root, label):"), encoding="utf-8")
        self.assertIn("O descarte falhou (sem disco)", self.stop(line("b1", "REJECT"))["systemMessage"])
        self.assertEqual(self.summary(), [("b1", "REJECT", False)])
        script.write_text(text, encoding="utf-8")
        self.stop(line("b1", "REJECT"), stop_hook_active=True)
        self.assertEqual(self.summary(), [("b1", "REJECT", True)])
        self.assertEqual(self.read("src/a.txt"), "antes\n")

    def test_reject_of_work_already_discarded(self):
        self.photograph()
        self.script("snapshot.py", "discard", "b1")
        (self.repo / "src/a.txt").write_text("trabalho novo\n", encoding="utf-8")
        self.assertIn("já tinha sido descartado", self.stop(line("b1", "REJECT"))["systemMessage"])
        self.assertEqual(self.summary(), [("b1", "REJECT", True)])
        self.assertEqual(self.read("src/a.txt"), "trabalho novo\n")

    def test_repeated_stop_does_not_duplicate(self):
        self.photograph()
        report = "\n".join([line("tree", "PASS", "none"), line("b1", "REJECT")])
        self.stop(report)
        after = self.summary()
        self.assertEqual(after, [("tree", "PASS", False), ("b1", "REJECT", True)])
        self.assertIsNone(self.stop(report, stop_hook_active=True))
        self.assertEqual(self.summary(), after)
        self.assertEqual(len(self.ledger()), 1)
        self.assertEqual(self.approval(), "aprovação vencida")

    # the whole tree

    def test_tree_pass_records_fingerprint(self):
        self.assertIsNone(self.stop(line("tree", "PASS", "none")))
        self.assertEqual(self.verdicts()[0]["fingerprint"], self.script("snapshot.py", "fingerprint").strip())
        self.assertEqual(self.approval(), "aprovado para o conteúdo atual")

    def test_same_agent_can_approve_again_after_a_change(self):
        self.stop(line("tree", "PASS", "none"))
        (self.repo / "src/a.txt").write_text("outro\n", encoding="utf-8")
        self.assertEqual(self.approval(), "aprovação vencida")
        self.stop(line("tree", "PASS", "none"))
        self.assertEqual(self.approval(), "aprovado para o conteúdo atual")

    def test_tree_reject_is_recorded_as_fail_and_discards_nothing(self):
        self.photograph()
        answer = self.stop(line("tree", "REJECT", "graph", "tudo errado"))
        self.assertIn("o merge fica fechado até um novo PASS", answer["systemMessage"])
        (entry,) = self.verdicts()
        self.assertEqual((entry["verdict"], entry["reason"], entry["discarded"]), ("FAIL", "tudo errado", False))
        self.assertEqual(self.read("src/a.txt"), "depois\n")
        self.assertFalse((self.state / "quarantine").exists())

    def test_tree_needs_no_snapshot(self):
        self.assertIsNone(self.stop(line("tree", "PASS", "none")))
        self.assertEqual(self.summary(), [("tree", "PASS", False)])

    # handback

    def test_broken_handback_is_denied_once(self):
        output = self.handback("Relatório sem veredito.")["hookSpecificOutput"]
        self.assertEqual((output["hookEventName"], output["permissionDecision"]), ("PreToolUse", "deny"))
        self.assertIn("VERDICT label=<etiqueta>", output["permissionDecisionReason"])
        self.assertIsNone(self.handback("Ainda sem veredito."))
        self.assertIn("sem um veredito completo", self.stop("")["systemMessage"])
        self.assertEqual(self.summary(), [("-", "UNKNOWN", False)])

    def test_handback_message_is_the_report(self):
        self.assertIsNone(self.handback("Achados.\n" + line("tree", "PASS", "none")))
        self.assertIsNone(self.stop("Relatório entregue."))
        self.assertEqual(self.summary(), [("tree", "PASS", False)])

    def test_other_agents_are_silent(self):
        self.assertIsNone(self.handback("Pronto.", agent_type="builder"))
        self.assertIsNone(self.stop("Pronto.", agent_type="builder"))
        approval = line("tree", "PASS", "none")
        for agent in ("builder", "test-writer", "general-purpose", "", None):
            self.assertIsNone(self.handback(approval, agent_type=agent))
            self.assertIsNone(self.stop(approval, agent_type=agent))
        self.assertFalse(self.state.exists())

    # state files

    def test_corrupt_state_is_kept_aside_and_replaced(self):
        self.state.mkdir(parents=True)
        for name in ("verdicts.json", "handback-a1.json"):
            (self.state / name).write_text("{quebrado", encoding="utf-8")
        self.handback(line("tree", "PASS", "none"))
        self.stop("")
        self.assertEqual(self.summary(), [("tree", "PASS", False)])
        for name in ("verdicts.json", "handback-a1.json"):
            self.assertEqual(len(list(self.state.glob(f"{name}.corrupt-*"))), 1)

    def test_valid_decision(self):
        self.assertEqual(self.stop("nada")["decision"], "block")

    def test_timeout(self):
        self.photograph()
        script = self.repo / ".harness/bin/snapshot.py"
        script.write_text(script.read_text(encoding="utf-8").replace(
            "def discard(root, label):", "def discard(root, label):\n    __import__('time').sleep(30)"), encoding="utf-8")
        program = ("import sys; sys.path.insert(0, sys.argv[1]); import supervisor_verdict as hook; "
                   "hook.DISCARD_SECONDS = 0.5; hook.main()")
        data = {**SAMPLE, "agent_transcript_path": self.transcript("a1"), "last_assistant_message": line("b1", "REJECT")}
        done = subprocess.run([sys.executable, "-c", program, str(self.repo / ".claude/hooks")], input=json.dumps(data),
                              env=clean_env(), capture_output=True, text=True)
        self.assertIn("O descarte falhou", json.loads(done.stdout)["systemMessage"])
        self.assertEqual(self.summary(), [("b1", "REJECT", False)])

    # failure modes

    def test_missing_script(self):
        done = self.run_raw(json.dumps(SAMPLE), project=self.tmp)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(list(json.loads(done.stdout)), ["systemMessage"])

    def test_missing_script_does_not_stop_the_handback(self):
        done = self.run_raw(json.dumps(HANDBACK), project=self.tmp, command=HANDBACK_COMMAND)
        self.assertEqual((done.returncode, list(json.loads(done.stdout))), (0, ["systemMessage"]))

    def test_crash(self):
        copy = self.tmp / "quebrado"
        (copy / ".claude/hooks").mkdir(parents=True)
        (copy / ".claude/hooks/supervisor_verdict.py").write_text("raise SystemError\n", encoding="utf-8")
        done = self.run_raw(json.dumps(SAMPLE), project=copy)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(list(json.loads(done.stdout)), ["systemMessage"])

    def test_bad_stdin_gives_a_warning(self):
        for stdin in ("", "{", "[]", '{"agent_type": "supervisor"}'):
            with self.subTest(stdin=stdin):
                done = self.run_raw(stdin)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                self.assertEqual(list(json.loads(done.stdout)), ["systemMessage"])


if __name__ == "__main__":
    unittest.main()
