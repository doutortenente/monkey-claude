#!/usr/bin/env python3
"""Confere o formato e os tipos dos arquivos de dados do harness e do Claude Code.

Uso: python3 .harness/bin/typecheck.py [caminho...]   (sem caminho: todos os que têm regra)
"""
import sys

sys.dont_write_bytecode = True

import argparse
import fnmatch
import json
import re
from pathlib import Path

import failure_log
import graph

# Listas de texto dentro de permissions; as outras chaves de lá têm outros formatos.
PERMISSION_LISTS = ("allow", "deny", "ask", "additionalDirectories")
# O campo obrigatório de cada tipo de gancho, da mesma página dos eventos.
HANDLER_FIELDS = {
    "command": ("command",), "http": ("url",), "mcp_tool": ("server", "tool"), "prompt": ("prompt",),
    "agent": ("prompt",),
}
# Tabela de eventos de https://code.claude.com/docs/en/hooks. Um nome errado nunca dispararia.
HOOK_EVENTS = set(
    "SessionStart Setup UserPromptSubmit UserPromptExpansion PreSkillShellCommand PreToolUse "
    "PermissionRequest PermissionDenied PostToolUse PostToolUseFailure PostToolBatch Notification "
    "MessageDisplay SubagentStart SubagentStop TaskCreated TaskCompleted Stop StopFailure Interrupt "
    "TeammateIdle InstructionsLoaded ConfigChange CwdChanged DirectoryAdded FileChanged "
    "WorktreeCreate WorktreeRemove PreCompact PostCompact PreModelSwitch PostModelSwitch Elicitation "
    "ElicitationResult SessionEnd".split()
)
FEATURE_TYPES = {"id": str, "title": str, "acceptance": list, "check": str, "passes": bool}
PROGRESS_SECTIONS = ["Agora", "Próximo", "Histórico"]
PROGRESS_MAX_LINES = 200
# Teto de description somada a when_to_use: https://code.claude.com/docs/en/skills
DESCRIPTION_MAX = 1536
AGENT_FIELDS = set(
    "name description tools disallowedTools model permissionMode maxTurns skills background "
    "omitClaudeMd effort isolation color autoCompactWindow memory initialPrompt mcpServers hooks "
    "experimental".split()
)
AGENT_MEMORY = ("user", "project", "local")
COMMAND_FIELDS = set(
    "description when_to_use argument-hint arguments disable-model-invocation user-invocable "
    "allowed-tools disallowed-tools model effort context agent background shell license compatibility "
    "hooks metadata".split()
)
SKILL_FIELDS = COMMAND_FIELDS | {"name", "paths"}
# Campos cujo valor é um mapa: o conteúdo de dentro não é conferido.
MAP_FIELDS = ("hooks", "metadata", "experimental", "mcpServers")
HOOK_SCRIPT = re.compile(r"\.claude/hooks/[\w.-]+\.py")
# Só a referência, sem valor padrão: ${VAR:-valor} poderia esconder um segredo.
HEADER_REFERENCE = re.compile(r"(?:(?:Bearer|Basic) )?\$\{[A-Za-z_][A-Za-z0-9_]*\}")


def parse_scalar(raw: str):
    if raw.startswith('"'):
        try:
            value, end = json.JSONDecoder().raw_decode(raw)
        except ValueError:
            raise ValueError("aspas duplas sem fechamento ou com escape inválido") from None
        rest = raw[end:]
    elif raw.startswith("'"):
        found = re.match(r"'((?:[^']|'')*)'", raw)
        if not found:
            raise ValueError("aspas simples sem fechamento")
        value, rest = found[1].replace("''", "'"), raw[found.end():]
    else:
        if raw[0] in "[{*&!|>%@`#":
            raise ValueError(f"valor que começa com {raw[0]} precisa de aspas")
        if ": " in raw or raw.endswith(":") or " #" in raw:
            raise ValueError("valor com dois-pontos ou # precisa de aspas")
        if raw in ("true", "false"):
            return raw == "true"
        return int(raw) if re.fullmatch(r"-?\d+", raw) else raw
    if rest.strip() and not re.match(r"\s+#", rest):
        raise ValueError("texto depois das aspas")
    return value


