#!/usr/bin/env python3
"""Registra e cumpre o veredito do supervisor.

SubagentStop (agente `supervisor`): lê as linhas de veredito do relatório, grava em
`.harness/.state/verdicts.json` e, num REJECT, descarta o trabalho no escopo registrado na foto.
PreToolUse de SubagentHandback: guarda o relatório, que nessas sessões não chega ao SubagentStop.

Uma linha por etiqueta:
  VERDICT label=<etiqueta> result=<PASS|FAIL|REJECT> layer=<camada> reason=<uma linha>
Só vale o bloco de linhas no fim do relatório; uma linha dessas em outro ponto (uma citação, por
exemplo) ou dentro de um bloco de código torna o relatório inteiro inválido.
O SubagentStop só vale com a transcrição do agente: `agent_transcript_path` aponta um arquivo que
existe, `subagents/agent-<agent_id>.jsonl`. Sem ela nada é gravado, só um aviso ao dono.
A etiqueta `tree` é a árvore inteira e não tem foto: nela um REJECT vale como FAIL.
Relatório sem linha válida é devolvido uma vez; depois disso fica registrado como UNKNOWN
e nada é descartado.

Saída: sempre 0, com um JSON ou nada.
"""
import sys

sys.dont_write_bytecode = True

import fcntl
import json
import re
import subprocess
from collections import namedtuple
from datetime import datetime, timezone
from pathlib import Path

DISCARD_SECONDS = 40
LOG_SECONDS = 10
LAYERS = "prompt|context|harness|loop|graph"
LINE = re.compile(r"VERDICT label=([A-Za-z0-9][A-Za-z0-9._-]{0,63}) result=(PASS|FAIL|REJECT) "
                  rf"layer=({LAYERS}|none) reason=(\S.*)")
SEVERITY = ("PASS", "FAIL", "REJECT")
NOT_APPROVED = "o supervisor não aprovou a entrega; o merge fica fechado até um novo PASS."

Verdict = namedtuple("Verdict", "label result layer reason")


class Harness:
    """The repository, its state and the scripts of .harness/bin."""

    def __init__(self):
        import hooklib as lib
        self.root = lib.repo_root()
        self.snapshot = lib.harness_module(self.root, "snapshot")
        self.state = self.snapshot.state_dir(self.root)

    def photographed(self, label):
        return self.snapshot.read_state(self.snapshot.record_path(self.root, label), self.snapshot.valid_record)

    def labels(self):
        found = sorted(path.stem for path in (self.state / "snapshots").glob("*.json"))
        return ["tree"] + [label for label in found if self.photographed(label)]

    def run(self, script, *args, seconds):
        """(worked, output); never raises, so that one failing step does not hide the others."""
        try:
            done = subprocess.run([sys.executable, str(self.root / ".harness/bin" / script), *args], cwd=self.root,
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=seconds)
        except (OSError, subprocess.SubprocessError) as error:
            return False, repr(error)
        text = done.stdout if done.returncode == 0 else done.stderr
        return done.returncode == 0, text.decode("utf-8", "replace").strip()

    def save(self, verdicts):
        self.snapshot.write_state(self.snapshot.verdicts_path(self.root), {"version": 1, "verdicts": verdicts},
                                  self.snapshot.valid_verdicts)


# --- reading the report -----------------------------------------------------------------

def verdict_line(raw):
    """The verdict of the line, plain or whole in bold or code marks, or None.

    A quote or list mark before it stays: that line may be someone else's words.
    """
    found = re.fullmatch(r"(\*\*|`|)(VERDICT\b.*?)\1", raw.strip())
    return found[2].strip() if found else None


def after_last_fence(lines):
    """Index of the first line after the last code block; an open block goes to the end."""
    fence, start = "", 0
    for i, raw in enumerate(lines):
        found = re.match(r"(?:[\s>*+-]|\d+[.)])*(`{3,}|~{3,})(.*)", raw)
        if fence:
            start = i + 1
            if found and found[1].startswith(fence) and not found[2].strip():
                fence = ""
        elif found and not (found[1][0] == "`" and "`" in found[2]):
            fence, start = found[1], i + 1
    return start


