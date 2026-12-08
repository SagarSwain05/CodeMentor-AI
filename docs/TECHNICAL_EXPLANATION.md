# Coding Task Factory: Technical Explanation

## Objective and repository selection

The `task_factory` package implements the Innodata Hackathon Track 1 workflow without changing
the CodeMentor AI Reflex application. It targets the permitted `pallets/click` repository because
Click and the task factory both use Python and pytest. The default baseline is Click 8.2.1,
commit `fd183b2ced1cb5857784fe7fb22f4982f671f098`, released under BSD-3-Clause.

The repository allowlist currently contains only `pallets/click`; the other permitted projects
have different language toolchains and require their own baseline, test, and Docker strategies.
Do not pass an arbitrary URL or repository name to the CLI.

## Pipeline

`python -m task_factory run` performs the full five-axis workflow sequentially.
Use `python -m task_factory run --axis <axis> --count 1` to generate one axis at a time;
completed packages and evidence are persisted after each success. `--allow-existing-axis`
permits another candidate on a completed axis while still rejecting duplicate task IDs.

The workflow performs these steps:

1. Validate the approved repository and full commit hash, clone the upstream repository, and
   check out the requested commit detached.
2. Create an isolated Python environment, install Click and pytest, collect the existing test
   node IDs, and require the complete baseline suite to pass before generating tasks.
3. Profile public Python symbols, repository test files, recent Git history, and up to 5,000
   characters of related code/tests retrieved through CodeMentor AI's BM25 RAG service.
4. Generate one behaviorally distinct idea for each requested axis. Full runs request all five:
   type/validation, command routing/lifecycle, input/environment precedence, CLI output, and
   error handling/interactive UX. Incremental runs request only the selected axis.
5. In normal runs, ask the model for structured source replacements, an instruction, feature
   tests, and mutation changes. The factory applies replacements in a temporary worktree and asks
   Git to produce the unified patch; the model does not author raw diffs. Mutations are requested
   separately so they can be independently validated. Each replacement must be one complete
   top-level class or function matching its requested symbol; imports and helpers stay inside the
   replacement definition. Invalid candidates receive this contract as repair feedback, and the
   factory gates are not weakened. The submission packages were hand-authored after local model
   candidates repeatedly failed validation.
6. Validate in separate Git worktrees. Existing regression tests must pass on baseline; every
   feature test must fail on baseline; the solution must pass both groups; and every mutant must
   be killed by the feature tests. CodeMentor's syntax and security analyzers are also applied
   to patched Python source.
7. Package validated tasks using Harbor's task layout and run the Harbor `nop` and `oracle`
   passes. A task is accepted only when the observed rewards equal 0.0 and 1.0 respectively.
8. Save machine-readable run evidence to `output/tasks/validation_evidence/` and update
   `output/tasks/validation_report.md` after each accepted package.

Validation failures during synthesis are returned to the model for up to three sequential attempts.
Harbor/environment failures stop the run rather than being misrepresented as generation failures.

## Harbor package

Each generated task includes:

```text
<task-id>/
├── task.toml
├── instruction.md
├── environment/
│   └── Dockerfile
├── solution/
│   ├── fix.patch
│   └── solve.sh
└── tests/
    ├── fail_to_pass.json
    ├── pass_to_pass.json
    ├── run_tests.py
    ├── test.sh
    └── test_feature_<task-id>.py
```

The environment builds Click from a shallow fetch of the full baseline commit and installs
pytest and Click while building the image. Tests do not require external network access or
credentials at runtime. The test runner writes Harbor's reward to
`/logs/verifier/reward.txt`. The oracle publishes its patch as a Harbor artifact so the
separate verifier can apply and test it. Any regression failure gives 0.0; otherwise the
reward is the fraction of feature tests passing. Regression summaries must account for every
selected test and may contain only passes plus tests already marked skipped or xfailed; failures,
errors, unexpected passes, and deselections fail the regression gate.
The patch uses Harbor's conventional `/logs/artifacts` publish directory, which Harbor
collects and restores automatically for the separate verifier.

