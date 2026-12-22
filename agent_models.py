"""Retarget OpenCode agent model pins from one prompt.

The operator proposes a provider/model[#variant] ID (for example the alias a
bapepper load just confirmed). select_agents() discovers every agent, prints
a numbered menu, prompts for comma-separated numbers, validates everything
up front and returns the plan -- nothing is written here:

  * agents declared in the opencode config dict (config["agents"]) are pinned
    in memory; the caller re-serialises its own config;
  * markdown agents under <root>/agents/ get their planned byte changes in
    the returned mapping, keyed by absolute path, values (previous, planned),
    so the caller can back up, review and write them.

Discovery fails closed:

  * config["agents"] must be an object of name -> entry objects; an entry's
    optional "model" must be a provider/model[#variant] string or absent
    (inherited);
  * <root>/agents/**/*.md: regular files only -- a symlink that leaves the
    tree is refused, not followed -- each with YAML frontmatter and at most
    one top-level "model:" line, double-quoted, single-quoted or bare;
  * a name claimed by two markdown files, or by both a markdown file and
    config["agents"], is ambiguous.

At the prompt: comma-separated numbers select agents (repeats collapse);
"none" selects nothing; blank input, q/quit, EOF or Ctrl-C raise Cancelled.
Retargeting keeps an agent's own #variant unless the proposed ID carries its
own, and agents/gmail.md additionally synchronises its "active model is not
X, stop before accessing mail." guard with the new model's base.
"""

import os
import re
from pathlib import Path
from typing import NamedTuple


# The same grammar the hybrid installer accepts for model pins:
# provider/model with an optional #variant, e.g. basalt/qwen4#high.
MODEL = r"[\w.-]+/[\w./:-]+"
PROVIDER_MODEL = re.compile(MODEL + r"(?:#[\w.-]+)?")

FRONTMATTER = re.compile(r"\A---(?P<eol>\r?\n)(?P<fm>.*?)^---\r?$", re.M | re.S)
MODEL_LINE = re.compile(r"^model:.*$", re.M)
GUARD = re.compile(r"active model is not ([^,\s]+), stop before accessing mail\.")


class Cancelled(Exception):
    """The operator cancelled at the agent prompt; nothing was planned."""


class AgentModelPlanError(ValueError):
    """Discovery or planning failed; the message is safe to show."""


class Agent(NamedTuple):
    """One discovered agent: a config entry or a markdown file, never both."""

    name: str
    current: str | None  # parsed provider/model[#variant]; None = inherited
    path: Path | None    # the markdown file; None = declared in config


def retarget(current, model):
    """The proposed ID wins; with no proposed variant, keep the agent's own."""
    if current is not None and "#" in current and "#" not in model:
        return model + current[current.index("#"):]
    return model


def parse_model_line(line):
    """One frontmatter 'model:' line -> (quote, value); quote None means bare.

    Accepts model: value, model: "value" and model: 'value' with optional
    gaps and an optional trailing CR; the value must be provider/model or
    provider/model#variant. Anything else is unsupported.
    """
    core = line[:-1] if line.endswith("\r") else line
    body = core[len("model:"):]
    value = body.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        quote, inner = value[0], value[1:-1]
    elif value and not re.search(r"""["'\s]""", value):
        quote, inner = None, value
    else:
        raise AgentModelPlanError(f"Unsupported model line: {core!r}")
    if not PROVIDER_MODEL.fullmatch(inner):
        raise AgentModelPlanError(
            f"Unsupported model in {core!r}: expected provider/model"
            " or provider/model#variant")
    return quote, inner


def rewrite_model_line(line, quote, new_value):
    """Rebuild one model line, keeping its gap, trailing space, CR and quotes."""
    has_cr = line.endswith("\r")
    core = line[:-1] if has_cr else line
    body = core[len("model:"):]
    lead = body[:len(body) - len(body.lstrip())]
    trail = body[len(body.rstrip()):]
    value = f"{quote}{new_value}{quote}" if quote else new_value
    return "model:" + lead + value + trail + ("\r" if has_cr else "")