def parse_frontmatter(text: str) -> tuple:
    """Separa o cabeçalho `---` do corpo: devolve (metadados, corpo).

    Aceita só uma parte do YAML: `chave: valor`, `chave:` seguida de linhas `  - item`,
    textos entre aspas, true/false e inteiros. Fora disso, ValueError com a linha.
    O bloco recuado de um campo de MAP_FIELDS volta como texto, sem conferência.
    """
    lines = text.replace("\r\n", "\n").split("\n")
    if lines[0].rstrip() != "---":
        raise ValueError("linha 1: falta o cabeçalho entre ---")
    end = next((i for i, line in enumerate(lines[1:], 1) if line.rstrip() == "---"), None)
    if end is None:
        raise ValueError("linha 1: cabeçalho sem o --- final")
    metadata, open_key = {}, None
    for number, line in enumerate(lines[1:end], 2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if open_key in MAP_FIELDS and re.match(r"\s+\S|-\s", line):
            metadata[open_key] = (metadata[open_key] or "") + line + "\n"
            continue
        item = re.fullmatch(r"\s*-\s+(.*\S)\s*", line)
        pair = re.fullmatch(r"([A-Za-z_$][\w-]*):(?:\s+(.*?))?\s*", line)
        try:
            if item and open_key:
                metadata[open_key] = (metadata[open_key] or []) + [parse_scalar(item[1])]
            elif pair:
                key, raw = pair[1], pair[2]
                if key in metadata:
                    raise ValueError(f"chave repetida: {key}")
                metadata[key] = raw if raw and key in MAP_FIELDS else parse_scalar(raw) if raw else None
                open_key = None if raw else key
            else:
                raise ValueError("não entendi esta linha do cabeçalho")
        except ValueError as error:
            raise ValueError(f"linha {number}: {error}") from None
    return metadata, "\n".join(lines[end + 1:])


def is_text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def check_graph(root: Path, path: Path) -> list:
    data = graph.load(path)
    problems = graph.validate(data)[0]
    if problems:
        return problems
    for node in data["nodes"]:
        kind, _, agent = node.get("executor", "main").partition(":")
        if kind == "agent" and not (root / f".claude/agents/{agent}.md").is_file():
            problems.append(f"{node['id']}: o agente de {node['executor']} não existe: .claude/agents/{agent}.md")
    return problems


def check_features(root: Path, path: Path) -> list:
    data = graph.load(path)  # recusa chave repetida
    if not isinstance(data, dict) or set(data) != {"version", "features"}:
        return ["precisa ser um objeto com version e features"]
    problems = []
    if type(data["version"]) is not int or data["version"] != 1:
        problems.append("version precisa ser 1")
    if not isinstance(data["features"], list) or not data["features"]:
        return problems + ["features precisa ser uma lista com pelo menos um item"]
    seen = set()
    for position, feature in enumerate(data["features"], 1):
        if not isinstance(feature, dict) or set(feature) != set(FEATURE_TYPES):
            problems.append(f"item {position}: as chaves precisam ser {', '.join(FEATURE_TYPES)}")
            continue
        wrong = [key for key, kind in FEATURE_TYPES.items() if type(feature[key]) is not kind]
        if wrong:
            problems.append(f"item {position}: tipo errado em {', '.join(wrong)}")
            continue
        name = feature["id"]
        if not re.fullmatch(r"F\d{3}", name):
            problems.append(f"item {position}: id fora da forma F000: {name}")
        if name in seen:
            problems.append(f"id repetido: {name}")
        seen.add(name)
        if not is_text(feature["title"]) or not is_text(feature["check"]):
            problems.append(f"{name}: title e check não podem ser vazios")
        if not feature["acceptance"] or not all(is_text(text) for text in feature["acceptance"]):
            problems.append(f"{name}: acceptance precisa de pelo menos uma frase, todas em texto")
    return problems


def check_progress(root: Path, path: Path) -> list:
    lines = path.read_text(encoding="utf-8").splitlines()
    problems = []
    if lines[:1] != ["# Passagem de bastão"]:
        problems.append("a primeira linha precisa ser: # Passagem de bastão")
    if [line[3:].strip() for line in lines if line.startswith("## ")] != PROGRESS_SECTIONS:
        problems.append("as seções precisam ser, nesta ordem: " + ", ".join(PROGRESS_SECTIONS))
    if len(lines) > PROGRESS_MAX_LINES:
        problems.append(f"tem {len(lines)} linhas; o limite é {PROGRESS_MAX_LINES}")
    return problems


def check_ledger(root: Path, path: Path) -> list:
    problems = failure_log.check_text(path.read_text(encoding="utf-8"))
    return [f"linha {number}: {message}" for number, message in problems]


def check_permissions(permissions) -> list:
    if not isinstance(permissions, dict):
        return ["permissions precisa ser um objeto"]
    problems = []
    for key, rules in permissions.items():
        if key not in PERMISSION_LISTS:
            continue
        if not isinstance(rules, list) or not all(is_text(rule) for rule in rules):
            problems.append(f"permissions.{key} precisa ser uma lista de textos")
        else:
            repeated = sorted({rule for rule in rules if rules.count(rule) > 1})
            problems.extend(f"permissions.{key}: regra repetida: {rule}" for rule in repeated)
            problems.extend(
                f"permissions.{key}: use Edit(...) no lugar de {rule}" for rule in rules if rule.startswith("Write(")
            )
    return problems


def check_handler(root: Path, event: str, handler) -> list:
    if not isinstance(handler, dict):
        return [f"hooks.{event}: cada gancho precisa ser um objeto"]
    problems = []
    kind = handler.get("type")
    if kind not in HANDLER_FIELDS:
        return [f"hooks.{event}: type precisa ser um destes: {', '.join(HANDLER_FIELDS)}"]
    problems.extend(f"hooks.{event}: falta {key}" for key in HANDLER_FIELDS[kind] if not is_text(handler.get(key)))
    timeout = handler.get("timeout", 1)
    if type(timeout) not in (int, float) or timeout <= 0:
        problems.append(f"hooks.{event}: timeout precisa ser um número de segundos maior que zero")
    if handler.get("onFailure", "continue") not in ("block", "continue"):
        problems.append(f"hooks.{event}: onFailure precisa ser block ou continue")
    args = handler.get("args", [])
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        return problems + [f"hooks.{event}: args precisa ser uma lista de textos"]
    command = " ".join([str(handler.get("command", "")), *args])
    for script in sorted(set(HOOK_SCRIPT.findall(command))):
        if not (root / script).is_file():
            problems.append(f"hooks.{event}: o script {script} não existe")
    return problems


def check_settings(root: Path, path: Path) -> list:
    data = graph.load(path)  # recusa chave repetida
    if not isinstance(data, dict):
        return ["precisa ser um objeto JSON"]
    problems = []
    if not data.get("permissions") and not data.get("hooks"):
        problems.append("precisa ter permissions ou hooks com conteúdo; assim não protege nada")
    problems.extend(check_permissions(data.get("permissions", {})))
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        return problems + ["hooks precisa ser um objeto"]
    for event, groups in hooks.items():
        if event not in HOOK_EVENTS:
            problems.append(f"hooks.{event}: evento desconhecido, nunca dispararia")
        for group in groups if isinstance(groups, list) else [None]:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(handlers, list) or not handlers:
                problems.append(f"hooks.{event}: precisa ser uma lista de grupos com a lista hooks")
                continue
            if not isinstance(group.get("matcher", ""), str):
                problems.append(f"hooks.{event}: matcher precisa ser texto")
            for handler in handlers:
                problems.extend(check_handler(root, event, handler))
    return problems


def check_mcp(root: Path, path: Path) -> list:
    data = graph.load(path)  # recusa chave repetida
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return ["falta o objeto mcpServers"]
    problems = []
    for name, server in servers.items():
        if not isinstance(server, dict):
            problems.append(f"{name}: precisa ser um objeto")
            continue
        if server.get("type") == "http" or "url" in server:
            if not str(server.get("url", "")).startswith("https://"):
                problems.append(f"{name}: a url precisa começar com https://")
        headers = server.get("headers", {})
        if not isinstance(headers, dict):
            problems.append(f"{name}: headers precisa ser um objeto")
            continue
        # O valor nunca aparece na mensagem: pode ser um segredo.
        problems.extend(
            f"{name}: o cabeçalho {header} precisa ser uma referência ${{VAR}}, não um valor escrito"
            for header, value in headers.items()
            if not isinstance(value, str) or not HEADER_REFERENCE.fullmatch(value)
        )
    return problems


def check_fields(metadata: dict, required: tuple, allowed: set) -> list:
    problems = [f"falta {key}" for key in required if not is_text(metadata.get(key))]
    problems.extend(f"campo não aceito: {key}" for key in metadata if key not in allowed)
    return problems


def check_agent(root: Path, path: Path) -> list:
    metadata, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
    problems = check_fields(metadata, ("name", "description"), AGENT_FIELDS)
    if metadata.get("name") != path.stem:
        problems.append(f"name precisa ser igual ao nome do arquivo: {path.stem}")
    if "memory" in metadata and metadata["memory"] not in AGENT_MEMORY:
        problems.append(f"memory precisa ser {', '.join(AGENT_MEMORY[:-1])} ou {AGENT_MEMORY[-1]}")
    return problems


def check_skill(root: Path, path: Path) -> list:
    metadata, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
    problems = check_fields(metadata, ("name", "description"), SKILL_FIELDS)
    if metadata.get("name") != path.parent.name:
        problems.append(f"name precisa ser igual ao nome da pasta: {path.parent.name}")
    description = str(metadata.get("description") or "")
    if len(description) + len(str(metadata.get("when_to_use") or "")) > DESCRIPTION_MAX:
        problems.append(f"description passa de {DESCRIPTION_MAX} caracteres, somada a when_to_use")
    if "<" in description or ">" in description:
        problems.append("description não pode ter < nem >")
    return problems


def check_command(root: Path, path: Path) -> list:
    metadata, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
    return check_fields(metadata, ("description",), COMMAND_FIELDS)


def check_rule(root: Path, path: Path) -> list:
    text = path.read_text(encoding="utf-8")
    if text.split("\n", 1)[0].rstrip() != "---":
        return []
    return check_fields(parse_frontmatter(text)[0], (), {"paths"})


CHECKS = (
    (".harness/graph.json", check_graph),
    (".harness/features.json", check_features),
    (".harness/progress.md", check_progress),
    (".harness/failure-log.jsonl", check_ledger),
    (".claude/settings.json", check_settings),
    (".mcp.json", check_mcp),
    (".claude/agents/*.md", check_agent),
    (".claude/skills/*/SKILL.md", check_skill),
    (".claude/commands/*.md", check_command),
    (".claude/rules/*.md", check_rule),
)


REQUIRED = (
    ".harness/graph.json", ".harness/features.json", ".harness/progress.md", ".harness/failure-log.jsonl",
)


def find_check(name: str):
    for pattern, check in CHECKS:
        if name.count("/") == pattern.count("/") and fnmatch.fnmatchcase(name, pattern):
            return check
    return None


def relative_name(root: Path, given: str) -> str:
    path = Path(given).parent.resolve() / Path(given).name
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else given


def run_check(root: Path, name: str, check) -> list:
    try:
        return check(root, root / name)
    except json.JSONDecodeError as error:
        return [f"linha {error.lineno}: JSON inválido: {error.msg}"]
    except (OSError, ValueError) as error:
        return [str(error)]


def main() -> int:
    parser = argparse.ArgumentParser(description="Confere o formato dos arquivos de dados.")
    parser.add_argument("paths", nargs="*", help="arquivos (padrão: todos os que têm regra)")
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")

    root = graph.repo_root()
    selected = []
    count = 0
    if args.paths:
        names = [relative_name(root, path) for path in args.paths]
        selected = [(name, find_check(name)) for name in names if find_check(name)]
    else:
        for pattern, check in CHECKS:
            found = sorted(path.relative_to(root).as_posix() for path in root.glob(pattern))
            if not found and pattern in REQUIRED:
                print(f"{pattern}: arquivo obrigatório ausente")
                count += 1
            elif not found:
                print(f"ausente: {pattern}")
            selected.extend((name, check) for name in found)
    for name, check in selected:
        for message in run_check(root, name, check):
            print(f"{name}: {message}")
            count += 1
    print(f"formatos: {count} problema(s)" if count else f"formatos: ok ({len(selected)} arquivos)")
    return 1 if count else 0


if __name__ == "__main__":
    sys.exit(main())