def read_report(text, harness):
    """({label: verdict}, broken lines) of the block of verdict lines that ends the report.

    A blank line ends the block; after it only blank lines may come. A verdict line anywhere else, behind any
    mark or inside a code block may be a quote or an example, so nothing of that report counts. Of two lines for
    one label, the most severe counts.
    """
    lines = text.rstrip().splitlines()
    first, block = after_last_fence(lines), []
    while len(lines) > first and verdict_line(lines[-1]):
        block.insert(0, verdict_line(lines.pop()))
    outside = [raw.strip() for raw in lines if re.match(r"(?:[^\w\n]|\d+[.)]|[a-zA-Z][.)])*VERDICT\b", raw)]
    if outside:
        return {}, outside
    verdicts, broken = {}, []
    for line in block:
        found = LINE.fullmatch(line)
        verdict = Verdict(*found.groups()) if found else None
        if (not verdict or verdict.layer == "none" and verdict.result != "PASS"
                or verdict.label != "tree" and not harness.photographed(verdict.label)):
            broken.append(line)
            continue
        keep_most_severe(verdicts, verdict)
    return verdicts, broken


def keep_most_severe(verdicts, verdict):
    known = verdicts.get(verdict.label)
    if not known or SEVERITY.index(verdict.result) > SEVERITY.index(known.result):
        verdicts[verdict.label] = verdict


def request(harness, broken):
    """What the supervisor reads when the report has no usable verdict."""
    text = ("Falta o veredito em forma que o script entenda. Entregue o relatório de novo, terminando com uma linha "
            "por etiqueta avaliada, exatamente assim:\n"
            "VERDICT label=<etiqueta> result=<PASS|FAIL|REJECT> layer=<prompt|context|harness|loop|graph|none> "
            "reason=<uma linha>\n"
            "`layer=none` só vale com PASS. As linhas ficam juntas no fim, em texto simples, fora de bloco de código, "
            "sem nada depois; em outro ponto do relatório, nem como citação. "
            f"Etiquetas conhecidas: {', '.join(harness.labels())}.")
    return text + (f"\nLinha recusada: {broken[0][:200]}" if broken else "")


# --- handback: the report before it is delivered -------------------------------------------

def handback_path(harness, data):
    agent = re.sub(r"[^A-Za-z0-9_-]", "", str(data.get("agent_id") or ""))[:80] or "sem-id"
    return harness.state / f"handback-{agent}.json"


def valid_handback(data):
    return isinstance(data.get("message"), str) and isinstance(data.get("asked"), bool)


def handback(data, harness):
    path = handback_path(harness, data)
    before = harness.snapshot.read_state(path, valid_handback)
    asked = bool(before and before["asked"])
    message = data["tool_input"].get("message")
    message = message if isinstance(message, str) else ""
    verdicts, broken = read_report(message, harness)
    deny = (broken or not verdicts) and not asked
    harness.snapshot.write_state(path, {"message": message, "asked": asked or bool(deny)}, valid_handback)
    if deny:
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": request(harness, broken)}}
    return None


# --- stop: record and carry out ---------------------------------------------------------------

def record(harness, verdict, agent, discards=False):
    """The entry as saved, and whether it is new. A repeated stop finds its own entry again.

    `discards`: the report has a REJECT. Its discard changes the content, so a repeated stop is
    recognized without comparing it; or an approval would be renewed for content nobody judged.
    """
    verdicts = harness.snapshot.load_verdicts(harness.root)
    mark = harness.snapshot.content_fingerprint(harness.root)
    last = harness.snapshot.latest_verdict(verdicts, verdict.label)
    if last and last.get("agentId") == agent and last["verdict"] == verdict.result:
        if discards or last.get("fingerprint") == mark:
            return last, False
    entry = {"label": verdict.label, "verdict": verdict.result, "layer": verdict.layer, "reason": verdict.reason,
             "at": f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}", "discarded": False, "agentId": agent,
             "fingerprint": mark}
    harness.save(verdicts + [entry])
    return entry, True


def log_failure(harness, verdict, session, action):
    worked, text = harness.run(
        "failure_log.py", "add", "--node=fresh_evaluator", f"--layer={verdict.layer}", f"--session={session}",
        f"--summary={verdict.result} {verdict.label}: {verdict.reason}", f"--action={action}", seconds=LOG_SECONDS)
    return [] if worked else [f"O diário de falhas não pôde ser escrito ({text})."]


