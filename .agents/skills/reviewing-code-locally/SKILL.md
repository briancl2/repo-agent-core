---
name: reviewing-code-locally
description: Review an exact staged Git candidate with an independent Codex reviewer through make review.
---

# Review staged changes

Run `make review` in the target repository before committing. The published Make recipe loads the launcher and Python runner from committed Git objects. For Core's initial cutover at `0475608`, the recipe and launcher pin the two bootstrap blobs for independent review. The runner compares the current HEAD tree to the staged tree. The unchanged or previous root owner policies govern review, including when the candidate edits or deletes them. Staged file contents and proposed changes to policy come from the candidate Git objects. Binary or oversized inputs require a separate owner disposition.

The normal ChatGPT login supplies its user-wide instructions. The reviewer runs with an empty working directory and the tool configuration qualified for the named CLI build. The runner takes the [review prompt](references/review-prompt.md) from the target's base tree or, for first adoption, the selected published Core revision. Proposed prompt changes reach the reviewer as candidate evidence. Current owner policy comes from `AGENTS.md` and `CONSTITUTION.md`. Before adoption, an owner should carry forward any applicable legacy guidance to its maintained instructions. The runner prints the candidate identity and findings. A missing or malformed result, conflicting tree identity, timeout, failed backend, or blocking finding stops the command.

Make reads the working-copy Makefile. For changes to the review machinery, or if the target recipe is untrusted, use the published launcher from outside the target instead. From the target directory, set `core` to the path of a Core checkout and `edition` to the full accepted commit ID present there. A shallow checkout at that commit suffices. The invocation below ignores the target recipe and reads the launcher, runner and fallback rubric from immutable Git objects. On Core's first cutover, independently review the exact candidate, including the bootstrap blob pins, and materialize its accepted Makefile externally before running `make review` against the final index.

```sh
(
    set -e
    launcher=.agents/skills/reviewing-code-locally/scripts/local_review.sh
    program=$(env -i PATH="$PATH" GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
        git --no-replace-objects -C "$core" cat-file blob "$edition:$launcher")
    bash -c "$program" -- "$core" "$edition"
)
```

The recorded tool qualification used the ChatGPT seat on macOS, model `gpt-6.2-astra` at high effort. Both restricted synthetic cases had an empty effective tool registry. Restoring only editor support exposed exactly one direct `apply_patch` in the native request metadata. The restricted clean and defective cases produced distinct, correct decisions. Qualify another build or launch profile with equivalent native structural and semantic controls before adding it to the supported set. Account access is evaluated at invocation.

For an intentionally synthetic qualification, `CORE_REVIEW_SYNTHETIC_TRACE_DIR` enables Codex's native trace in a fresh private directory. The trace contains the synthetic request and user-wide context. Keep it private and inspect only the structural tool metadata. Ordinary review leaves this setting unset.
