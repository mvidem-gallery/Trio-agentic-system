"""Schema migrations of a project's .agents/ between plugin versions.

    python migrate.py --check        # exit 0: up to date, 3: migration needed, 4: plugin too old
    python migrate.py --plan         # show what would change
    python migrate.py --apply        # apply and commit the new trio.yaml on dev (as the human)

/trio:start applies migrations on its own and lists them in its report.

Each migration upgrades schema_version N -> N+1. Version 1 is the first layout,
so there is nothing to migrate yet; the framework is here so that future
plugin versions can add steps without changing /trio:start.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trio_lib as T  # noqa: E402

# from_version -> (description, function(root, cfg_text) -> new_cfg_text)
MIGRATIONS: dict[int, tuple[str, callable]] = {}


def _ver_tuple(v: str):
    return tuple(int(x) if x.isdigit() else 0 for x in str(v).split("."))


def status(root) -> tuple[int, list[str]]:
    cfg = T.load_config(root)
    msgs = []
    proj = int(cfg.get("schema_version", 1))
    if _ver_tuple(T.plugin_version()) < _ver_tuple(cfg.get("plugin_min_version", "0")):
        return 4, [f"plugin {T.plugin_version()} is older than plugin_min_version {cfg.get('plugin_min_version')}; "
                   "update the plugin with /plugin."]
    if proj > T.SCHEMA_VERSION:
        return 4, [f".agents/ schema {proj} is newer than this plugin supports ({T.SCHEMA_VERSION}); update the plugin."]
    if proj == T.SCHEMA_VERSION:
        return 0, [f".agents/ schema {proj} is current."]
    for v in range(proj, T.SCHEMA_VERSION):
        msgs.append(f"{v} -> {v + 1}: {MIGRATIONS[v][0]}")
    return 3, msgs


def apply(root):
    code, _ = status(root)
    if code != 3:
        return code
    import config as C
    dev = T.load_config(root)["git"]["dev_branch"]
    text = T.show_file(root, dev, ".agents/trio.yaml")
    if text is None:
        text = (T.agents_dir(root) / "trio.yaml").read_text("utf-8")
    cfg = T.yaml_load(text)
    start = int(cfg.get("schema_version", 1))
    for v in range(start, T.SCHEMA_VERSION):
        text = MIGRATIONS[v][1](root, text)
    C.commit_config_on_dev(root, text, f"Upgrade the Trio settings to schema {T.SCHEMA_VERSION}")
    return 0


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--check", action="store_true")
    g.add_argument("--plan", action="store_true")
    g.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    root = T.find_project_root()
    if not root:
        print("not inside a Trio project", file=sys.stderr)
        return 1
    code, msgs = status(root)
    print("\n".join(msgs))
    if a.apply and code == 3:
        return apply(root)
    return code


if __name__ == "__main__":
    sys.exit(main())
