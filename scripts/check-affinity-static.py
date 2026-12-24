"""Read-only recipe checks for an unreleased Windows affinity launcher.

Native compilation and execution are intentionally absent, not runtime flags.
An asInvoker manifest does not lower a High/System caller, and file names,
paths, integrity labels and hashes do not authenticate a publisher. Only a
separately reviewed, authorized ordinary-user Windows environment may build
and run a future candidate. This module reports no Windows acceptance.
"""

from argparse import ArgumentParser
import ast
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
NAME = "PowerPlanManager-InitialAffinity"
DISABLED_EXIT = 78
REAL_INPUTS = (
    "affinity_launcher.py",
    "desktop/__init__.py",
    "desktop/scheduling/__init__.py",
    "desktop/rules/__init__.py",
    "desktop/scheduling/local_initial_affinity_host.py",
    "desktop/scheduling/local_initial_affinity_image.py",
    "desktop/scheduling/local_initial_affinity_selector.py",
    "desktop/scheduling/local_initial_affinity_token.py",
    "desktop/scheduling/local_initial_affinity_win.py",
    "desktop/rules/rule_profile_win_interactive.py",
    "desktop/rules/rule_profile_win_token.py",
)
GATES = {
    "desktop/scheduling/local_initial_affinity_host.py": "_HOST_ENABLED",
    "desktop/scheduling/local_initial_affinity_win.py": "_RELEASE_ENABLED",
}
ASM1 = "urn:schemas-microsoft-com:asm.v1"
ASM3 = "urn:schemas-microsoft-com:asm.v3"
MANIFEST = f"""<?xml version="1.0" encoding="UTF-8"?>
<assembly xmlns="{ASM1}" manifestVersion="1.0">
  <assemblyIdentity name="{NAME}" version="1.0.0.0" processorArchitecture="amd64" type="win32" />
  <trustInfo xmlns="{ASM3}">
    <security>
      <requestedPrivileges>
        <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
      </requestedPrivileges>
    </security>
  </trustInfo>
</assembly>
""".encode("utf-8")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _must_false(source, name):
    tree = ast.parse(source)
    targets = [item for item in ast.walk(tree) if isinstance(item, ast.Name)
               and item.id == name and isinstance(item.ctx, (ast.Store, ast.Del))]
    literal = [node for node in tree.body if isinstance(node, ast.Assign)
               and len(node.targets) == 1 and len(targets) == 1 and node.targets[0] is targets[0]
               and isinstance(node.value, ast.Constant) and node.value.value is False]
    if len(literal) != 1:
        raise ValueError(f"Expected a single literal disabled build gate: {name}")


def _not_link(path, *, stop=None):
    for ancestor in (path, *path.parents):
        info = ancestor.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Symlink or reparse point in test build")
        if ancestor == stop:
            break


def _snapshot(src):
    values = {}
    for rel in REAL_INPUTS:
        path = src.joinpath(*rel.split("/"))
        _not_link(path, stop=src)
        if not path.is_file():
            raise ValueError(f"Missing fixed launcher input: {rel}")
        values[rel] = path.read_bytes()
    for rel, gate in GATES.items():
        _must_false(values[rel], gate)
    return values


def _validate_xml(raw):
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as error:
        raise ValueError("Malformed embedded application manifest") from error
    requested = "{" + ASM3 + "}requestedExecutionLevel"
    route = "/".join("{" + ASM3 + "}" + element for element in (
        "trustInfo", "security", "requestedPrivileges", "requestedExecutionLevel"
    ))
    expected = root.findall(route)
    declarations = [node for node in root.iter()
                    if str(node.tag).rpartition("}")[2] == "requestedExecutionLevel"]
    if (root.tag != "{" + ASM1 + "}assembly" or len(declarations) != 1
            or declarations != expected or expected[0].tag != requested
            or expected[0].attrib != {"level": "asInvoker", "uiAccess": "false"}):
        raise ValueError("Unsafe or ambiguous embedded helper privileges")


def _fixed_entry(raw):
    tree = ast.parse(raw)
    if ast.get_docstring(tree) is not None:
        tree.body = tree.body[1:]
    expected = ast.parse(
        'from desktop.scheduling.local_initial_affinity_host import main\n'
        'if __name__ == "__main__":\n'
        '    raise SystemExit(main())\n'
    )
    if ast.dump(tree) != ast.dump(expected):
        raise ValueError("The standalone entry is not the fixed, argument-free entry")


def _check_known_routes(src):
    guarded = {"affinity_launcher", "local_initial_affinity_host", "local_initial_affinity_win",
               "local_initial_affinity_selector", "run_local_initial_affinity_once"}
    known = {"affinity_launcher.py", "desktop/scheduling/local_initial_affinity_host.py",
             "desktop/scheduling/local_initial_affinity_selector.py"}
    _not_link(src)
    for path in src.rglob("*.py"):
        _not_link(path, stop=src)
        if path.relative_to(src).as_posix() in known:
            continue
        for node in ast.walk(ast.parse(path.read_bytes())):
            values = []
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                values.extend(item.name for item in node.names)
                if isinstance(node, ast.ImportFrom) and node.module:
                    values.append(node.module)
            if isinstance(node, ast.Name):
                values.append(node.id)
            if isinstance(node, ast.Attribute):
                values.append(node.attr)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                values.append(node.name)
            if isinstance(node, ast.Constant) and type(node.value) is str:
                values.append(node.value)
            if any(value.rsplit(".", 1)[-1] in guarded or value == NAME + ".exe" for value in values):
                raise ValueError("Unexpected launcher reference outside its fixed entry: " + path.name)


def _expected_entry_results():
    # These are static acceptance expectations, not observations. Exit 1 may
    # be a bootloader failure; only 78 is meaningful to this recipe.
    return {"no_arguments": DISABLED_EXIT, "unexpected_argument": DISABLED_EXIT}


def static_review():
    src = ROOT / "src"
    source = _snapshot(src)
    _fixed_entry(source["affinity_launcher.py"])
    _check_known_routes(src)
    _validate_xml(MANIFEST)
    return {
        "scope": "static_recipe_only",
        "native_build_and_execution": "blocked_pending_authorized_standard_user_environment",
        "checked_known_python_entry_references_only": True,
        "requires_trusted_source_and_output": True,
        "publisher_verified": False,
        "ordinary_user_positive_acceptance": False,
        "expected_manifest_not_read_from_pe": {"level": "asInvoker", "uiAccess": False},
        "expected_exit_codes_not_observed": _expected_entry_results(),
        "source_sha256_consistency_only": {name: _sha(raw) for name, raw in source.items()},
    }


def main():
    ArgumentParser(description=__doc__).parse_args()
    try:
        print(json.dumps(static_review(), indent=2))
    except (OSError, SyntaxError, ValueError) as error:
        print(f"Static launcher recipe review failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
