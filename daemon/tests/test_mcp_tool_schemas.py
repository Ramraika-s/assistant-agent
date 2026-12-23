"""Hermetic regression tests for strict MCP tool schema normalization and all tool definitions."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp_servers.github_mcp.client import (  # noqa: E402
    _VALID_ISSUE_STATES,
    _VALID_MERGE_METHODS,
)
from mcp_servers.github_mcp.server import mcp as github_mcp  # noqa: E402
from mcp_servers.google_workspace.client import _VALID_DRIVE_ROLES  # noqa: E402
from mcp_servers.google_workspace.server import mcp as google_mcp  # noqa: E402

from assistant_agent.agent.orchestrator import (  # noqa: E402
    BROWSER_TOOL_SCHEMAS,
    CLOUD_TOOL_SCHEMAS,
    DATA_TOOL_SCHEMAS,
    MEMORY_TOOL_SCHEMAS,
    SKILL_TOOL_SCHEMAS,
    SUBAGENT_DELEGATE_TOOL_SCHEMA,
    TOOLS_ACTIVATE_TOOL_SCHEMA,
    VISION_INSPECT_TOOL_SCHEMA,
)
from assistant_agent.mcp import MCPHub, MCPServerSpec, normalize_tool_input_schema  # noqa: E402

MAX_DESCRIPTION_CHARS = 500

_EXPECTED_CONNECTORS_ENUM = [
    "coding",
    "google",
    "github",
    "browser",
    "dev_ops",
    "fedora_sys",
    "web_search",
    "files_rag",
    "data",
    "kde_wayland",
]

_PACKAGED_SERVER_SPECS: dict[str, tuple[str, str, str]] = {
    "fedora_sys": (
        "mcp_fedora_sys.server",
        "mcp_fedora_sys.validators",
        "['SYSTEMD_SCOPES', 'SYSTEMD_ACTIONS', 'DNF_ACTIONS', 'JOURNAL_PRIORITIES']",
    ),
    "dev_ops": (
        "mcp_dev_ops.server",
        "mcp_dev_ops.validators",
        "['PODMAN_ACTIONS']",
    ),
    "files_rag": (
        "mcp_files_rag.server",
        "",
        "[]",
    ),
    "kde_wayland": (
        "mcp_kde_wayland.server",
        "mcp_kde_wayland.validators",
        "['NOTIFY_URGENCIES', 'SCREENSHOT_MODES', 'AUDIO_ACTIONS', "
        "'AUDIO_TARGETS', 'POWER_PROFILES']",
    ),
    "web_search": (
        "mcp_web_search.server",
        "mcp_web_search.tools",
        "['ALLOWED_CATEGORIES']",
    ),
}


def _dump_packaged_server(server_dir: str) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    server_mod, const_mod, const_names_expr = _PACKAGED_SERVER_SPECS[server_dir]
    python_bin = REPO_ROOT / "mcp_servers" / server_dir / ".venv" / "bin" / "python"
    assert python_bin.is_file(), f"Missing venv python for {server_dir}: {python_bin}"
    script = (
        "import asyncio, importlib, json\n"
        f"srv = importlib.import_module({server_mod!r})\n"
        "tools = asyncio.run(srv.mcp.list_tools())\n"
        "tool_payload = [\n"
        "    {'name': t.name, 'description': t.description or '', 'inputSchema': t.inputSchema}\n"
        "    for t in tools\n"
        "]\n"
        "consts = {}\n"
        f"if {const_mod!r}:\n"
        f"    cmod = importlib.import_module({const_mod!r})\n"
        f"    for cname in {const_names_expr}:\n"
        "        consts[cname] = sorted(getattr(cmod, cname))\n"
        "print(json.dumps({'tools': tool_payload, 'consts': consts}))\n"
    )
    proc = subprocess.run(
        [str(python_bin), "-c", script],
        cwd=str(REPO_ROOT / "mcp_servers" / server_dir),
        text=True,
        capture_output=True,
        check=True,
    )
    payload = json.loads(proc.stdout)
    return payload["tools"], payload["consts"]


def _dump_inprocess_server(server_mcp: Any) -> list[dict[str, Any]]:
    tools = asyncio.run(server_mcp.list_tools())
    return [
        {
            "name": t.name,
            "description": t.description or "",
            "inputSchema": t.inputSchema,
        }
        for t in tools
    ]


def _all_builtin_tool_schemas() -> list[dict[str, Any]]:
    return [
        TOOLS_ACTIVATE_TOOL_SCHEMA,
        VISION_INSPECT_TOOL_SCHEMA,
        *MEMORY_TOOL_SCHEMAS,
        *SKILL_TOOL_SCHEMAS,
        *DATA_TOOL_SCHEMAS,
        *BROWSER_TOOL_SCHEMAS,
        *CLOUD_TOOL_SCHEMAS,
        SUBAGENT_DELEGATE_TOOL_SCHEMA,
    ]


def _assert_no_defs_refs_or_nullable_anyof(node: Any, path: str) -> None:
    if isinstance(node, list):
        for idx, item in enumerate(node):
            _assert_no_defs_refs_or_nullable_anyof(item, f"{path}[{idx}]")
        return
    if not isinstance(node, dict):
        return
    assert "$defs" not in node, f"{path}: unexpected $defs remaining"
    assert "definitions" not in node, f"{path}: unexpected definitions remaining"
    assert "$ref" not in node, f"{path}: unexpected $ref remaining"
    if isinstance(node.get("anyOf"), list):
        has_null = any(isinstance(b, dict) and b.get("type") == "null" for b in node["anyOf"])
        assert not has_null, f"{path}: nullable anyOf was not flattened: {node['anyOf']!r}"
    for key, value in node.items():
        _assert_no_defs_refs_or_nullable_anyof(value, f"{path}.{key}")


def _assert_strict_objects_and_property_descriptions(
    node: Any,
    path: str,
    *,
    is_root: bool = False,
) -> None:
    if isinstance(node, list):
        for idx, item in enumerate(node):
            _assert_strict_objects_and_property_descriptions(item, f"{path}[{idx}]")
        return
    if not isinstance(node, dict):
        return

    is_object = is_root or node.get("type") == "object" or "properties" in node
    if is_object:
        assert node.get("type") == "object", f"{path}: expected type='object'"
        add_props = node.get("additionalProperties")
        assert add_props is False or isinstance(add_props, dict), (
            f"{path}: expected additionalProperties=False or dict map, got {add_props!r}"
        )
        if is_root:
            assert add_props is False, f"{path}: root schema must set additionalProperties=False"
            assert isinstance(node.get("properties"), dict), f"{path}: root missing properties dict"

        props = node.get("properties")
        if isinstance(props, dict):
            for prop_name, prop_schema in props.items():
                assert isinstance(prop_schema, dict), f"{path}.{prop_name}: schema must be dict"
                pdesc = prop_schema.get("description")
                assert isinstance(pdesc, str) and pdesc.strip(), (
                    f"{path}.{prop_name}: missing property description"
                )
                _assert_strict_objects_and_property_descriptions(prop_schema, f"{path}.{prop_name}")

    for key in ("items", "additionalProperties"):
        if key in node and isinstance(node[key], (dict, list)):
            _assert_strict_objects_and_property_descriptions(node[key], f"{path}.{key}")
    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        if isinstance(node.get(key), list):
            _assert_strict_objects_and_property_descriptions(node[key], f"{path}.{key}")


def test_normalize_tool_input_schema_inlines_defs_flattens_nullable_and_preserves_maps() -> None:
    raw = {
        "$defs": {
            "Priority": {"type": "string", "enum": ["err", "info"]},
            "Item": {
                "type": "object",
                "properties": {
                    "label": {"type": "string", "description": "Label text."},
                },
                "required": ["label"],
            },
        },
        "type": "object",
        "properties": {
            "priority": {
                "anyOf": [{"$ref": "#/$defs/Priority"}, {"type": "null"}],
                "default": None,
                "description": "Syslog priority.",
                "title": "Priority",
            },
            "tag": {
                "anyOf": [{"type": "null"}, {"type": "string"}],
                "description": "Optional tag.",
                "title": "Tag",
            },
            "item": {"$ref": "#/$defs/Item"},
            "value": {
                "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}],
                "description": "Non-nullable union.",
            },
            "labels": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Free-form map.",
            },
        },
    }

    normalized = normalize_tool_input_schema(raw)

    assert "$defs" in raw, "normalizer must not mutate input schema"
    _assert_no_defs_refs_or_nullable_anyof(normalized, "root")
    assert normalized["type"] == "object"
    assert normalized["additionalProperties"] is False

    prio = normalized["properties"]["priority"]
    assert prio["type"] == "string"
    assert prio["enum"] == ["err", "info"]
    assert prio["default"] is None
    assert prio["description"] == "Syslog priority."
    assert prio["title"] == "Priority"

    tag = normalized["properties"]["tag"]
    assert tag["type"] == "string"
    assert tag["description"] == "Optional tag."
    assert tag["title"] == "Tag"

    item = normalized["properties"]["item"]
    assert item["type"] == "object"
    assert item["additionalProperties"] is False
    assert item["properties"]["label"]["type"] == "string"

    value = normalized["properties"]["value"]
    assert isinstance(value.get("anyOf"), list)
    assert len(value["anyOf"]) == 2

    labels = normalized["properties"]["labels"]
    assert labels["type"] == "object"
    assert labels["additionalProperties"] == {"type": "string"}


def test_normalize_tool_input_schema_supports_definitions_and_parameterless_tools() -> None:
    assert normalize_tool_input_schema(None) == {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }
    assert normalize_tool_input_schema({}) == {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }

    with_definitions = {
        "definitions": {"Mode": {"type": "string", "enum": ["fast", "safe"]}},
        "type": "object",
        "properties": {"mode": {"$ref": "#/definitions/Mode", "description": "Run mode."}},
    }
    normalized = normalize_tool_input_schema(with_definitions)
    assert "definitions" not in normalized
    assert normalized["properties"]["mode"]["enum"] == ["fast", "safe"]
    assert normalized["properties"]["mode"]["description"] == "Run mode."
    assert normalized["additionalProperties"] is False


def test_mcp_hub_register_discovered_tools_normalizes_schemas() -> None:
    hub = MCPHub(server_specs=())
    spec = MCPServerSpec(name="custom", command="echo", args=())
    fake_tool = SimpleNamespace(
        name="lookup",
        description="Look up a key.",
        inputSchema={
            "type": "object",
            "properties": {
                "scope": {
                    "anyOf": [{"type": "string", "enum": ["a", "b"]}, {"type": "null"}],
                    "description": "Scope filter.",
                }
            },
        },
    )
    hub._register_discovered_tools(spec, session=object(), raw_tools=[fake_tool])  # type: ignore[arg-type]
    openai_tools = hub.list_openai_tools()
    assert len(openai_tools) == 1
    params = openai_tools[0]["function"]["parameters"]
    assert params["additionalProperties"] is False
    assert params["properties"]["scope"]["type"] == "string"
    assert params["properties"]["scope"]["enum"] == ["a", "b"]
    assert "anyOf" not in params["properties"]["scope"]


def test_all_builtin_tool_schemas_are_strict_and_documented() -> None:
    builtins = _all_builtin_tool_schemas()
    assert len(builtins) == 21

    by_name: dict[str, dict[str, Any]] = {}
    for entry in builtins:
        fn = entry["function"]
        name = fn["name"]
        desc = fn["description"]
        params = fn["parameters"]
        assert isinstance(desc, str) and desc.strip(), f"{name}: empty description"
        assert len(desc) <= MAX_DESCRIPTION_CHARS, (
            f"{name}: description too long ({len(desc)} > {MAX_DESCRIPTION_CHARS})"
        )
        _assert_no_defs_refs_or_nullable_anyof(params, name)
        _assert_strict_objects_and_property_descriptions(params, name, is_root=True)
        by_name[name] = params

    assert "NOT skills" in builtins[0]["function"]["description"]
    cloud_consult = by_name["cloud__consult"]
    assert cloud_consult["properties"]["prefer_pool"]["enum"] == ["auto", "free", "paid"]
    assert cloud_consult["properties"]["prefer_pool"]["default"] == "auto"

    subagent = by_name["subagent__delegate"]
    connectors = subagent["properties"]["tasks"]["items"]["properties"]["connectors"]
    assert connectors["items"]["enum"] == _EXPECTED_CONNECTORS_ENUM


def test_all_python_mcp_server_schemas_and_enums_match_validators() -> None:
    expected_counts = {
        "fedora_sys": 9,
        "dev_ops": 8,
        "files_rag": 8,
        "kde_wayland": 8,
        "web_search": 2,
        "google": 12,
        "github": 12,
    }

    servers: dict[str, tuple[dict[str, dict[str, Any]], dict[str, list[str]]]] = {}
    for server_dir in _PACKAGED_SERVER_SPECS:
        tools, consts = _dump_packaged_server(server_dir)
        assert len(tools) == expected_counts[server_dir], (
            f"{server_dir}: expected {expected_counts[server_dir]} tools, got {len(tools)}"
        )
        tool_map: dict[str, dict[str, Any]] = {}
        for tool in tools:
            name = f"{server_dir}.{tool['name']}"
            desc = tool["description"]
            assert isinstance(desc, str) and desc.strip(), f"{name}: empty description"
            assert len(desc) <= MAX_DESCRIPTION_CHARS, (
                f"{name}: description too long ({len(desc)} > {MAX_DESCRIPTION_CHARS})"
            )
            norm = normalize_tool_input_schema(tool["inputSchema"])
            _assert_no_defs_refs_or_nullable_anyof(norm, name)
            _assert_strict_objects_and_property_descriptions(norm, name, is_root=True)
            tool_map[tool["name"]] = norm
        servers[server_dir] = (tool_map, consts)

    for srv_name, srv_mcp, consts in (
        ("google", google_mcp, {"_VALID_DRIVE_ROLES": sorted(_VALID_DRIVE_ROLES)}),
        (
            "github",
            github_mcp,
            {
                "_VALID_ISSUE_STATES": sorted(_VALID_ISSUE_STATES),
                "_VALID_MERGE_METHODS": sorted(_VALID_MERGE_METHODS),
            },
        ),
    ):
        tools = _dump_inprocess_server(srv_mcp)
        assert len(tools) == expected_counts[srv_name]
        tool_map = {}
        for tool in tools:
            name = f"{srv_name}.{tool['name']}"
            desc = tool["description"]
            assert isinstance(desc, str) and desc.strip(), f"{name}: empty description"
            assert len(desc) <= MAX_DESCRIPTION_CHARS, (
                f"{name}: description too long ({len(desc)} > {MAX_DESCRIPTION_CHARS})"
            )
            norm = normalize_tool_input_schema(tool["inputSchema"])
            _assert_no_defs_refs_or_nullable_anyof(norm, name)
            _assert_strict_objects_and_property_descriptions(norm, name, is_root=True)
            tool_map[tool["name"]] = norm
        servers[srv_name] = (tool_map, consts)

    # Zero-drift enum checks against exact validator constants.
    fs_tools, fs_consts = servers["fedora_sys"]
    assert (
        sorted(fs_tools["systemd_status"]["properties"]["scope"]["enum"])
        == fs_consts["SYSTEMD_SCOPES"]
    )
    assert (
        sorted(fs_tools["journalctl_query"]["properties"]["scope"]["enum"])
        == fs_consts["SYSTEMD_SCOPES"]
    )
    assert fs_tools["journalctl_query"]["properties"]["priority"]["type"] == "string"
    assert (
        sorted(fs_tools["journalctl_query"]["properties"]["priority"]["enum"])
        == fs_consts["JOURNAL_PRIORITIES"]
    )
    assert (
        sorted(fs_tools["systemd_user_action"]["properties"]["action"]["enum"])
        == fs_consts["SYSTEMD_ACTIONS"]
    )
    assert (
        sorted(fs_tools["systemd_system_action"]["properties"]["action"]["enum"])
        == fs_consts["SYSTEMD_ACTIONS"]
    )
    assert (
        sorted(fs_tools["dnf_install_upgrade"]["properties"]["action"]["enum"])
        == fs_consts["DNF_ACTIONS"]
    )

    do_tools, do_consts = servers["dev_ops"]
    assert (
        sorted(do_tools["podman_container_action"]["properties"]["action"]["enum"])
        == do_consts["PODMAN_ACTIONS"]
    )

    kw_tools, kw_consts = servers["kde_wayland"]
    assert (
        sorted(kw_tools["desktop_notify"]["properties"]["urgency"]["enum"])
        == kw_consts["NOTIFY_URGENCIES"]
    )
    assert (
        sorted(kw_tools["screenshot_capture"]["properties"]["mode"]["enum"])
        == kw_consts["SCREENSHOT_MODES"]
    )
    assert (
        sorted(kw_tools["audio_set_control"]["properties"]["action"]["enum"])
        == kw_consts["AUDIO_ACTIONS"]
    )
    assert (
        sorted(kw_tools["audio_set_control"]["properties"]["target"]["enum"])
        == kw_consts["AUDIO_TARGETS"]
    )
    assert (
        sorted(kw_tools["power_profile_set"]["properties"]["profile"]["enum"])
        == kw_consts["POWER_PROFILES"]
    )

    # web_search.categories stays a plain string wire type documenting allowed categories.
    ws_tools, ws_consts = servers["web_search"]
    cat_prop = ws_tools["web_search"]["properties"]["categories"]
    assert cat_prop["type"] == "string"
    assert "enum" not in cat_prop
    for allowed_cat in ws_consts["ALLOWED_CATEGORIES"]:
        assert allowed_cat in cat_prop["description"]

    g_tools, g_consts = servers["google"]
    assert (
        sorted(g_tools["drive_share"]["properties"]["role"]["enum"])
        == g_consts["_VALID_DRIVE_ROLES"]
    )

    gh_tools, gh_consts = servers["github"]
    assert (
        sorted(gh_tools["list_issues"]["properties"]["state"]["enum"])
        == gh_consts["_VALID_ISSUE_STATES"]
    )
    assert (
        sorted(gh_tools["list_prs"]["properties"]["state"]["enum"])
        == gh_consts["_VALID_ISSUE_STATES"]
    )
    assert (
        sorted(gh_tools["merge_pr"]["properties"]["merge_method"]["enum"])
        == gh_consts["_VALID_MERGE_METHODS"]
    )