def read_agent_file(path):
    """Frontmatter plus at most one model line, for one markdown agent file."""
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise AgentModelPlanError(f"{path}: agent file is not valid UTF-8") from None
    front = FRONTMATTER.match(text)
    if front is None:
        raise AgentModelPlanError(f"{path}: missing YAML frontmatter (---)")
    found = list(MODEL_LINE.finditer(front["fm"]))
    if len(found) > 1:
        raise AgentModelPlanError(f"{path}: {len(found)} model: lines in frontmatter")
    current = parse_model_line(found[0][0])[1] if found else None
    return Agent(path.stem, current, path)


def discover(root, config):
    """Every agent, sorted by name: config entries alongside markdown files."""
    if not isinstance(config, dict):
        raise AgentModelPlanError("config must be a dict")
    markdown = {}
    agents_dir = root / "agents"
    if agents_dir.is_symlink():
        raise AgentModelPlanError("Refusing a symlinked agents directory.")
    if agents_dir.exists() and not agents_dir.is_dir():
        raise AgentModelPlanError(f"{agents_dir}: expected a directory of agent files")
    if agents_dir.is_dir():
        resolved = agents_dir.resolve()
        # followlinks=False: a symlinked directory is never descended into,
        # so only regular files can ever be keyed into the plan.
        for dirpath, _dirnames, filenames in os.walk(agents_dir, followlinks=False):
            for filename in sorted(filenames):
                if Path(filename).suffix != ".md":
                    continue
                path = Path(dirpath) / filename
                if not path.is_file():
                    continue  # a broken link, a link to a directory, or a special file
                real = path.resolve()
                if not real.is_relative_to(resolved):
                    raise AgentModelPlanError(
                        f"{path}: symlink leaves agents/ through {real}")
                agent = read_agent_file(path)
                if agent.name in markdown:
                    raise AgentModelPlanError(
                        f"Duplicate agent name {agent.name!r}:"
                        f" {markdown[agent.name].path} and {path}")
                markdown[agent.name] = agent
    declared = config.get("agents", {})
    if not isinstance(declared, dict):
        raise AgentModelPlanError("config['agents'] must be an object")
    agents = {}
    for name, entry in declared.items():
        if not isinstance(entry, dict):
            raise AgentModelPlanError(f"config['agents'][{name!r}] must be an object")
        current = entry.get("model")
        if current is not None and (not isinstance(current, str)
                                    or not PROVIDER_MODEL.fullmatch(current)):
            raise AgentModelPlanError(
                f"config['agents'][{name!r}]: expected a provider/model[#variant]"
                " string or no model key")
        agents[name] = Agent(name, current, None)
    for name, agent in markdown.items():
        if name in agents:
            raise AgentModelPlanError(
                f"Agent {name!r} is defined by {agent.path} and by config['agents']")
        agents[name] = agent
    return sorted(agents.values(), key=lambda agent: agent.name)


def parse_selection(choice, agents):
    """One prompt line -> the chosen agents, in menu order."""
    choice = choice.strip()
    if not choice or choice.lower() in ("q", "quit"):
        raise Cancelled("Cancelled at the agent prompt.")
    if choice.lower() == "none":
        return []
    picked = []
    for token in choice.split(","):
        token = token.strip()
        if not token.isascii() or not token.isdigit():
            raise AgentModelPlanError(
                f"Invalid agent selection {choice!r}:"
                " expected comma-separated numbers")
        number = int(token)
        if not 1 <= number <= len(agents):
            raise AgentModelPlanError(
                f"Agent number {number} is outside the menu"
                + (f" (1-{len(agents)})." if agents else "."))
        if number not in picked:
            picked.append(number)
    return [agents[number - 1] for number in picked]


