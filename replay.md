# Milestone 4 replay instructions

- Name(s): Jiahao Chen Zhou, Seoyoon Jeong
- UNI(s): jc6980, sj3477

How staff replay your final setup ("All improvements") from an empty `/app` and run the hidden
tests. Keep every change inside the repo.

- **Files changed or added:**
  - `mini-swe-agent/src/minisweagent/agents/default.py`: working memory (notes file, budget meter,
    context trimming, early-submit hold), submit check with its cold boot and boot gate, kill guard
    (kill by name or of the agent's own PIDs), contract ledger hooks (off).
  - `mini-swe-agent/src/minisweagent/agents/interactive.py`: applies the submit holds and the kill
    guard to the agent class the harness uses.
  - `mini-swe-agent/src/minisweagent/tools/api_coverage.py` and `tools/__init__.py`: the probes the
    submit check runs (routes, behaviour rules, access rules, stability, `--resilience`, `--cold-boot`).
  - `mini-swe-agent/src/minisweagent/tools/cold_boot.py`: stops the cluster, starts it with `/app/start.sh`
    alone and runs the core flow (used by `--cold-boot` and by the boot gate).
  - `mini-swe-agent/src/minisweagent/tools/contract_probes.py`: extra contract probes (off in the final setup).
  - `mini-swe-agent/src/minisweagent/tools/contract_ledger.py`, `mini-swe-agent/tests/tools/`: the
    contract ledger and its tests (off in the final setup).
  - `mini-swe-agent/src/minisweagent/models/litellm_model.py`: loads `litellm.cost_calculator`
    explicitly, so the run's cost (and the $3 cap) is recorded on current litellm versions.
  - `mini-swe-agent/pyproject.toml`: registers the `api-coverage` and `contract-ledger` commands.
  - `tasks/slack-clone-course/course-staff-files/final_task/agent_llm_config/mswea-openai-gpt-5.6-luna-no-reasoning.yaml`
    and `mswea-bedrock-gpt-5.6-luna-no-reasoning.yaml`: the prompt text for each improvement (inside
    `{% if %}` blocks) and the flags in the `agent:` section. The two files have the same `agent:`
    section. The final setup's flags are already set:
    `api_coverage_tool: false`, `memory: true`, `contract_ledger: false`, `submit_check: true`,
    `submit_check_cold_boot: true`, `submit_check_contract_probes: false`, `kill_guard: true`.
  - `tasks/slack-clone-course/course-staff-files/final_task/environment/milestone-specs/milestone-4-specs/README.md`:
    the only file in `/spec`. It says there are no specs and that `/spec` must not be edited.
- **Setup steps:**
  1. Nothing to install beyond the course setup (Docker, `uv`, key in `dev.env`). The agent code is
     installed into the container by the run itself.
  2. Link the spec folder (the run script refuses to start without it):
     ```bash
     cd tasks/slack-clone-course/student-files
     ln -sfn ../course-staff-files/final_task/environment/milestone-specs/milestone-4-specs spec
     ```
  3. Do not change any flag in the yaml: the committed values are the final setup.
- **Commands:**
  ```bash
  cd tasks/slack-clone-course/student-files
  ./run_student_openai.sh 4
  ```
  Our Milestone 4 runs used the course's Bedrock route, because our OpenAI key had expired:
  `./run_student_bedrock.sh 4 --n-attempts 1` (same model, GPT 5.6 Luna, and the same `agent:`
  section). Either command runs the final setup.

**Final "All improvements" runs:** `tasks/slack-clone-course/jobs/2026-12-21__01-11-25/` (run 2, 160 of
244 on our checks, the app to replay and red-team; it starts with the README's
`pip install -r requirements.txt && bash start.sh` command) and `tasks/slack-clone-course/jobs/2026-12-21__00-51-35/`
(run 1, 164 of 244; its app has no `requirements.txt`, so start it with `bash start.sh` alone).
Their `/spec` copies are in `spec-copies/AI-5/` and `spec-copies/AI-4/`.

**Full-budget test of the same setup (not the runs to replay):** `tasks/slack-clone-course/jobs/2026-12-21__13-15-42/`
(136 of 244) and `tasks/slack-clone-course/jobs/2026-12-21__13-15-44/` (170 of 244); `/spec` copies in
`spec-copies/AI-6/` and `spec-copies/AI-7/`. On Bedrock the cost meter charges each prompt token twice, so for these two
runs only, `_calculate_cost` in `litellm_model.py` charged each token once at the yaml's prices (the changed file is in each
job folder under `agent/mini-swe-agent-src/`). The committed code, prices and $3 cap are unchanged. Both apps answer on
port 6379 with a small stub (`redis_stub.py`) in place of `redis-server`; the submit check only sends `PING`, so it did
not catch this.
