"""HTTP runner: lets the facilitator call one factory image's interview and build commands.

Every call starts one container with the FactoryHorde executor's flags, so the customer gets exactly
the commands that rounds run. Start it with `python3 -m runner` from the repository root; the API is
described in runner/README.md. Standard library only.

- settings: the RUNNER_* environment variables
- sandbox: Docker, the factory image and the inference proxy; one container per call
- conversations: interview turns and each conversation's /state folder
- builds: builds, their status on disk and the project's zip
- files: what the runner does with folders a container left behind
- server: the HTTP API
- app: the pieces wired together
"""
