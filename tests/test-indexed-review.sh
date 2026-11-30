#!/usr/bin/env bash
set -euo pipefail

while IFS= read -r variable; do unset "$variable"; done < <(git rev-parse --local-env-vars)
unset GIT_CONFIG_COUNT
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 GIT_ATTR_NOSYSTEM=1
skill_dir="$(cd "$(dirname "$0")/../.agents/skills/reviewing-code-locally/scripts" && pwd)"
python3 -I -B - "$skill_dir" <<'PY'
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("indexed_review", Path(sys.argv[1]) / "indexed_review.py")
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)
package = Path(sys.argv[1]).parents[3]

with tempfile.TemporaryDirectory() as directory:
    repo = Path(directory).resolve()
    def git(*args):
        subprocess.run(["git", "-C", directory, *args], check=True, capture_output=True)

    git("init", "-q")
    assert review.input_from_index(repo) is None
    source = repo / "pricing.py"
    rubric = repo / review.PROMPT_PATH
    rubric.parent.mkdir(parents=True)
    rubric.write_text("Previously accepted review rubric.")
    binary = repo / "image.bin"
    binary.write_bytes(b"baseline\0binary")
    (repo / "AGENTS.md").write_text("Accepted owner policy.")
    (repo / "CONSTITUTION.md").write_text("Accepted constitution.")
    source.write_text("def net(price, discount):\n    return price - discount\n")
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "commit", "-qm", "Fixture baseline")
    source.write_text("def net(price, discount):\n    return price + discount\n")
    (repo / "AGENTS.md").write_text("Use the staged owner instruction.")
    git("add", "pricing.py", "AGENTS.md")
    git("rm", "-q", "CONSTITUTION.md")
    source.write_text("UNSTAGED_SENTINEL")
    (repo / "AGENTS.md").write_text("UNSTAGED_POLICY")
    (repo / "private").write_text("UNTRACKED_SENTINEL")
    (repo / "linked").symlink_to(repo / "private")
    git("add", "linked")
    rubric.write_text("CANDIDATE_RUBRIC")
    git("add",review.PROMPT_PATH)
    (repo / ".gitattributes").write_text("pricing.py -diff\n")
    packet = review.input_from_index(repo)
    fixture_head = review.git(repo, "rev-parse", "HEAD").decode().strip()
    assert review.review_instructions(repo, packet["base_tree"], repo, fixture_head) == "Previously accepted review rubric."
    try:
        review.review_instructions(repo, packet["tree"], repo, fixture_head)
    except review.ReviewError as exc:
        assert "target base tree disagree" in str(exc)
    else:
        raise AssertionError("Mismatched package and target base passed")
    assert packet["base_owner_policies"]["AGENTS.md"]["contents"] == "Accepted owner policy."
    assert packet["base_owner_policies"]["CONSTITUTION.md"]["contents"] == "Accepted constitution."
    assert "CONSTITUTION.md" not in packet["indexed_files"]
    assert packet["indexed_files"][review.PROMPT_PATH]["contents"] == "CANDIDATE_RUBRIC"
    assert "+    return price + discount" in packet["diff"], packet["diff"]
    serialized = json.dumps(packet)
    assert "return price + discount" in serialized and "staged owner instruction" in serialized
    assert not any(marker in serialized for marker in ("UNSTAGED_SENTINEL","UNSTAGED_POLICY","UNTRACKED_SENTINEL"))
    verdict = {"base_tree":packet["base_tree"], "tree":packet["tree"], "verdict":"pass", "findings":[]}
    assert review.check_verdict(repo, packet, json.dumps(verdict)) == verdict
    def reject(value, expected):
        try:
            review.check_verdict(repo, packet, value)
        except review.ReviewError as exc:
            assert expected in str(exc), str(exc)
        else:
            raise AssertionError("Unexpected review success")
    reject("", "no valid JSON")
    reject(json.dumps(dict(verdict, tree="wrong")), "did not identify")
    finding = {"severity":"high", "detail":"discounts are added"}
    reject(json.dumps(dict(verdict, verdict="changes_requested", findings=[finding])), "discounts are added")
    reject(json.dumps(dict(verdict, findings=[finding])), "high: discounts are added")
    with patch.dict(os.environ, {"CODEX_HOME": ""}), patch.object(review.shutil, "which", return_value=None):
        try:
            review.codex_review("synthetic control")
        except review.ReviewError as exc:
            assert "unavailable" in str(exc)
        else:
            raise AssertionError("Missing Codex CLI passed")
    git("add","pricing.py")
    reject(json.dumps(verdict), "changed during review")
    for data in (None, b"now text"):
        if data is None:
            binary.unlink()
        else:
            binary.write_bytes(data)
        git("add", "-A", "--", "image.bin")
        try:
            review.input_from_index(repo)
        except review.ReviewError as exc:
            assert "Binary review input" in str(exc)
        else:
            raise AssertionError("Binary preimage passed")
    git("restore","--staged","image.bin")
    (repo/"large.txt").write_bytes(b"A"*(review.INPUT_LIMIT+1))
    git("add","large.txt")
    try:
        review.input_from_index(repo)
    except review.ReviewError as exc:
        assert "input limit" in str(exc)
    else:
        raise AssertionError("Oversized Git object passed")
    with patch.dict(os.environ, {"CODEX_HOME": str(repo/"different-profile")}):
        try:
            review.codex_review("synthetic control")
        except review.ReviewError as exc:
            assert "Selected Codex home" in str(exc)
        else:
            raise AssertionError("Unqualified account profile passed")

    empty_tree = subprocess.check_output(["git", "-C", directory, "mktree"], input=b"").decode().strip()
