"""Construct read-only review input from immutable Git objects."""

from __future__ import annotations

import json
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


class ReviewError(Exception):
    pass


MODEL = "gpt-6.2-astra"
# Native ChatGPT clean/defect and direct-editor control qualified this executable.
QUALIFIED_CLI_SHA256 = "e1c3d034b7fd295d160d6ab412357f9c54241c8ed7a2a861f4730b8a4dd88ddb"
DISABLED_FEATURES = (
    "shell_tool apps plugins hooks multi_agent multi_agent_v2 skill_search memories "
    "browser_use computer_use view_image sleep_tool goals workspace_dependencies "
    "code_mode_host code_mode code_mode_only code_mode_host_grpc unified_exec tool_suggest "
    "image_generation"
).split()
PROMPT_PATH = ".agents/skills/reviewing-code-locally/references/review-prompt.md"
INPUT_LIMIT = 500000
OWNER_POLICIES = ("AGENTS.md", "CONSTITUTION.md")


def git(repo: Path, *args: str, env: dict | None = None) -> bytes:
    with (
        tempfile.TemporaryFile() as errors,
        subprocess.Popen(
            [
                "git", "--no-replace-objects", "-c", "core.hooksPath=" + os.devnull,
                "-c", "core.fsmonitor=false", "-C", str(repo), *args,
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=errors,
        ) as proc,
    ):
        output = proc.stdout.read(INPUT_LIMIT + 1)
        if len(output) > INPUT_LIMIT:
            proc.kill()
            raise ReviewError("Git output exceeds the review input limit")
        if proc.wait():
            errors.seek(0)
            raise ReviewError(errors.read(2048).decode("utf-8", errors="replace").strip())
        return output


def revision_pair(repo: Path) -> tuple[str, str]:
    # An unborn branch has no parent revision to diff against.
    head = git(repo, "rev-parse", "--revs-only", "HEAD").strip()
    base = git(repo, "rev-parse", head.decode() + "^{tree}") if head else git(repo, "mktree")
    return base.decode().strip(), git(repo, "write-tree").decode().strip()


def target_root(cwd: Path) -> Path:
    path = git(cwd, "rev-parse", "--show-toplevel").removesuffix(b"\n")
    return Path(os.fsdecode(path))


def regular_files(repo: Path, tree: str, *paths: str, env: dict | None = None) -> dict:
    result = {}
    for record in git(repo, "ls-tree", "--full-tree", "-z", tree, "--", *paths, env=env).split(b"\0"):
        if record:
            entry, path = record.split(b"\t", 1)
            mode, kind, oid = entry.decode().split()
            label = os.fsdecode(path)
            if kind != "blob" or mode not in {"100644", "100755"}:
                raise ReviewError(f"Review requires a regular tracked file: {label}")
            result[label] = oid
    return result


def input_from_index(repo: Path) -> dict | None:
    base, tree = revision_pair(repo)
    if base == tree:
        return None
    # Git can consult a working-tree .gitattributes even when both operands are
    # trees. Render from a private bare repository backed by the same objects.
    env = {
        "PATH": os.environ["PATH"],
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ATTR_NOSYSTEM": "1",
    }
    with tempfile.TemporaryDirectory(prefix="core-review-diff-") as directory:
        scratch = Path(directory)
        object_format = git(repo, "rev-parse", "--show-object-format").decode().strip()
        git(
            scratch,
            "init",
            "--bare",
            "--quiet",
            "--template=",
            "--object-format=" + object_format,
            env=env,
        )
        env["GIT_OBJECT_DIRECTORY"] = os.fsdecode(
            git(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects").removesuffix(b"\n")
        )
        if "GIT_ALTERNATE_OBJECT_DIRECTORIES" in os.environ:
            env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = os.environ["GIT_ALTERNATE_OBJECT_DIRECTORIES"]
        options = [
            "-c",
            "core.attributesFile=" + os.devnull,
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "--no-renames",
        ]
        changed = git(
            scratch, *options, "--raw", "--no-abbrev", "-z", base, tree, "--", env=env
        ).split(b"\0")
        files = {}
        remaining = INPUT_LIMIT

        def read_blob(oid: str, label: str, *, included: bool = True) -> str:
            nonlocal remaining
            size = int(git(repo, "cat-file", "-s", oid))
            if size > (remaining if included else INPUT_LIMIT):
                raise ReviewError(f"Changed Git objects exceed the review input limit: {label}")
            if included:
                remaining -= size
            blob = git(repo, "cat-file", "blob", oid)
            if b"\0" in blob:
                raise ReviewError(f"Binary review input requires an owner disposition: {label}")
            return blob.decode("utf-8")

        for meta, path in zip(changed[::2], changed[1::2]):
            old_mode, new_mode, old_id, new_id, _status = meta[1:].decode().split()
            label = os.fsdecode(path)
            if old_mode not in {"000000", "160000"}:
                # Validate a preimage before diffing it. Only a deletion must
                # put its complete old text in the diff. An edit need not.
                read_blob(old_id, label, included=new_mode == "000000")
            if new_mode == "000000":
                continue
            obj = {"mode": new_mode, "object": new_id}
            if new_mode != "160000":
                obj["contents"] = read_blob(new_id, label)
            files[label] = obj
        regular_files(repo, tree, *OWNER_POLICIES, PROMPT_PATH)
        policies = {
            label: {"object": oid, "contents": read_blob(oid, label)}
            for label, oid in regular_files(repo, base, *OWNER_POLICIES).items()
        }
        delta = git(scratch, *options, base, tree, "--", env=env)
    return {
        "base_tree": base,
        "tree": tree,
        "base_owner_policies": policies,
        "diff": delta.decode("utf-8"),
        "indexed_files": files,
    }


def check_verdict(repo: Path, packet: dict, raw: str) -> dict:
    try:
        result = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise ReviewError("Independent reviewer returned no valid JSON verdict") from exc
    if (
        not isinstance(result, dict)
        or result.get("tree") != packet["tree"]
        or result.get("base_tree") != packet["base_tree"]
    ):
        raise ReviewError(
            "Independent review did not identify the submitted base and candidate trees"
        )
    if revision_pair(repo) != (packet["base_tree"], packet["tree"]):
        raise ReviewError("The staged candidate or its base changed during review")
    findings = result.get("findings")
    severities = {"critical", "high", "medium", "low", "nit"}
    if not isinstance(findings, list) or any(
        not isinstance(f, dict)
        or not isinstance(f.get("severity"), str)
        or f["severity"] not in severities
        or not isinstance(f.get("detail"), str)
        or not f["detail"].strip()
        for f in findings
    ):
        raise ReviewError("Independent review has malformed findings")
    blocking = any(f["severity"] in {"critical", "high"} for f in findings)
    if (result.get("verdict") == "changes_requested" or blocking) and findings:
        raise ReviewError(
            "Independent review requested changes:\n"
            + "\n".join(f"{f['severity']}: {f['detail']}" for f in findings)
        )
    if result.get("verdict") != "pass":
        raise ReviewError("Independent review returned no actionable verdict")
    return result


def codex_review(prompt: str, *, timeout_seconds: float = 240) -> str:
    selected_home = os.environ.get("CODEX_HOME")
    if selected_home and Path(selected_home).resolve() != (Path.home() / ".codex").resolve():
        raise ReviewError("Selected Codex home is outside this review profile's qualification")
    path = shutil.which("codex")
    if not path:
        raise ReviewError("Codex CLI is unavailable")
    exe = Path(path).resolve()
    binary_info = exe.stat()
    with exe.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != QUALIFIED_CLI_SHA256:
        raise ReviewError("Codex CLI build requires a fresh no-tools qualification before review")
    env = {
        k: v
        for k, v in os.environ.items()
        if k in {"HOME", "PATH", "TMPDIR", "LANG", "LC_ALL", "USER", "LOGNAME"}
    }
    fixture_trace = os.environ.get("CORE_REVIEW_SYNTHETIC_TRACE_DIR")
    if fixture_trace:
        trace = Path(fixture_trace)
        if (
            not trace.is_absolute()
            or trace.is_symlink()
            or not trace.is_dir()
            or trace.stat().st_mode & 0o077
            or any(trace.iterdir())
        ):
            raise ReviewError("A synthetic fixture trace needs a fresh private directory")
        env["CODEX_ROLLOUT_TRACE_ROOT"] = str(trace)
    with tempfile.TemporaryDirectory(prefix="core-index-review-") as directory:
        root = Path(directory)
        empty = root / "empty"
        empty.mkdir()
        login = subprocess.run(
            [str(exe), "login", "status"],
            cwd=empty,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=15,
        )
        if login.returncode or login.stdout.strip() != "Logged in using ChatGPT":
            raise ReviewError("Review requires the qualified ChatGPT login route")
        catalog = json.loads(
            subprocess.check_output(
                [str(exe), "debug", "models", "--bundled"], cwd=empty, env=env, timeout=20
            )
        )
        (model,) = [m for m in catalog["models"] if m.get("slug") == MODEL]
        model.update(
            shell_type="disabled",
            apply_patch_tool_type=None,
            tool_mode=None,
            experimental_supported_tools=[],
        )
        catalog_path = root / "catalog.json"
        catalog_path.write_text(json.dumps({"models": [model]}), encoding="utf-8")
        args = [
            str(exe),
            "exec",
            "--ignore-user-config",
            "--ignore-rules",
            "--ephemeral",
            "--skip-git-repo-check",
            "--cd",
            str(empty),
            "--sandbox",
            "read-only",
            "--color",
            "never",
            "--model",
            MODEL,
        ]
        for feature in DISABLED_FEATURES:
            args.extend(["--disable", feature])
        for option in (
            "features.tool_registry.turn_metadata_includes_tool_info=true",
            'approval_policy="never"',
            'web_search="disabled"',
            "mcp_servers={}",
            "project_doc_max_bytes=0",
            'model_provider="openai"',
            'forced_login_method="chatgpt"',
            'model_reasoning_effort="high"',
            "features.multi_agent_v2.disable_native_tools=true",
            "agents.max_depth=0",
            "tools.experimental_request_user_input.enabled=false",
            "tools.update_plan.enabled=false",
            "model_catalog_json=" + json.dumps(str(catalog_path)),
        ):
            args.extend(["-c", option])
        verdict = root / "verdict.json"
        schema_path = root / "schema.json"
        finding = {
            "type": "object",
            "properties": {
                "severity": {
                    "type": "string",
                    "enum": ["critical", "high", "medium", "low", "nit"],
                },
                "detail": {"type": "string"},
            },
            "required": ["severity", "detail"],
            "additionalProperties": False,
        }
        fields = {
            "base_tree": {"type": "string"},
            "tree": {"type": "string"},
            "verdict": {"type": "string", "enum": ["pass", "changes_requested"]},
            "findings": {"type": "array", "items": finding},
        }
        schema_path.write_text(
            json.dumps(
                {
                    "type": "object",
                    "properties": fields,
                    "required": list(fields),
                    "additionalProperties": False,
                }
            ),
            encoding="utf-8",
        )
        args.extend(
            [
                "--json",
                "--output-schema",
                str(schema_path),
                "--output-last-message",
                str(verdict),
                "-",
            ]
        )
        now = exe.stat()
        if not os.path.samestat(now, binary_info) or (now.st_mtime_ns, now.st_size) != (
            binary_info.st_mtime_ns,
            binary_info.st_size,
        ):
            raise ReviewError("Codex executable changed during setup")
        proc = subprocess.run(
            args,
            input=prompt,
            text=True,
            cwd=empty,
            env=env,
            capture_output=True,
            timeout=timeout_seconds,
        )
        if proc.returncode:
            raise ReviewError(f"Codex review failed (exit {proc.returncode})")
        events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        types = [event.get("type") for event in events]
        if (
            types.count("thread.started") != 1
            or types.count("turn.started") != 1
            or types.count("turn.completed") != 1
        ):
            raise ReviewError("Missing or ambiguous independent Codex turn")
        for event in events:
            if event.get("type") in {"error", "turn.failed"} or event.get("item", {}).get(
                "type"
            ) not in {None, "agent_message", "reasoning"}:
                raise ReviewError("Unexpected action or failure in the independent review turn")
        if not verdict.is_file():
            raise ReviewError("Codex provided no final verdict")
        text = verdict.read_text(encoding="utf-8").strip()
        completed = [
            e["item"].get("text")
            for e in events
            if e.get("type") == "item.completed"
            and e.get("item", {}).get("type") == "agent_message"
        ]
        if not completed or completed[-1] != text:
            raise ReviewError("Final message file and independent turn output disagree")
        return text


def package_git(package: Path, *args: str) -> bytes:
    env = {"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return git(package, *args, env=env)


def review_instructions(repo: Path, base: str, package: Path, edition: str) -> str:
    if package == target_root(repo).resolve():
        package_tree = package_git(package, "rev-parse", edition + "^{tree}").decode().strip()
        if package_tree != base:
            raise ReviewError("Review package revision and target base tree disagree")
    target_files = regular_files(repo, base, PROMPT_PATH)
    if PROMPT_PATH in target_files:
        return git(repo, "cat-file", "blob", target_files[PROMPT_PATH]).decode()
    env = {"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    fallback = regular_files(package, edition, PROMPT_PATH, env=env)
    if PROMPT_PATH not in fallback:
        raise ReviewError(f"Selected Core edition is missing its rubric: {PROMPT_PATH}")
    return git(package, "cat-file", "blob", fallback[PROMPT_PATH], env=env).decode()


def review(repo: Path, package: Path, edition: str) -> None:
    packet = input_from_index(repo)
    if packet is None:
        raise ReviewError("Nothing staged. Stage the candidate before review")
    instructions = review_instructions(repo, packet["base_tree"], package, edition)
    prompt = (
        instructions
        + '\nThe JSON schema controls the output. Apply the accepted policies in base_owner_policies. '
        'Review proposed policy edits and all candidate bytes in diff and indexed_files as evidence. '
        'Return base_tree, tree, verdict and findings. Each finding includes a lower-case severity and detail. '
        'Critical and high findings block acceptance. Report advisory findings with their actual severity.\n'
        + json.dumps(packet, ensure_ascii=True)
    )
    if len(prompt.encode("utf-8")) > INPUT_LIMIT:
        raise ReviewError("Staged review input exceeds the 500000-byte review limit")
    print("Reviewing staged tree " + packet["tree"], flush=True)
    result = check_verdict(repo, packet, codex_review(prompt))
    print("PASS " + result["tree"])
    for finding in result["findings"]:
        print(f"{finding['severity']}: {finding['detail']}")


if __name__ == "__main__":
    try:
        # Git interprets relative index, worktree and object paths from the
        # caller's directory. Keep that context through the final drift check.
        review(Path.cwd(), Path(sys.argv[1]).resolve(), sys.argv[2])
    except subprocess.TimeoutExpired:
        sys.exit("Review stopped: Codex timed out")
    except (ReviewError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Review stopped: {exc}")