def reject(harness, verdict, agent, session):
    """Messages for the owner after the rejected work is discarded."""
    entry, new = record(harness, verdict, agent, discards=True)
    if entry.get("discarded") is True:
        return []
    record_before = harness.photographed(verdict.label)
    already = bool(record_before and record_before["discardedAt"])
    worked, text = (True, "") if already else harness.run("snapshot.py", "discard", verdict.label, seconds=DISCARD_SECONDS)
    if worked:
        verdicts = harness.snapshot.load_verdicts(harness.root)
        harness.snapshot.latest_verdict(verdicts, verdict.label)["discarded"] = True
        harness.save(verdicts)
        count = re.search(r"descartado: (\d+) arquivo", text)
        outcome = ("O trabalho desta etiqueta já tinha sido descartado antes." if already
                   else f"{count[1] if count else '0'} arquivo(s) foram para a quarentena.")
    else:
        outcome = (f"O descarte falhou ({text}), e o merge fica fechado até ele acontecer. Peça à sessão que "
                   f"descarte de novo o trabalho da etiqueta {verdict.label}.")
    messages = [f"Supervisor rejeitou {verdict.label}: {verdict.reason}. {outcome}"]
    if new:
        action = "descartado para a quarentena" if worked else "descarte falhou, pendente"
        messages += log_failure(harness, verdict, session, action)
    return messages


def apply(harness, verdicts, broken, agent, session):
    """Record every verdict and carry out each REJECT; returns the messages for the owner."""
    messages = []
    discards = any(v.result == "REJECT" and v.label != "tree" for v in verdicts.values())
    # The tree comes first: its approval is for the content the supervisor saw, before any discard,
    # and any FAIL or REJECT of the same report must count as later than it.
    for verdict in sorted(verdicts.values(), key=lambda v: v.label != "tree"):
        if verdict.label == "tree" and verdict.result == "REJECT":
            verdict = verdict._replace(result="FAIL")
        if verdict.result == "REJECT":
            messages += reject(harness, verdict, agent, session)
            continue
        _, new = record(harness, verdict, agent, discards)
        if new and verdict.result == "FAIL":
            messages += log_failure(harness, verdict, session, "devolvido para correção")
            if verdict.label == "tree":
                messages.append(NOT_APPROVED)
    if broken or not verdicts:
        reason = f"linha de veredito inválida: {broken[0][:200]}" if broken else "relatório sem linha de veredito"
        record(harness, Verdict("-", "UNKNOWN", "none", reason), agent, discards)
        messages.append(f"O supervisor terminou sem um veredito completo ({reason}). Nada foi descartado por isso.")
        messages.append(NOT_APPROVED)
    return messages


def has_transcript(data):
    """Whether the event names the transcript that Claude Code keeps for this agent."""
    agent, path = data.get("agent_id"), data.get("agent_transcript_path")
    if not (isinstance(agent, str) and agent and isinstance(path, str) and path):
        return False
    path = Path(path)
    return path.name == f"agent-{agent}.jsonl" and path.parent.name == "subagents" and path.is_file()


def stop(data, harness):
    if not has_transcript(data):
        return {"systemMessage": "Harness: não consegui confirmar o relatório do supervisor. Peça à sessão que chame o "
                                 "supervisor de novo."}
    path = handback_path(harness, data)
    stored = harness.snapshot.read_state(path, valid_handback) or {"message": "", "asked": False}
    # Two texts, each judged alone: joined, the end of one could turn a quote in the other into a verdict.
    verdicts, broken = read_report(stored["message"], harness)
    more, more_broken = read_report(str(data.get("last_assistant_message") or ""), harness)
    broken += more_broken
    for verdict in more.values():
        keep_most_severe(verdicts, verdict)
    if (broken or not verdicts) and data.get("stop_hook_active") is not True and not stored["asked"]:
        return {"decision": "block", "reason": request(harness, broken)}
    harness.state.mkdir(parents=True, exist_ok=True)
    with open(harness.state / "verdicts.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # two supervisors may finish at the same time
        messages = apply(harness, verdicts, broken, str(data.get("agent_id") or ""),
                         str(data.get("session_id") or "") or "manual")
    return {"systemMessage": "\n".join(messages)} if messages else None


def handle(data):
    """The JSON object to print, or None."""
    if data.get("agent_type") != "supervisor":
        return None
    event = data["hook_event_name"]
    if event == "PreToolUse":
        return handback(data, Harness()) if data["tool_name"] == "SubagentHandback" else None
    if event == "SubagentStop":
        return stop(data, Harness())
    raise ValueError(f"evento não previsto: {event}")


def main():
    try:
        answer = handle(json.loads(sys.stdin.buffer.read()))
    except Exception as error:
        answer = {"systemMessage": f"Harness: o veredito do supervisor não foi registrado, e o merge continua fechado. "
                                   f"Peça à sessão que chame o supervisor de novo. Detalhe técnico: {error!r}"}
    if answer:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