with tempfile.TemporaryDirectory() as directory:
    repo = Path(directory).resolve()
    git("init", "-q")
    scripts = repo / ".agents/skills/reviewing-code-locally/scripts"
    scripts.mkdir(parents=True)
    shutil.copy(package / "Makefile", repo / "Makefile")
    shutil.copy(Path(sys.argv[1]) / "local_review.sh", scripts / "local_review.sh")
    prompt_path = repo / review.PROMPT_PATH
    prompt_path.parent.mkdir(parents=True)
    prompt_path.write_text("Published rubric.")
    runner = scripts / "indexed_review.py"
    runner.write_text("print('committed reviewer')\n")
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "commit", "-qm", "Adopt review command")
    runner.write_text("print('proposed reviewer')\n")
    git("add", str(runner))
    runner.write_text("print('working directory reviewer')\n")
    (scripts / "local_review.sh").write_text("echo 'working directory launcher'\n")
    output = subprocess.check_output(["make", "--no-print-directory", "review"], cwd=repo, text=True)
    assert output.strip() == "committed reviewer", output
    with tempfile.TemporaryDirectory() as consumers:
        shallow = Path(consumers) / "package"
        git("clone", "-q", "--depth=1", repo.as_uri(), str(shallow))
        assert review.git(shallow, "rev-parse", "--is-shallow-repository").strip() == b"true"
        edition = review.git(shallow, "rev-parse", "HEAD").decode().strip()
        (repo / "Makefile").write_text("review:\n\t@echo 'modified target recipe'\n")
        with patch.dict(os.environ, {"GIT_DIR": str(repo / ".git"), "GIT_WORK_TREE": str(repo)}):
            assert review.review_instructions(repo, empty_tree, shallow, edition) == "Published rubric."
            launcher_path = ".agents/skills/reviewing-code-locally/scripts/local_review.sh"
            launcher = review.package_git(shallow, "cat-file", "blob", edition + ":" + launcher_path).decode()
            output = subprocess.check_output(["bash", "-c", launcher, "--", str(shallow), edition], cwd=repo, text=True)
            assert output.strip() == "committed reviewer", output

