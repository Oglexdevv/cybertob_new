# Security Policy

## Supported versions

Only the latest commit on the `main` branch is supported. There are no
long-term support branches.

## Reporting a vulnerability

Please do **not** open a public GitHub issue for a security problem.

Report vulnerabilities by email to **alexdev.greek@gmail.com** with:

- a description of the issue and its impact;
- steps to reproduce, or a proof of concept;
- the affected commit or version, if known.

You can expect an acknowledgement within 7 days and a fix or mitigation
plan within 30 days for confirmed issues. There is no bug bounty program.

## Scope

In scope:

- the FastAPI backend (`backend/`);
- the frontend (`frontend/`);
- the deployment and configuration files in this repository.

Out of scope:

- vulnerabilities in third-party dependencies (report those upstream; we
  track them with `pip-audit` and Dependabot);
- attacks that require physical access to the machine running Cybertob;
- social engineering of the operator.

## Security design notes

- Cybertob is a self-hosted, single-tenant application. The operator is
  responsible for their own deployment, secrets (`.env`), and backups.
- Secrets must never be committed. See `.env.example` for the required
  variables. GitHub secret scanning and Dependabot are enabled on this
  repository.
- If you believe a secret was committed, treat it as compromised and
  rotate it; do not rely on deletion alone.
"