The task metadata records the repository, full `base_commit`, license, and variation axis.
The Harbor task manifest follows the current `schema_version = "1.4"` task format.

## Web inspector and local runner

The `/task-factory` page exposes the task instructions, `task.toml`, reference patch, validation
report, saved Harbor result/log files, and live run output. Artifact paths are resolved relative
to the repository, task selection is restricted to package directories with a manifest, symlinks
and path traversal are rejected, and displayed text is size-limited.

The hosted app is read-only. Live lint/nop/oracle execution is enabled only on a local host when
`TASK_FACTORY_ENABLE_HARBOR_RUNNER=1`, Harbor, and Docker are all available; Fly/Reflex Cloud
environment markers disable it regardless of the opt-in flag. The runner uses fixed argument
vectors and allowlisted task IDs/modes with `create_subprocess_exec` (no shell), limits concurrent
runs, streams bounded output, and terminates jobs after 45 minutes.

The page can dispatch one task-generation request to `.github/workflows/task-factory-generate.yml`.
The Reflex backend requires a configured shared admin token for each request and a separate
fine-grained GitHub token to dispatch the fixed workflow. The token is checked server-side and is
not stored in Reflex state. The workflow accepts only the configured Click variation axes and a
server-generated request ID, runs the existing CLI with Docker and Harbor on a GitHub-hosted
runner, and uploads task files plus validation logs as a 30-day Actions artifact. Model-provider
credentials are read only from GitHub Actions secrets. Generated packages are job-scoped and are
not written into the app's local inspector directory. The worker starts from the committed task
set, so generated task IDs must be unique and existing packages are preserved. No job is
dispatched until the app's
deployment secrets are configured; at least one model-provider Actions secret is also required
for the workflow to proceed past its configuration check.

## Reused CodeMentor AI components

- `gemini_service.generate_text` reuses configured LLM provider failover and JSON response mode.
- `rag_service.index_repo` and `retrieve_context` supply code and test examples to generation.
- `linter_service.check_errors` and `security_service.check_security` gate reference changes.

The app's UI, remote code execution, database, and GitHub zip snapshot code are not used in the
factory. Repository checkout is done with Git so the exact commit and worktrees are verifiable.

## Models and tools used

The local generation attempts used Ollama models `qwen2.5-coder:7b`, `mistral:latest`, and
`qwen2.5-coder:14b`. `qwen2.5-coder:14b` was the last attempted model, but its generated
candidates did not pass validation and were not accepted into the task packages. The accepted
reference changes and tests were authored directly against the pinned Click baseline. Ollama
requests use its native `/api/chat` endpoint with JSON response mode and a configurable context
size; the last attempt set `OLLAMA_CONTEXT_SIZE=16384` and `OLLAMA_REQUEST_DEADLINE=600`. The
service default deadline is 300 seconds.

The provider service supports Ollama, Groq, Gemini, and OpenAI, but no cloud provider or
user-supplied API key was used for these local-only attempts. The generation and validation
workflow uses CodeMentor AI's BM25 RAG, syntax and security analyzers, Git, Python, pytest 8.3.5,
Docker, and Harbor 0.25.0. Harbor packages are built from the pinned Click commit and do not
need model credentials at runtime.

## Operational requirements and limitations

- Install the project requirements, `harbor==0.25.*`, Git, and Docker.
- The default model path follows CodeMentor AI's provider failover. `--local-only` selects the
  configured Ollama model and clears cloud provider variables for the process. Never put keys in
  generated tasks, tests, Dockerfiles, or source control.
- The current automated strategy supports Click only and requires a host Python installation
  with `venv` support. It needs network access while cloning/building; generated task tests are
  designed to run offline after the Docker image is built.
- Generated task packages and validation evidence are written under `output/tasks/`; retain
  these validated outputs as submission artifacts.
- The current check blocks network/credential-oriented tests and restricts generated solution
  patches to `src/click/`. Review generated requirements and patches before submission, even when
  automated gates pass.