with tempfile.TemporaryDirectory() as directory:
    repo = Path(directory).resolve()
    git("init", "-q")
    def commit():
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "commit", "-qm", "Fixture change")
    content = ("accepted text\n" * 20000) + "old ending\n"
    source = repo / "long.txt"
    source.write_text(content)
    git("add", "long.txt")
    commit()
    source.write_text(content.replace("old ending", "new ending"))
    git("add", "long.txt")
    hooks = repo / "fixture-hooks"
    hooks.mkdir()
    (hooks / "post-index-change").symlink_to(shutil.which("true") or "/usr/bin/true")
    git("config", "core.hooksPath", str(hooks))
    assert review.git(repo, "config", "--get", "core.hooksPath").decode().strip() == os.devnull
    trace = repo / "git-events"
    with patch.dict(os.environ, {"GIT_TRACE2_EVENT": str(trace)}):
        packet = review.input_from_index(repo)
        assert len(json.dumps(packet).encode()) < review.INPUT_LIMIT
        assert "+new ending" in packet["diff"]
        verdict = {k: packet[k] for k in ("tree", "base_tree")}
        verdict.update(verdict="pass", findings=[])
        assert review.check_verdict(repo, packet, json.dumps(verdict)) == verdict
    assert not any(json.loads(line).get("child_class") == "hook" for line in trace.read_text().splitlines())
    policy = repo / "AGENTS.md"
    policy.write_text("Accepted policy.")
    git("add", "AGENTS.md")
    commit()
    policy.unlink()
    policy.symlink_to("long.txt")
    git("add", "AGENTS.md")
    try:
        review.input_from_index(repo)
    except review.ReviewError as exc:
        assert "regular tracked file: AGENTS.md" in str(exc)
    else:
        raise AssertionError("Unsupported proposed policy was accepted")
    rubric = repo / review.PROMPT_PATH
    rubric.parent.mkdir(parents=True)
    rubric.symlink_to("long.txt")
    git("add", review.PROMPT_PATH)
    commit()
    rubric.unlink()
    policy.unlink()
    git("add", "-u")
    source.write_text("replacement\n")
    git("add", "long.txt")
    try:
        review.input_from_index(repo)
    except review.ReviewError as exc:
        assert "regular tracked file: AGENTS.md" in str(exc)
    else:
        raise AssertionError("Symlinked base policy was omitted")
    head = review.git(repo, "rev-parse", "HEAD").decode().strip()
    base, _ = review.revision_pair(repo)
    try:
        review.review_instructions(repo, base, repo, head)
    except review.ReviewError as exc:
        assert review.PROMPT_PATH in str(exc)
    else:
        raise AssertionError("Unsupported rubric was accepted")

with tempfile.TemporaryDirectory() as directory:
    spaced = Path(directory).resolve() / "target "
    spaced.mkdir()
    subprocess.run(["git", "-C", str(spaced), "init", "-q"], check=True)
    assert review.target_root(spaced) == spaced
    nested = spaced / "nested"
    nested.mkdir()
    with patch.dict(os.environ, {"GIT_DIR": str(spaced / ".git"), "GIT_INDEX_FILE": "alternate.index"}):
        (spaced / "at-root").write_text("root index")
        (nested / "at-caller").write_text("caller index")
        subprocess.run(["git", "add", "at-root"], cwd=spaced, check=True)
        subprocess.run(["git", "add", "at-caller"], cwd=nested, check=True)
        oid = subprocess.check_output(["git", "hash-object", "-w", "--stdin"], cwd=nested, input=b"text content").strip()
        subprocess.run(["git", "update-index", "-z", "--index-info"], cwd=nested, input=b"100644 " + oid + b"\tfile-\xff\x00", check=True)
        expected = subprocess.check_output(["git", "write-tree"], cwd=nested, text=True).strip()
        assert expected != subprocess.check_output(["git", "write-tree"], cwd=spaced, text=True).strip()
        packet = review.input_from_index(nested)
        assert packet["tree"] == expected and "at-caller" in packet["indexed_files"]
        assert "at-root" not in packet["indexed_files"]
        assert any(os.fsencode(label).endswith(b"file-\xff") for label in packet["indexed_files"])
        assert json.loads(json.dumps(packet, ensure_ascii=True).encode("utf-8")) == packet
print("PASS: index-only inputs, base/tree identity, verdict and drift controls")
PY