def prompt_selection(agents, model):
    """Numbered menu and one prompt; returns the chosen agents."""
    if agents:
        print("Agents:")
        for number, agent in enumerate(agents, 1):
            print(f"  {number}. {agent.name} ({agent.current or 'inherited'})")
    else:
        print("No agents found.")
    span = f"1-{len(agents)} comma-separated, " if agents else ""
    try:
        choice = input(f"Retarget agents to {model}? [{span}none, q] ")
    except (EOFError, KeyboardInterrupt):
        raise Cancelled("Cancelled at the agent prompt.") from None
    return parse_selection(choice, agents)


def sync_gmail_guard(text, current, new_value, path):
    """Synchronise agents/gmail.md's 'active model is not X' guard sentence."""
    old_base = current.split("#", 1)[0] if current is not None else None
    guards = list(GUARD.finditer(text))
    if len(guards) > 1:
        raise AgentModelPlanError(
            f"{path}: {len(guards)} Gmail model guards; cannot choose one safely")
    if not guards:
        if old_base is not None:
            raise AgentModelPlanError(
                f"{path}: the agent pins {old_base} but the guard sentence is missing")
        return text  # nothing to synchronise
    guard = guards[0]
    found = guard[1]
    if old_base is not None and found != old_base:
        raise AgentModelPlanError(
            f"{path}: the guard names {found} but the agent pins {old_base}")
    return text[:guard.start(1)] + new_value.split("#", 1)[0] + text[guard.end(1):]


def plan_markdown(agent, new_value, root):
    """(previous, planned) bytes for one selected markdown agent."""
    path = agent.path
    before = path.read_bytes()
    try:
        text = before.decode("utf-8")
    except UnicodeDecodeError:
        raise AgentModelPlanError(f"{path}: agent file is not valid UTF-8") from None
    front = FRONTMATTER.match(text)
    if front is None:
        raise AgentModelPlanError(f"{path}: missing YAML frontmatter (---)")
    found = list(MODEL_LINE.finditer(front["fm"]))
    if len(found) > 1:
        raise AgentModelPlanError(f"{path}: {len(found)} model: lines in frontmatter")
    if found:
        # Surgical replacement: everything around the model line survives.
        line = found[0][0]
        quote, current = parse_model_line(line)
        if current != agent.current:
            raise AgentModelPlanError(f"{path}: model changed during selection")
        offset = front.start("fm") + found[0].start()
        text = (text[:offset] + rewrite_model_line(line, quote, new_value)
                + text[offset + len(line):])
    else:
        # Inherited: pin it as the first frontmatter key, same line ending.
        if agent.current is not None:
            raise AgentModelPlanError(f"{path}: model changed during selection")
        start = front.start("fm")
        text = text[:start] + f'model: "{new_value}"' + front["eol"] + text[start:]
    if path.relative_to(root) == Path("agents/gmail.md"):
        text = sync_gmail_guard(text, agent.current, new_value, path)
    return before, text.encode("utf-8")


def select_agents(root, config, model):
    """Prompt for agent numbers; return the planned markdown changes.

    root      the OpenCode config directory (agents/ underneath)
    config    the parsed opencode config; selected JSON agents are pinned in
              memory as config["agents"][name]["model"]
    model     the proposed provider/model[#variant] ID

    Returns {absolute markdown path: (previous bytes, planned bytes)}; an
    agent already on the target is omitted. Raises Cancelled when the
    operator cancels, AgentModelPlanError when discovery or planning fails.
    Every plan is validated before the first in-memory config edit.
    """
    if not isinstance(model, str) or not PROVIDER_MODEL.fullmatch(model):
        raise AgentModelPlanError(
            f"Expected a provider/model[#variant] ID; got {model!r}")
    root = Path(root).resolve()
    agents = discover(root, config)
    changes = {}
    pins = []
    for agent in prompt_selection(agents, model):
        new_value = retarget(agent.current, model)
        if agent.path is None:
            pins.append((agent.name, new_value))
        else:
            before, after = plan_markdown(agent, new_value, root)
            if before != after:
                changes[agent.path] = (before, after)
    # The only edit: pin the JSON agents in memory, after every plan validated.
    for name, value in pins:
        config["agents"][name]["model"] = value
    return changes
