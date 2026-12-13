#!/usr/bin/env python3
"""Offline structural validation of the plugin (used in CI, where the
`claude` CLI is not installed). `claude plugin validate .` remains the
authoritative check and is run locally before releases."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
errors = []


def err(msg):
    errors.append(msg)


def load(p):
    try:
        return json.loads((ROOT / p).read_text())
    except Exception as ex:  # noqa: BLE001
        err(f"{p}: invalid JSON ({ex})")
        return {}


plugin = load(".claude-plugin/plugin.json")
market = load(".claude-plugin/marketplace.json")
if plugin.get("name") != "ai-media-buyer-pro":
    err("plugin name must stay ai-media-buyer-pro (namespace compatibility)")
if not re.fullmatch(r"\d+\.\d+\.\d+", str(plugin.get("version", ""))):
    err("plugin version must be semver")
names = [p.get("name") for p in market.get("plugins", [])]
if "ai-media-buyer-pro" not in names:
    err("marketplace does not list ai-media-buyer-pro")
if market.get("name") != "ai-media-buyer-marketplace":
    err("marketplace name changed (breaks existing install commands)")

sys.path.insert(0, str(ROOT / "src"))
from ai_media_buyer import __version__  # noqa: E402

if __version__ != plugin.get("version"):
    err(f"engine version {__version__} != plugin.json {plugin.get('version')}")
pyproject = (ROOT / "pyproject.toml")
if pyproject.exists() and f'version = "{plugin.get("version")}"' not in pyproject.read_text():
    err("pyproject.toml version does not match plugin.json")


def frontmatter(path):
    t = path.read_text()
    m = re.match(r"^---\n(.*?)\n---\n", t, re.S)
    if not m:
        err(f"{path.relative_to(ROOT)}: missing YAML frontmatter")
        return {}
    out = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith(" "):
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


skills = sorted((ROOT / "skills").glob("*/SKILL.md"))
if not skills:
    err("no skills found")
for s in skills:
    fm = frontmatter(s)
    if fm.get("name") != s.parent.name:
        err(f"{s.relative_to(ROOT)}: name '{fm.get('name')}' must equal directory '{s.parent.name}'")
    if not fm.get("description"):
        err(f"{s.relative_to(ROOT)}: description required")
for a in sorted((ROOT / "agents").glob("*.md")):
    fm = frontmatter(a)
    if not fm.get("name") or not fm.get("description"):
        err(f"{a.relative_to(ROOT)}: agent needs name and description")

hooks = load("hooks/hooks.json")
for ev, entries in (hooks.get("hooks") or {}).items():
    for e in entries:
        for h in e.get("hooks", []):
            for ref in re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/([^\"\s]+)", h.get("command", "")):
                if not (ROOT / ref).exists():
                    err(f"hooks.json references missing file {ref}")

# every engine command a skill tells Claude to run must exist in the CLI
cli = (ROOT / "scripts/amb.py").read_text()
known = set(re.findall(r'add_parser\("([a-z-]+)"', cli))
for s in skills + sorted((ROOT / "agents").glob("*.md")):
    for cmd in re.findall(r"scripts/amb\"?\s+([a-z][a-z-]+)", s.read_text()):
        if cmd not in known:
            err(f"{s.relative_to(ROOT)}: references unknown engine command '{cmd}'")

for schema in (ROOT / "config").glob("*.schema.json"):
    load(str(schema.relative_to(ROOT)))

if errors:
    print("\n".join("ERROR: " + e for e in errors))
    sys.exit(1)
print(f"OK: plugin {plugin['version']}, {len(skills)} skills, marketplace {market['name']}")
